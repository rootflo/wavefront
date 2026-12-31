"""Core proxy functionality for handling API requests."""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union
import yaml
from authz_module import AccessDenied
from authz_module.enforcement import (
    check_usable,
    checking,
    enforcing,
    is_usable,
    looked_up_from,
    namespace_of_new_row,
)
from authz_module.scope import narrowed_to, system_scope, use_scope
from fastapi import HTTPException
from fastapi.responses import Response
from common_module.blocking_io import BlockingPoolBusyError
from common_module.log.logger import logger
from db_repo_module.copies import choose
from ..models.pipeline import PipelineContext, PipelineException
from ..models.service import ProxyResponse, ServiceDefinition, ApiConfig
from ..config.registry import ServiceCopy, ServiceNotFoundError, ServiceRegistry
from ..pipeline.builder import PipelineBuilder, PipelineCache
from ..auth.manager import AuthManager
from .manager import ApiServicesManager
from api_services_module.config.parser import ServiceDefinitionParser
from api_services_module.utils.api_change_publisher import (
    ApiChangePublisher,
    UpdateMessage,
)
from api_services_module.secrets.references import (
    find_literal_secrets,
    find_service_refs,
    find_unsupported_refs,
    mask_definition,
    restore_masked_secrets,
)

if TYPE_CHECKING:
    from api_services_module.secrets.secret_store_service import SecretStoreService

# Hop-by-hop headers, plus framing that no longer matches: httpx already decoded the body
# (the backend is offered only encodings httpx can decode; see RequestSenderStage)
_RAW_RESPONSE_DROPPED_HEADERS = {
    'connection',
    'keep-alive',
    'proxy-authenticate',
    'proxy-authorization',
    'te',
    'trailers',
    'transfer-encoding',
    'upgrade',
    'content-length',
    'content-encoding',
}


class ApiProxy:
    """
    Core API proxy that orchestrates the entire request processing pipeline.

    Handles service routing, authentication, and request/response processing
    through the pipeline architecture.
    """

    def __init__(
        self,
        service_registry: ServiceRegistry,
        api_services_manager: Optional[ApiServicesManager] = None,
        api_change_publisher: Optional[ApiChangePublisher] = None,
        secret_store: Optional['SecretStoreService'] = None,
    ):
        self.service_registry = service_registry
        self.api_services_manager = api_services_manager
        self.api_change_publisher = api_change_publisher
        self.secret_store = secret_store

        self.auth_manager = AuthManager()
        self.pipeline_cache = PipelineCache()
        self.pipeline_builder = PipelineBuilder()

        # Initialize auth manager with all registered services
        self._initialize_auth_manager()

    def _require_api_services_manager(self):
        if not self.api_services_manager:
            raise HTTPException(
                status_code=500,
                detail='API services manager is not configured for this proxy',
            )

    async def _load_missing_service(self, service_id: str):
        """Load one service the in-memory registry does not have, from the database.

        A replica that missed the create starts out without the service. Returns
        None when it does not exist there either.
        """
        if not getattr(self.service_registry, 'api_service_manager', None):
            return None
        # Only a copy the caller may see. Loading the others would not help, and
        # would drop their pipelines on every call.
        _, only = looked_up_from()
        try:
            await self.service_registry.load_service_from_db(service_id, only)
        except ServiceNotFoundError:
            return None
        except BaseException:
            # Also if cancelled: other copies may have been replaced.
            self._refresh_auth_and_pipelines(service_id)
            raise
        self._refresh_auth_and_pipelines(service_id)
        service_definition = self.service_registry.get_service(service_id)
        if service_definition:
            logger.info(f'Loaded API service {service_id} on first use')
        return service_definition

    def may_use(self, service_id: str) -> bool:
        namespace = self.service_registry.namespace_of(service_id)
        return is_usable(namespace, 'api_services', service_id)

    def _usable_copies(self) -> List[ServiceCopy]:
        """Every copy the caller may use that has a definition to show."""
        return [
            copy
            for copy in self.service_registry.copies_of()
            if copy.definition
            and is_usable(copy.namespace_id, 'api_services', copy.definition.id)
        ]

    async def check_may_change(self, service_id: str) -> None:
        """For a caller who wants to change a service or load it again. Not part of
        ``reload_service``, which also brings in changes made on other pods."""
        if not checking():
            return
        self._require_api_services_manager()
        with system_scope('looking up whose this is'):
            copies = await self.api_services_manager.get_api_service_copies(service_id)
        # Chosen out here, where what the caller may see still counts.
        meant = choose(copies, changing=True)
        check_usable(meant.namespace_id if meant else None, 'api_services', service_id)

    def _initialize_auth_manager(self):
        """Initialize auth manager with all registered services."""
        for service_id in self.service_registry.get_all_services():
            self._refresh_auth_and_pipelines(service_id)

    def _refresh_auth_and_pipelines(
        self, service_id: str, namespace_id: Optional[str] = None
    ):
        """Drop what was made from a service's copies, and make the sign-ins again.

        A copy that can't sign in fails this only if it is ``namespace_id``'s, or
        the one the id means here.
        """
        self.pipeline_cache.invalidate_service(service_id)
        self.auth_manager.remove_service_auth(service_id)
        for copy in self.service_registry.copies_of(service_id):
            if not copy.execution:
                continue
            try:
                self.auth_manager.register_service_auth(
                    copy.execution, copy.namespace_id, copy.is_original
                )
            except ValueError as e:
                meant = namespace_id or self.service_registry.namespace_of(service_id)
                if copy.namespace_id == meant:
                    raise
                logger.error(
                    f'Service {service_id} of {copy.namespace_id} cannot sign in: {e}'
                )

    async def process_request(
        self,
        service_id: str,
        api_id: str,
        api_version: str = 'v1',
        method: str = 'POST',
        path: str = '',
        path_params: Optional[Dict[str, str]] = None,
        query_params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[Any] = None,
        trace: bool = False,
        restrict_payload_to_schema: bool = False,
        wrap_text_attachments: bool = False,
    ) -> Union[ProxyResponse, Response]:
        """
        Process an API request through the proxy pipeline.

        Args:
            service_id: Target service identifier
            api_id: Target API identifier
            api_version: API version (default: v1)
            method: HTTP method
            path: Request path
            path_params: Path parameters extracted from URL
            query_params: Query parameters
            headers: Request headers
            body: Request body
            restrict_payload_to_schema: When the API declares a payload_schema,
                send only its declared fields. For internal callers whose body
                is assembled from workflow state rather than written for this API.
            wrap_text_attachments: Put JSON, text and XML replies in the envelope,
                output mapper applied, even when sent as an attachment. For
                internal callers that parse the envelope.

        Returns:
            Union[ProxyResponse, Response] with standardized format (JSON/text via ProxyResponse, binary via fastapi.Response)

        Raises:
            HTTPException: For various error conditions
        """
        # Create pipeline context
        context = PipelineContext(
            service_id=service_id,
            api_id=api_id,
            api_version=api_version,
            method=method,
            path=path,
            path_params=path_params or {},
            query_params=query_params or {},
            headers=headers or {},
            body=body,
            wrap_text_attachments=wrap_text_attachments,
        )

        context.add_trace(
            'proxy', f'Starting request processing for {service_id}/{api_id}'
        )

        try:
            # Get service definition
            service_definition = self.service_registry.get_service(service_id)
            if not service_definition:
                service_definition = await self._load_missing_service(service_id)
            if not service_definition or not self.may_use(service_id):
                raise HTTPException(
                    status_code=404, detail=f'Service not found: {service_id}'
                )

            # Get API configuration
            api_config = service_definition.get_api_by_id(api_id, api_version)
            if not api_config:
                raise HTTPException(
                    status_code=404,
                    detail=f'API not found: {api_id} (version: {api_version}) in service: {service_id}',
                )

            if (
                restrict_payload_to_schema
                and api_config.payload_schema
                and isinstance(context.body, dict)
            ):
                declared = {f.name for f in api_config.payload_schema.fields}
                context.body = {
                    k: v for k, v in context.body.items() if k in declared
                } or None

            context.add_trace('proxy', 'Found service and API configuration')

            # Get or build pipeline
            pipeline = self._get_or_build_pipeline(
                service_definition,
                api_config,
                self.service_registry.namespace_of(service_id),
            )

            # Execute pipeline
            context = await pipeline.execute(context)

            if context.is_binary_response and context.raw_response_content is not None:
                context.add_trace('proxy', 'Returning raw response')
                # Content-Type stays in the headers so Starlette sends it unchanged
                headers = {
                    name: value
                    for name, value in context.response_headers.items()
                    if name.lower() not in _RAW_RESPONSE_DROPPED_HEADERS
                }
                return Response(
                    content=context.raw_response_content,
                    status_code=context.response_status,
                    headers=headers,
                )

            # Create successful response for JSON/text content
            response = ProxyResponse.success(
                data=context.response_body,
                trace=context.execution_trace if trace else None,
                message='Request processed successfully',
                http_status_code=context.response_status,
            )

            context.add_trace('proxy', 'Request processing completed successfully')
            return response

        except HTTPException as e:
            logger.error(f'HTTPException: {str(e)}', exc_info=True)
            raise

        except PipelineException as e:
            logger.error(f'PipelineException: {str(e)}', exc_info=True)
            context.add_trace('proxy', f'Pipeline error: {str(e)}')

            # Special handling for payload validation errors
            if 'payload_validator' in e.stage_name:
                return ProxyResponse.error(
                    message=e.message,
                    trace=context.execution_trace,
                    status='validation_error',
                    http_status_code=400,  # Bad Request for validation errors
                )

            # Default pipeline error handling
            return ProxyResponse.error(
                message=f'Pipeline error: {e.message}',
                trace=context.execution_trace,
                status='api_pipeline_error',
                http_status_code=502,  # Bad Gateway for pipeline errors
            )

        except (AccessDenied, BlockingPoolBusyError):
            raise  # retryable overload: the app answers 503 with Retry-After
        except Exception as e:
            logger.error(f'Exception: {str(e)}', exc_info=True)
            context.add_trace('proxy', f'Unexpected error: {str(e)}')
            return ProxyResponse.error(
                message='Internal error',
                trace=context.execution_trace,
                status='internal_error',
                http_status_code=500,
            )

    def _get_or_build_pipeline(
        self,
        service_definition: ServiceDefinition,
        api_config: ApiConfig,
        namespace_id: Optional[str] = None,
    ):
        """Get cached pipeline or build new one."""
        # Try to get from cache first
        pipeline = self.pipeline_cache.get_pipeline(
            service_definition.id, api_config.id, api_config.version, namespace_id
        )

        if pipeline is None:
            # Build new pipeline
            pipeline = self.pipeline_builder.build_service_pipeline(
                service_definition, api_config
            )

            # Cache the pipeline
            self.pipeline_cache.cache_pipeline(
                service_definition.id,
                api_config.id,
                pipeline,
                api_config.version,
                namespace_id,
            )

        return pipeline

    async def reload_service(self, service_id: str, namespace_id: Optional[str] = None):
        """
        Reload a service configuration.

        Args:
            service_id: Service to reload
            namespace_id: Whose copy. None reloads every copy
        """
        try:
            try:
                # Reload service definition
                await self.service_registry.reload_service(service_id, namespace_id)
            finally:
                # Also after a failure: other copies may have been replaced.
                self._refresh_auth_and_pipelines(service_id, namespace_id)

        except (AccessDenied, BlockingPoolBusyError):
            raise  # overload: let the app handler answer 503
        except Exception as e:
            logger.error(f'Failed with error: {str(e)}', exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=f'Failed to reload service {service_id}',
            )

    async def reload_everywhere(self, service_id: str):
        """Reload a service that was changed outside this class, on every pod."""
        try:
            await self.reload_service(service_id)
        finally:
            self.api_change_publisher.publish_message(
                UpdateMessage(service_id=service_id, operation='update', metadata={})
            )

    async def remove_deleted(self, service_id: str):
        """After a deletion that doesn't say whose, as an older server sends it:
        keep what still has a row."""
        copies = []
        if self.api_services_manager:
            with system_scope('which copies of an API service are left'):
                copies = await self.api_services_manager.get_api_service_copies(
                    service_id
                )
        if copies:
            await self.reload_service(service_id)
        else:
            self.remove_service(service_id)

    def remove_service(self, service_id: str, namespace_id: Optional[str] = None):
        """
        Remove a service from in-memory state.

        This cleans up:
        - Service registry
        - Auth manager
        - Pipeline cache

        Args:
            service_id: Service to remove
            namespace_id: Whose copy. None removes every copy
        """
        logger.info(f'Removing service from in-memory state: {service_id}')

        # Remove from registry
        self.service_registry.deregister_service(service_id, namespace_id)
        logger.info(f'Removed service from registry: {service_id}')

        # Remove auth handler
        self.auth_manager.remove_service_auth(service_id, namespace_id=namespace_id)
        logger.info(f'Removed auth handler for service: {service_id}')

        # Invalidate cached pipelines
        self.pipeline_cache.invalidate_service(service_id)
        logger.info(f'Invalidated pipelines for service: {service_id}')

    def _serialize_payload_schema(self, payload_schema) -> Dict[str, Any]:
        """
        Serialize PayloadSchema object to dictionary.

        Args:
            payload_schema: PayloadSchema object

        Returns:
            Dictionary representation of the schema
        """
        return {
            'fields': [
                {
                    'name': field.name,
                    'type': field.type,
                    'required': field.required,
                    'description': field.description,
                }
                for field in payload_schema.fields
            ]
        }

    def get_service_info(self, service_id: str) -> Dict[str, Any]:
        """
        Get information about a service.

        Built from the definition as stored, so `${secrets.NAME}` references
        show as written; any literal secret is masked.

        Args:
            service_id: Service identifier

        Returns:
            Service information dictionary
        """
        stored_definition = self.service_registry.get_service_definition(service_id)
        if not stored_definition or not self.may_use(service_id):
            raise HTTPException(
                status_code=404, detail=f'Service not found: {service_id}'
            )
        return self._service_info(
            stored_definition, self.service_registry.namespace_of(service_id)
        )

    def _service_info(
        self, stored_definition: ServiceDefinition, namespace_id: Optional[str]
    ) -> Dict[str, Any]:
        service_definition = mask_definition(stored_definition)

        return {
            'service_id': service_definition.id,
            'namespace_id': namespace_id,
            'base_url': service_definition.base_url,
            'auth': service_definition.auth,
            'apis': [
                {
                    'id': api.id,
                    'version': api.version,
                    'path': api.path,
                    'method': api.method.value,
                    'backend_path': api.backend_path,
                    'description': api.description,
                    'additional_headers': api.additional_headers,
                    'backend_query_params': api.backend_query_params,
                    'output_mapper_enabled': api.output_mapper_enabled,
                    'output_mapper': api.output_mapper,
                    'payload_schema': self._serialize_payload_schema(api.payload_schema)
                    if api.payload_schema
                    else None,
                }
                for api in service_definition.apis
            ],
        }

    def get_all_services_info(self) -> Dict[str, Any]:
        """Get information about all registered services."""
        copies = self._usable_copies()
        keys = {(copy.namespace_id, copy.definition.id) for copy in copies}

        return {
            'services': [
                {
                    **self._service_info(copy.definition, copy.namespace_id),
                    'is_original': copy.is_original,
                }
                for copy in copies
            ],
            'stats': self.service_registry.get_stats(keys),
            'cache_stats': self.pipeline_cache.get_stats(keys),
        }

    def health_check(self) -> Dict[str, Any]:
        """Perform health check of the proxy."""
        try:
            keys = {
                (copy.namespace_id, copy.definition.id)
                for copy in self._usable_copies()
            }
            stats = self.service_registry.get_stats(keys)
            cache_stats = self.pipeline_cache.get_stats(keys)

            return {
                'status': 'healthy',
                'services_count': stats['total_services'],
                'apis_count': stats['total_apis'],
                'cached_pipelines': cache_stats['cached_pipelines'],
                'auth_types_supported': ['bearer', 'basic', 'api_key'],
            }
        except Exception as e:
            return {'status': 'unhealthy', 'error': str(e)}

    async def _validate_secrets(
        self, service_yaml: str, namespace: str, stored_yaml: Optional[str] = None
    ) -> str:
        """Check the secrets of an incoming definition; return the YAML to store.

        - A field sent back masked keeps its stored value.
        - Every `${secrets.NAME}` must exist where the service, which belongs to
          `namespace`, may use it, and appear only where it is resolved (auth
          credentials and headers).
        - With envelope encryption on, secret fields and sensitive headers must
          use references, not literal values.
        """
        document = yaml.safe_load(service_yaml)
        if not isinstance(document, dict):
            return service_yaml

        stored_document = yaml.safe_load(stored_yaml) if stored_yaml else None
        merged, unmatched = restore_masked_secrets(document, stored_document)
        if unmatched:
            raise HTTPException(
                status_code=400,
                detail=f'No stored value to keep for masked field: {", ".join(unmatched)}',
            )
        if merged != document:
            service_yaml = yaml.safe_dump(merged, sort_keys=False)

        unsupported = find_unsupported_refs(merged)
        if unsupported:
            raise HTTPException(
                status_code=400,
                detail='Secret references are only supported in auth credentials '
                f'and headers, not in: {", ".join(unsupported)}',
            )

        names = find_service_refs(merged)
        if names:
            if not self.secret_store:
                raise HTTPException(
                    status_code=500, detail='Secret store is not configured'
                )
            with use_scope(narrowed_to(namespace)):
                missing = await self.secret_store.missing(names)
            if missing:
                raise HTTPException(
                    status_code=400, detail=f'Unknown secret: {", ".join(missing)}'
                )

        if self.secret_store and self.secret_store.encryption_enabled:
            literals = find_literal_secrets(merged)
            if literals:
                paths = ', '.join(path for path, _value in literals)
                raise HTTPException(
                    status_code=400,
                    detail=f'Use ${{secrets.NAME}} instead of a literal value for {paths}',
                )

        return service_yaml

    async def create_api_services(self, service_yaml: str):
        self._require_api_services_manager()
        service_def: ServiceDefinition = ServiceDefinitionParser.parse_yaml_string(
            service_yaml
        )
        service_id = service_def.id
        namespace_id = namespace_of_new_row()
        with system_scope('which namespaces have this API service id'):
            copies = await self.api_services_manager.get_api_service_copies(service_id)
        # Without enforcement a call needs no namespace, so the id has to be enough.
        taken = [
            copy.namespace_id
            for copy in copies
            if copy.namespace_id == namespace_id or not enforcing()
        ]
        if taken:
            await self.reload_service(service_id, taken[0])
            raise HTTPException(
                status_code=400,
                detail=f'Service already exists: {service_id}, reloaded again',
            )
        service_yaml = await self._validate_secrets(service_yaml, namespace_id)
        await self.api_services_manager.create_api_service(
            id=service_id,
            service_def_yaml=service_yaml,
            namespace_id=namespace_id,
            is_original=not any(copy.is_original for copy in copies),
        )
        await self.reload_service(service_id, namespace_id)
        self.api_change_publisher.publish_message(
            UpdateMessage(
                service_id=service_id,
                operation='create',
                metadata={'namespace_id': namespace_id},
            )
        )

    async def update_api_services(self, id: str, service_yaml: str):
        self._require_api_services_manager()
        service_def: ServiceDefinition = ServiceDefinitionParser.parse_yaml_string(
            service_yaml
        )
        service_id = service_def.id
        if id != service_id:
            raise HTTPException(
                status_code=400, detail=f'Service ids dont match: {service_id} vs {id}'
            )
        service = await self.api_services_manager.get_api_service(
            id=service_id, changing=True
        )
        if not service:
            raise HTTPException(
                status_code=404, detail=f'Service not found: {service_id}'
            )
        stored_yaml = await self.api_services_manager.fetch_service_def(service)
        service_yaml = await self._validate_secrets(
            service_yaml, service.namespace_id, stored_yaml=stored_yaml
        )
        # Resolve before saving, so a definition that can't run is never stored
        try:
            await self.service_registry.resolve_secrets(
                ServiceDefinitionParser.parse_yaml_string(service_yaml),
                service.namespace_id,
            )
        except AccessDenied:
            raise
        except Exception as e:
            logger.error(f'Failed to resolve secrets for {service_id}: {e}')
            raise HTTPException(
                status_code=500,
                detail=f'Failed to resolve secrets for service {service_id}',
            )
        await self.api_services_manager.update_api_service(
            id=service_id, service_def_yaml=service_yaml, row=service
        )
        try:
            await self.reload_service(service_id, service.namespace_id)
        except (HTTPException, BlockingPoolBusyError):
            # Put the previous definition back, in storage and in memory, then
            # re-raise the original error (an overload stays a 503).
            await self.api_services_manager.update_api_service(
                id=service_id, service_def_yaml=stored_yaml, row=service
            )
            try:
                await self.reload_service(service_id, service.namespace_id)
            except (HTTPException, BlockingPoolBusyError):
                logger.error(f'Failed to restore service {service_id}')
            raise
        self.api_change_publisher.publish_message(
            UpdateMessage(
                service_id=service_id,
                operation='update',
                metadata={'namespace_id': service.namespace_id},
            )
        )

    async def delete_api_services(self, id: str):
        self._require_api_services_manager()
        service = await self.api_services_manager.get_api_service(id=id, changing=True)
        if service:
            await self.api_services_manager.delete_api_service(id, row=service)
        else:
            await self.check_may_change(id)
            with system_scope('does another namespace have this API service'):
                copies = await self.api_services_manager.get_api_service_copies(id)
            if copies:
                raise HTTPException(status_code=404, detail=f'Service not found: {id}')
        # Clean up in-memory state
        namespace_id = service.namespace_id if service else None
        self.remove_service(id, namespace_id)
        self.api_change_publisher.publish_message(
            UpdateMessage(
                service_id=id,
                operation='delete',
                metadata={'namespace_id': namespace_id},
            )
        )
