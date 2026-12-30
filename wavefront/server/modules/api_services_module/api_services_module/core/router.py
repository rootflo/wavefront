"""FastAPI router for handling proxy requests."""

from authz_module import AccessDenied, Legacy, ResourceRef, from_path, requires
from fastapi import Depends
from fastapi import APIRouter, Request, HTTPException, Response
import json
from functools import lru_cache
from typing import Any, Dict, List, Optional, Pattern
from urllib.parse import quote

from pydantic import BaseModel, Field

from .proxy import ApiProxy
from .manager import ApiServicesManager
from ..config.registry import ServiceRegistry
from ..config.parser import ServiceDefinitionParser
from ..models.service import ProxyResponse, ServiceDefinition
from fastapi.responses import JSONResponse
from fastapi import status
from starlette.routing import compile_path

from common_module.blocking_io import BlockingPoolBusyError
from common_module.response_formatter import ResponseFormatter
from common_module.log.logger import logger
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)


class ExecuteApiRequest(BaseModel):
    """Body of the internal execute endpoint: one API of a service, by id."""

    api_id: str
    api_version: str = 'v1'
    payload: Any = None
    path_params: Dict[str, Any] = Field(default_factory=dict)
    query_params: Dict[str, Any] = Field(default_factory=dict)
    headers: Dict[str, str] = Field(default_factory=dict)


@lru_cache(maxsize=1024)
def _path_regex(pattern: str) -> Pattern[str]:
    """Kept, because every call through an API service needs a few."""
    return compile_path(pattern)[0]


def _encode_path_params(path_params: Dict[str, Any]) -> Dict[str, str]:
    """Encode each value as one path segment, so it can't change the backend URL."""
    encoded = {}
    for name, value in path_params.items():
        value = str(value)
        if value in ('', '.', '..'):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid value for path parameter '{name}': {value!r}",
            )
        encoded[name] = quote(value, safe='')
    return encoded


class ProxyRouter:
    """FastAPI router for handling API proxy requests with dynamic path support."""

    def __init__(
        self,
        proxy: ApiProxy,
        service_registry: ServiceRegistry,
        response_formatter: ResponseFormatter,
        api_services_manager: Optional[ApiServicesManager] = None,
    ):
        self.proxy = proxy
        self.service_registry = service_registry
        self.api_services_manager = api_services_manager
        self.response_formatter = response_formatter

        self.router = APIRouter()
        self.app: Optional[object] = None  # FastAPI app instance
        self.app_prefix: str = '/floware'  # Prefix used when including router in app
        self._setup_routes()

    def set_app(self, app, prefix: str = '/floware'):
        """Set the FastAPI app instance and prefix for dynamic route registration."""
        self.app = app
        self.app_prefix = prefix

    def _setup_routes(self):
        """Setup all proxy routes including dynamic routes based on service definitions."""
        # Setup static management routes first
        self._setup_management_routes()

        # Setup dynamic API routes based on service definitions
        # Only set up if services are available (skip if registry is empty)
        if self.service_registry.get_all_services():
            self._setup_dynamic_api_routes()
        else:
            logger.info(
                'Service registry is empty, skipping initial dynamic route setup. Routes will be loaded after services are loaded from database.'
            )

    def _setup_management_routes(self):
        """Setup service management and health check routes."""

        # Service management endpoints
        @self.router.get(
            '/v1/api-services/{service_id}',
            dependencies=[
                Depends(
                    requires(
                        'api_services:GetApiService',
                        resource=from_path('api_service', 'service_id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def get_service_info(service_id: str):
            """Get information about a specific service."""
            service = self.proxy.get_service_info(service_id)
            return self.response_formatter.buildSuccessResponse(
                await with_namespace_name(service)
            )

        @self.router.get(
            '/v1/api-services',
            dependencies=[
                Depends(
                    requires(
                        'api_services:ListApiServices',
                        resource=from_path('api_service'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def get_all_services():
            """Get information about all registered services."""
            services = self.proxy.get_all_services_info()
            services['services'] = await with_namespace_names(services['services'])
            return self.response_formatter.buildSuccessResponse(services)

        @self.router.post(
            '/v1/api-services/{service_id}/reload',
            dependencies=[
                Depends(
                    requires(
                        'api_services:UpdateApiService',
                        resource=from_path('api_service', 'service_id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def reload_service(service_id: str):
            """Reload a service configuration."""
            await self.proxy.check_may_change(service_id)
            await self.proxy.reload_service(service_id)

            # Ensure dynamic routes match the reloaded service definition
            self.reload_service_routes(service_id)
            return {'message': f'Service {service_id} reloaded successfully'}

        @self.router.post(
            '/v1/api-services/{service_id}/execute',
            dependencies=[
                Depends(
                    requires(
                        'api_services:InvokeApi',
                        resource=from_path('api_service', 'service_id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def execute_api(
            service_id: str, body: ExecuteApiRequest, response: Response
        ):
            """Execute one API of a service by its id, for internal callers.

            Workflow and agent tools call this instead of the dynamic route,
            which is keyed by the API's path template and forwards the caller's
            own headers to the backend. Only ``body.headers`` reach the backend
            here, so the internal auth headers on this request (the passthrough
            secret, the mesh client cert) never leave floware.

            A function node hands the tool everything it collected — upstream
            outputs, workflow variables — so when the API declares a payload
            schema only those fields are sent, rather than workflow state.

            Its callers parse the JSON envelope, so text sent as an attachment
            and 204s come back in it; only binary replies go back raw.
            """
            proxy_response = await self.proxy.process_request(
                service_id=service_id,
                api_id=body.api_id,
                api_version=body.api_version,
                method='POST',
                path='_workflow',
                path_params=_encode_path_params(body.path_params),
                query_params=body.query_params,
                headers=body.headers,
                body=body.payload,
                restrict_payload_to_schema=True,
                wrap_text_attachments=True,
            )
            if isinstance(proxy_response, Response):
                if proxy_response.status_code != 204:
                    return proxy_response  # binary: the bytes as sent
                proxy_response = ProxyResponse.success(
                    data=None,
                    message='Request processed successfully',
                    http_status_code=204,
                )
            # A 204 can't carry the JSON envelope the caller parses
            status_code = proxy_response.http_status_code
            response.status_code = 200 if status_code == 204 else status_code
            return proxy_response

        # Authentication endpoint (for direct auth API calls)
        @self.router.post(
            '/v1/api-services/{service_id}/authenticators/{auth_version}/{auth_id}',
            dependencies=[
                Depends(
                    requires(
                        'api_services:InvokeApi',
                        resource=from_path('api_service', 'service_id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def authenticate_direct(
            service_id: str, auth_version: str, auth_id: str, request: Request
        ):
            """
            Direct authentication endpoint.

            Allows clients to call authentication APIs directly if needed.
            """
            # This would be implemented if direct auth calls are needed
            # For now, return not implemented
            raise HTTPException(
                status_code=501,
                detail='Direct authentication calls not implemented in Phase 1',
            )

        @self.router.post(
            '/v1/api-services',
            dependencies=[
                Depends(
                    requires(
                        'api_services:CreateApiService',
                        resource=from_path('api_service'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def create_api_services(request: Request):
            yaml_content = (await request.body()).decode('utf-8')
            # Parse to get service_id before creating
            service_def = ServiceDefinitionParser.parse_yaml_string(yaml_content)
            service_id = service_def.id

            await self.proxy.create_api_services(yaml_content)
            # Reload routes for the newly created service
            self.reload_service_routes(service_id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=self.response_formatter.buildSuccessResponse(
                    {'message': 'API Service created'}
                ),
            )

        @self.router.put(
            '/v1/api-services/{id}',
            dependencies=[
                Depends(
                    requires(
                        'api_services:UpdateApiService',
                        resource=from_path('api_service', 'id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def update_api_services(request: Request, id: str):
            yaml_content = (await request.body()).decode('utf-8')
            await self.proxy.update_api_services(id, yaml_content)
            # Reload routes for the updated service
            self.reload_service_routes(id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=self.response_formatter.buildSuccessResponse(
                    {'message': 'API Service updated'}
                ),
            )

        @self.router.delete(
            '/v1/api-services/{id}',
            dependencies=[
                Depends(
                    requires(
                        'api_services:DeleteApiService',
                        resource=from_path('api_service', 'id'),
                        legacy=Legacy.AUTHENTICATED,
                    )
                )
            ],
        )
        async def delete_api_services(request: Request, id: str):
            await self.proxy.delete_api_services(id)
            # Keep only the routes of the copies that are left
            self.reload_service_routes(id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=self.response_formatter.buildSuccessResponse(
                    {'message': 'API Service deleted'}
                ),
            )

    def _setup_dynamic_api_routes(self):
        """Setup dynamic API routes based on service definitions."""
        # Get all services and their APIs
        route_configs = self._build_route_configurations()
        logger.info(
            f'Built {len(route_configs)} route configurations from service registry'
        )

        # Remove what is there first, so that running this twice adds nothing
        for service_id in {config['service_id'] for config in route_configs}:
            self.remove_service_routes(service_id)

        # Sort routes by specificity (more specific routes first)
        sorted_routes = self._sort_routes_by_specificity(route_configs)

        # Register routes in order
        registered_count = 0
        for route_config in sorted_routes:
            self._register_dynamic_route(route_config)
            registered_count += 1
        logger.info(f'Registered {registered_count} dynamic API routes')

    def _build_route_configurations(
        self, service_id: Optional[str] = None
    ) -> List[Dict]:
        """One route per path of any copy, of one service or of all."""
        route_configs = {}
        for copy in self.service_registry.copies_of(service_id):
            if copy.execution:
                for config in self._route_configurations(copy.execution):
                    route_configs.setdefault(config['pattern'], config)
        return list(route_configs.values())

    def _route_configurations(self, service: ServiceDefinition) -> List[Dict]:
        """Build route configurations from one service definition."""
        route_configs = []

        for api in service.apis:
            if api.path:
                base = f'/v1/api-services/{service.id}/apis/{api.version}'
                exposed_path = self._convert_path_to_fastapi_pattern(api.path)
                # Ensure proper path concatenation (handle leading/trailing slashes)
                if exposed_path.startswith('/'):
                    route_pattern = base + exposed_path
                else:
                    route_pattern = base + '/' + exposed_path
            else:
                raise ValueError(f'API {api.id} has no path')

            route_configs.append(
                {
                    'pattern': route_pattern,
                    'service_id': service.id,
                    'api_id': api.id,
                    'api_version': api.version,
                    'api_path': api.path,
                    'api_method': api.method,
                    'specificity_score': self._calculate_specificity_score(
                        route_pattern
                    ),
                }
            )

        return route_configs

    def _match_api(self, service_id: str, request_path: str) -> Optional[Dict]:
        """The API that the path means in the copy the caller gets.

        The route that was hit may come from another copy, so only that copy's
        own paths count, in the order their routes would have.
        """
        service = self.service_registry.get_service_definition(service_id)
        if not service:
            return None
        start = request_path.find(f'/v1/api-services/{service_id}/apis/')
        for config in self._sort_routes_by_specificity(
            self._route_configurations(service)
        ):
            if _path_regex(config['pattern']).match(request_path[start:]):
                return config
        return None

    def _convert_path_to_fastapi_pattern(self, api_path: str) -> str:
        """
        Convert API path pattern to FastAPI route pattern.

        Example: /users/{id}/orders -> /users/{id}/orders
        FastAPI will handle the path parameter extraction.
        """
        return api_path

    def _calculate_specificity_score(self, route_pattern: str) -> int:
        """
        Calculate specificity score for route ordering.
        Higher score = more specific = should be registered first.

        Rules:
        - Static segments get higher score than parameterized segments
        - Longer paths get higher scores
        - Paths with fewer parameters get higher scores
        - More specific paths should come before less specific ones
        """
        segments = route_pattern.split('/')
        score = 0
        param_count = 0
        static_count = 0

        for segment in segments:
            if segment:  # Skip empty segments
                if '{' in segment and '}' in segment:
                    # Parameterized segment - lower value
                    score += 1
                    param_count += 1
                else:
                    # Static segment - higher value
                    score += 10
                    static_count += 1

        # Add bonus for path length (more segments = more specific)
        total_segments = len([s for s in segments if s])
        score += total_segments * 2

        # Penalty for parameters (fewer parameters = more specific)
        score -= param_count * 5

        # Bonus for static segments after the base API path
        # The base path is /v1/services/{service_id}/apis/{api_version}/{api_id}
        # So we look at segments after index 5 (0-based)
        api_segments = segments[6:] if len(segments) > 6 else []
        api_static_segments = sum(
            1 for seg in api_segments if seg and not ('{' in seg and '}' in seg)
        )
        score += api_static_segments * 20  # High bonus for API-level static segments

        return score

    def _sort_routes_by_specificity(self, route_configs: List[Dict]) -> List[Dict]:
        """Sort routes by specificity score (highest first)."""
        return sorted(route_configs, key=lambda x: x['specificity_score'], reverse=True)

    def _register_dynamic_route(self, route_config: Dict):
        """Register a dynamic route with FastAPI."""
        pattern = route_config['pattern']
        service_id = route_config['service_id']
        # Only for the route's name: the copy that is meant has its own APIs.
        api_id = route_config['api_id']
        api_version = route_config['api_version']

        # Create the route handler
        async def dynamic_proxy_handler(request: Request, response: Response):
            """Dynamic proxy handler for API requests."""
            logger.info(
                f'Route handler called for pattern={pattern}, request_path={request.url.path}, method={request.method}'
            )
            if not self.proxy.may_use(service_id):
                # The answer where there is no such route.
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
            try:
                # Extract request data
                headers = dict(request.headers)
                query_params = dict(request.query_params)

                # Get request body
                body = None
                if request.headers.get('content-type', '').startswith(
                    'application/json'
                ):
                    try:
                        body = await request.json()
                    except json.JSONDecodeError:
                        body = await request.body()
                else:
                    body_bytes = await request.body()
                    if body_bytes:
                        body = body_bytes

                trace = False
                if query_params:
                    trace = query_params.get('trace', '0') == '1'

                # After reading the body: a reload may come in meanwhile
                # The path as routing saw it: ``url.path`` stops at a decoded ``?``
                matched = self._match_api(service_id, request.scope['path'])
                if not matched:
                    # The answer where there is no such route.
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

                # Extract path parameters from the request
                path_params = self._extract_path_parameters(
                    request.url.path, matched['pattern']
                )
                logger.info(
                    f'Extracted path_params={path_params} for service={service_id}, '
                    f'api={matched["api_id"]}'
                )

                # Process request through proxy
                # Client always uses POST, but backend will use api_method from config
                proxy_response = await self.proxy.process_request(
                    service_id=service_id,
                    api_id=matched['api_id'],
                    api_version=matched['api_version'],
                    method='POST',  # Client always uses POST
                    path=request.url.path,
                    path_params=path_params,
                    query_params=query_params,
                    headers=headers,
                    body=body,
                    trace=trace,
                )

                # A raw passthrough carries its own status and headers
                if isinstance(proxy_response, Response):
                    return proxy_response

                # Set response status code
                response.status_code = proxy_response.http_status_code

                return proxy_response

            except (AccessDenied, HTTPException, BlockingPoolBusyError):
                # Overload (a lazy definition load hit a full pool) must reach
                # the app's 503 handler, not become a 500.
                raise
            except Exception as e:
                logger.error(f'Failed to process request: {str(e)}', exc_info=True)
                raise HTTPException(status_code=500, detail=str(e))

        # Every proxied API is one action on its service.
        authorization = [
            Depends(
                requires(
                    'api_services:InvokeApi',
                    resource=ResourceRef('api_service', service_id),
                    legacy=Legacy.AUTHENTICATED,
                )
            )
        ]

        # Register the route with FastAPI
        # Clients always use POST to the proxy, backend uses api_method from config
        logger.info(
            f'Registering route: {pattern} for service={service_id}, api={api_id}, method=POST'
        )
        try:
            # Add to sub-router (for initial setup)
            self.router.add_api_route(
                pattern,
                dynamic_proxy_handler,
                methods=['POST'],
                name=f'proxy_{service_id}_{api_id}_{api_version}',
                dependencies=authorization,
            )

            # Also add directly to app router if app is set (for dynamic route addition)
            if self.app is not None:
                full_pattern = self.app_prefix + pattern
                self.app.router.add_api_route(
                    full_pattern,
                    dynamic_proxy_handler,
                    methods=['POST'],
                    name=f'proxy_{service_id}_{api_id}_{api_version}_app',
                    dependencies=authorization,
                )
                logger.info(f'Also registered route in app router: {full_pattern}')

            logger.info(f'Successfully registered route: {pattern}')
        except Exception as e:
            logger.error(f'Failed to register route {pattern}: {str(e)}', exc_info=True)
            raise

    def _extract_path_parameters(
        self, request_path: str, route_pattern: str
    ) -> Dict[str, str]:
        """
        Extract path parameters from the request path.

        Args:
            request_path: The actual request path (includes /floware prefix)
            route_pattern: The FastAPI route pattern (without /floware prefix)

        Returns:
            Dictionary of parameter names and values
        """
        path_params = {}

        # Remove the /floware prefix from request path to match route pattern
        if request_path.startswith('/floware'):
            adjusted_request_path = request_path[8:]  # Remove '/floware'
        else:
            adjusted_request_path = request_path

        route_parts = route_pattern.split('/')
        request_parts = adjusted_request_path.split('/')

        # Match each part of the route pattern with the request
        for i, (route_part, request_part) in enumerate(zip(route_parts, request_parts)):
            if route_part.startswith('{') and route_part.endswith('}'):
                param_name = route_part[1:-1]  # Remove { and }
                path_params[param_name] = request_part

        return path_params

    def get_router(self) -> APIRouter:
        """Get the configured FastAPI router."""
        return self.router

    def reload_routes(self):
        """Reload dynamic routes after services are loaded into registry."""
        self._setup_dynamic_api_routes()

    def reload_service_routes(self, service_id: str):
        """Make a service's routes match its copies, after any of them changed."""
        copies = self.service_registry.copies_of(service_id)
        if copies and not any(copy.execution for copy in copies):
            logger.warning(
                f'Service {service_id} has no usable definition, leaving its routes'
            )
            return

        logger.info(f'Reloading routes for service: {service_id}')

        # Remove old routes first to prevent duplicates when routes are updated
        self.remove_service_routes(service_id)

        # Sort and register routes
        sorted_routes = self._sort_routes_by_specificity(
            self._build_route_configurations(service_id)
        )
        for route_config in sorted_routes:
            self._register_dynamic_route(route_config)

        logger.info(f'Registered {len(sorted_routes)} routes for service: {service_id}')

    def remove_service_routes(self, service_id: str):
        """Remove all routes for a specific service after it's been deleted."""
        logger.info(f'Removing routes for service: {service_id}')

        # Pattern to match route names for this service
        # Routes are named like: proxy_{service_id}_{api_id}_{api_version}
        route_name_prefix = f'proxy_{service_id}_'

        # Remove from sub-router
        original_count = len(self.router.routes)
        self.router.routes = [
            route
            for route in self.router.routes
            if not (
                hasattr(route, 'name')
                and route.name
                and route.name.startswith(route_name_prefix)
            )
        ]
        sub_router_removed = original_count - len(self.router.routes)
        logger.info(
            f'Removed {sub_router_removed} routes from sub-router for service: {service_id}'
        )

        # Remove from app router if app is set
        if self.app is not None:
            original_app_count = len(self.app.router.routes)
            self.app.router.routes = [
                route
                for route in self.app.router.routes
                if not (
                    hasattr(route, 'name')
                    and route.name
                    and route.name.startswith(route_name_prefix)
                )
            ]
            app_removed = original_app_count - len(self.app.router.routes)
            logger.info(
                f'Removed {app_removed} routes from app router for service: {service_id}'
            )

        logger.info(f'Completed route removal for service: {service_id}')
