import asyncio
import json
import yaml
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from authz_module import AccessDenied
from authz_module.enforcement import is_usable, sees_everything
from authz_module.scope import seen_from, system_scope
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.copies import from_cache, to_cache
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_cloud.cloud_storage import CloudStorageManager
from flo_cloud.exceptions import CloudStorageFileNotFoundError
from common_module.blocking_io import BlockingPoolBusyError, Pool, run_in_pool
from common_module.errors import MovedMeanwhile, ResourceNotFound
from common_module.log.logger import logger
from namespaces_module.services.namespace_service import NamespaceService
from agents_module.utils.entity_model import WORKFLOW
from agents_module.utils.entity_references import WORKFLOW_YAML
from agents_module.utils.reference_checks import check_yaml_references
from agents_module.utils.save_lock import held_in_place, is_gone
from agents_module.utils.workflow_utils import get_workflow_yaml_key
from agents_module.utils.cache_utils import (
    get_workflow_by_id_cache_key,
    get_workflow_current_version_cache_key,
    get_workflow_yaml_cache_key,
    get_workflows_list_cache_key,
)
from agents_module.models.yaml_validation_schemas import YamlValidationError
from agents_module.utils.validation_utils import (
    InvalidDefinitionError,
    validate_agent_workflow_name,
)
from agents_module.utils.yaml_validation import (
    format_validation_errors,
    missing_tool_error,
    parse_yaml_document,
    validate_arium_document,
)
from agents_module.utils.version_reference_utils import (
    parse_versioned_reference,
    resolve_entity_current_version,
)
from agents_module.utils.workflow_reference_utils import (
    ARIUM_ONLY_AGENT_KEYS,
    extract_agent_references,
    extract_inline_agent_definitions,
    inline_subworkflow_references,
)
from flo_ai import AriumBuilder, Agent
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.agent_inference_service import AgentInferenceService
from tools_module.registry.tool_loader import ToolLoader


class WorkflowCrudService:
    """Service for handling workflow CRUD operations with DB + cloud storage"""

    def __init__(
        self,
        workflow_repository: SQLAlchemyRepository[Workflow],
        workflow_version_repository: SQLAlchemyRepository[WorkflowVersion],
        namespace_service: NamespaceService,
        cloud_storage_manager: CloudStorageManager,
        cache_manager: CacheManager,
        bucket_name: str,
        agent_crud_service: AgentCrudService,
        tool_loader: ToolLoader,
        agent_inference_service: Optional[AgentInferenceService] = None,
    ):
        """
        Initialize the workflow CRUD service

        Args:
            workflow_repository: Workflow repository for DB operations
            workflow_version_repository: WorkflowVersion repository for per-version DB operations
            namespace_service: Namespace service for namespace operations
            cloud_storage_manager: Cloud storage manager instance
            cache_manager: Cache manager instance
            bucket_name: Name of the bucket containing workflow YAML files
            agent_crud_service: Agent CRUD service for fetching agent YAMLs
            tool_loader: Unused; agent tools are loaded by agent_inference_service
            agent_inference_service: Agent inference service, used to build
                referenced agents during validation so a workflow validates the
                same way it will later run
        """
        self.workflow_repository = workflow_repository
        self.workflow_version_repository = workflow_version_repository
        self.namespace_service = namespace_service
        self.cloud_storage_manager = cloud_storage_manager
        self.cache_manager = cache_manager
        self.bucket_name = bucket_name
        self.agent_crud_service = agent_crud_service
        self.tool_loader = tool_loader
        self.agent_inference_service = agent_inference_service
        self.cache_ttl = 3600  # 1 hour for workflows
        self.current_version_cache_ttl = (
            60  # short TTL for name-based version resolution
        )

    async def _build_referenced_agents(
        self,
        agent_references: List[str],
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
    ) -> Dict[str, Agent]:
        """
        Fetch and build agent instances for referenced agents

        Args:
            agent_references: List of agent references in format 'namespace/agent_name'

        Returns:
            Dictionary mapping agent reference to built Agent instance
        """
        agents_dict = {}

        for agent_ref in agent_references:
            try:
                # Split namespace/agent_name
                if '/' not in agent_ref:
                    logger.warning(
                        f'Invalid agent reference format: {agent_ref}, expected namespace/agent_name'
                    )
                    continue

                parts = agent_ref.split('/', 1)
                namespace = parts[0]
                agent_name, version = parse_versioned_reference(parts[1])

                logger.info(
                    f'Fetching and building agent for validation: namespace={namespace}, agent_name={agent_name}, version={version}'
                )

                # Use AgentCrudService to fetch agent YAML (handles caching automatically)
                agent_yaml_content = (
                    await self.agent_crud_service.get_agent_yaml_from_bucket(
                        agent_name, namespace, version=version
                    )
                )

                # Build through the agent service so validation exercises the same
                # LLM config resolution and tool loading the workflow will use at run time
                with seen_from(await self.namespace_service.id_of(namespace)):
                    agent = await self.agent_inference_service.create_agent_from_yaml(
                        agent_yaml_content,
                        agent_ref,
                        access_token=access_token,
                        app_key=app_key,
                    )

                agents_dict[agent_ref] = agent
                logger.info(f'Successfully built agent for validation: {agent_ref}')

            except ValueError as e:
                logger.error(f'Error building referenced agent {agent_ref}: {str(e)}')
                raise ValueError(
                    f'Failed to build referenced agent {agent_ref}: {str(e)}'
                ) from e
            except Exception:
                logger.exception(f'Error building referenced agent {agent_ref}')
                raise

        return agents_dict

    async def _build_inline_agents(
        self,
        inline_definitions: List[Tuple[str, Dict[str, Any]]],
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
    ) -> Dict[str, Agent]:
        """
        Build agents defined inline in the workflow YAML, so validation exercises the
        same LLM config resolution the workflow will use at run time.

        Args:
            inline_definitions: (name, agent_def) pairs from extract_inline_agent_definitions

        Returns:
            Dictionary mapping agent name to built Agent instance
        """
        agents_dict = {}

        for agent_name, agent_def in inline_definitions:
            try:
                logger.info(f'Building inline agent for validation: {agent_name}')

                yaml_config = agent_def.get('yaml_config')
                if yaml_config:
                    # Already an agent YAML document, so hand it over untouched
                    agent_yaml_content = yaml_config
                else:
                    agent_yaml_content = yaml.safe_dump(
                        {
                            'agent': {
                                key: value
                                for key, value in agent_def.items()
                                if key not in ARIUM_ONLY_AGENT_KEYS
                            }
                        },
                        sort_keys=False,
                    )

                agent = await self.agent_inference_service.create_agent_from_yaml(
                    agent_yaml_content,
                    agent_name,
                    access_token=access_token,
                    app_key=app_key,
                )

                input_filter = agent_def.get('input_filter')
                if input_filter is not None:
                    agent.input_filter = input_filter

                agents_dict[agent_name] = agent

            except ValueError as e:
                logger.error(f'Error building inline agent {agent_name}: {str(e)}')
                raise ValueError(
                    f'Failed to build inline agent {agent_name}: {str(e)}'
                ) from e
            except Exception:
                logger.exception(f'Error building inline agent {agent_name}')
                raise

        return agents_dict

    async def _resolve_workflow_current_version(
        self, workflow_name: str, namespace: str, namespace_id: str
    ) -> int:
        """
        Resolve current_version for a workflow by name+namespace_id, via a short-TTL
        cache so name-based lookups (no explicit version) don't hit the DB on every call.
        """
        return await resolve_entity_current_version(
            cache_manager=self.cache_manager,
            repository=self.workflow_repository,
            namespace_id=namespace_id,
            name=workflow_name,
            cache_key=get_workflow_current_version_cache_key(
                namespace_id, workflow_name
            ),
            ttl=self.current_version_cache_ttl,
            not_found_message=f'Workflow not found: {namespace}/{workflow_name}',
        )

    async def get_workflow_yaml_from_bucket(
        self, workflow_name: str, namespace: str, version: Optional[int] = None
    ) -> str:
        """
        Get workflow YAML content by name and namespace (for workflow references)

        This method is used to fetch subworkflow YAML when they
        have namespace/workflow_name references

        Args:
            workflow_name: The workflow name
            namespace: What the reference calls the namespace
            version: Specific version to fetch; defaults to the workflow's current_version

        Returns:
            str: The YAML content as string

        Raises:
            ValueError: If workflow not found
        """
        namespace_id = await self.namespace_service.id_of(namespace)
        if not is_usable(namespace_id, 'workflows', f'{namespace}/{workflow_name}'):
            raise ResourceNotFound(f'Workflow not found: {namespace}/{workflow_name}')

        resolved_version = version
        if resolved_version is None:
            resolved_version = await self._resolve_workflow_current_version(
                workflow_name, namespace, namespace_id
            )
        else:
            workflow = await self.workflow_repository.find_one(
                name=workflow_name, namespace_id=namespace_id
            )
            if not workflow:
                raise ResourceNotFound(
                    f'Workflow not found: {namespace}/{workflow_name}'
                )
            version_row = await self.workflow_version_repository.find_one(
                workflow_id=workflow.id,
                namespace_id=workflow.namespace_id,
                version=resolved_version,
            )
            if not version_row or version_row.is_deleted:
                raise ResourceNotFound(
                    f'Workflow YAML not found for workflow: {namespace}/{workflow_name}, version: {resolved_version}'
                )

        yaml_key = get_workflow_yaml_key(namespace_id, workflow_name, resolved_version)

        async def load_yaml() -> str:
            try:
                yaml_bytes = await run_in_pool(
                    Pool.STORAGE,
                    self.cloud_storage_manager.read_file,
                    self.bucket_name,
                    yaml_key,
                )
            except CloudStorageFileNotFoundError:
                logger.error(
                    f'YAML not found in cloud storage for workflow: {namespace}/{workflow_name}, version: {resolved_version}'
                )
                raise ResourceNotFound(
                    f'Workflow YAML not found for workflow: {namespace}/{workflow_name}, version: {resolved_version}'
                )
            return yaml_bytes.decode('utf-8')

        yaml_content = await self.cache_manager.read_through(
            get_workflow_yaml_cache_key(namespace_id, workflow_name, resolved_version),
            load_yaml,
            ttl=self.cache_ttl,
        )

        logger.info(
            f'Successfully retrieved workflow YAML - namespace: {namespace}, name: {workflow_name}, version: {resolved_version}'
        )
        return yaml_content

    async def _load_inlined_document(
        self, yaml_content: str
    ) -> Tuple[Optional[Dict[str, Any]], bool, List[YamlValidationError]]:
        """
        Parse workflow YAML and splice every subworkflow reference (at any nesting
        depth) in as an inline arium, which is the shape the models and the
        AriumBuilder validate.

        Returns:
            (document, inlined, errors). ``document`` is None when the YAML could
            not be parsed or a reference could not be resolved (``errors`` says
            why); ``inlined`` is True when a reference was spliced in, meaning the
            YAML string no longer matches the document.
        """
        yaml_data, errors = parse_yaml_document(yaml_content)
        if yaml_data is None:
            return None, False, errors

        arium_config = yaml_data.get('arium')
        if not isinstance(arium_config, dict):
            # Nothing to inline; the models report the missing or malformed arium
            return yaml_data, False, []

        try:
            inlined_arium = await inline_subworkflow_references(
                arium_config, self.get_workflow_yaml_from_bucket
            )
        except (ValueError, yaml.YAMLError) as e:
            return (
                None,
                False,
                [YamlValidationError(path='arium.ariums', message=str(e))],
            )
        except (AttributeError, TypeError):
            # Malformed ariums entries; the models report them with a path
            return yaml_data, False, []

        if inlined_arium is arium_config:
            return yaml_data, False, []
        yaml_data['arium'] = inlined_arium
        return yaml_data, True, []

    async def _check_document(
        self, yaml_data: Dict[str, Any]
    ) -> List[YamlValidationError]:
        """
        Validate a parsed, reference-inlined workflow document statically: the
        models, the graph rules, and that everything it names exists. Nothing is
        built, so no LLM is created.
        """
        report = validate_arium_document(
            yaml_data, function_names=self.tool_loader.function_node_registry
        )
        errors = list(report.errors)
        if not report.schema_valid:
            return errors

        # Several nodes can point at one agent; look each reference up once
        missing_agents: Dict[str, str] = {}
        for agent_ref in report.agent_refs:
            if agent_ref.reference not in missing_agents:
                missing_agents[agent_ref.reference] = await self._find_agent_error(
                    agent_ref.reference
                )
            if missing_agents[agent_ref.reference]:
                errors.append(
                    YamlValidationError(
                        path=agent_ref.path,
                        message=missing_agents[agent_ref.reference],
                    )
                )

        if report.tool_refs:
            tool_available = self.tool_loader.load_all_tools()
            found_tools: Dict[str, bool] = {}
            for tool_ref in report.tool_refs:
                if tool_ref.name not in found_tools:
                    found_tools[tool_ref.name] = bool(
                        await self.agent_crud_service.resolve_tool(
                            tool_ref.name, tool_available
                        )
                    )
                if not found_tools[tool_ref.name]:
                    errors.append(missing_tool_error(tool_ref))

        return errors

    async def _find_agent_error(self, agent_ref: str) -> str:
        """Why a ``namespace/name[@version]`` agent reference cannot be resolved,
        or an empty string when it can."""
        namespace, rest = agent_ref.split('/', 1)
        agent_name, version = parse_versioned_reference(rest)
        try:
            await self.agent_crud_service.get_agent_yaml_from_bucket(
                agent_name, namespace, version=version
            )
        except ValueError as e:
            return str(e)
        return ''

    async def validate_yaml(self, yaml_content: str) -> List[YamlValidationError]:
        """
        Validate workflow YAML without persisting or building anything.

        Subworkflow and agent references are resolved against stored workflows and
        agents, but no referenced agent is built and no LLM is created.

        Args:
            yaml_content: The YAML content to validate

        Returns:
            Every problem found, each with the path of the offending key; empty
            when the YAML is valid. Unlike create/update this does not construct
            the agents, so it cannot catch a failure that only happens there.
        """
        yaml_data, _, errors = await self._load_inlined_document(yaml_content)
        if yaml_data is None:
            return errors
        return await self._check_document(yaml_data)

    async def _validate_yaml_content(
        self,
        yaml_content: str,
        namespace: str,
        workflow_name: str,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
    ) -> None:
        """
        Validate YAML content by attempting to build a workflow from it

        Args:
            yaml_content: The YAML content to validate
            namespace: The namespace for logging purposes
            workflow_name: The workflow name for logging purposes

        Raises:
            ValueError: If YAML is invalid or workflow cannot be built
        """
        try:
            # Recursively inline subworkflow references at any nesting depth, then
            # check the document statically before building anything.
            yaml_data, inlined, errors = await self._load_inlined_document(yaml_content)
            if yaml_data is not None:
                errors = await self._check_document(yaml_data)
            if errors:
                raise ValueError(format_validation_errors(errors))

            inlined_arium = yaml_data['arium']
            if inlined:
                # Rebuild the YAML string the AriumBuilder validates
                yaml_content = yaml.dump(
                    yaml_data, default_flow_style=False, sort_keys=False
                )

            # Extract and build referenced agents (at any nesting depth)
            agent_references = extract_agent_references(inlined_arium)
            agents_dict = {}

            if agent_references:
                logger.info(
                    f'Building {len(agent_references)} referenced agents for validation'
                )
                agents_dict = await self._build_referenced_agents(
                    agent_references, access_token, app_key
                )

            # Agents written inline in the workflow YAML need building here too, so
            # validation resolves their LLM config the same way a run does
            inline_definitions = extract_inline_agent_definitions(inlined_arium)
            if inline_definitions:
                logger.info(
                    f'Building {len(inline_definitions)} inline agents for validation'
                )
                agents_dict.update(
                    await self._build_inline_agents(
                        inline_definitions, access_token, app_key
                    )
                )

            # Validate workflow with pre-built agents and inlined subworkflows
            arium_instance = AriumBuilder.from_yaml(
                yaml_str=yaml_content,
                agents=agents_dict,
                function_registry=self.tool_loader.function_node_registry,
                access_token=access_token,
                app_key=app_key,
            ).build()

            # compile to verify whether the graph is correct
            arium_instance.compile()

            logger.info(
                f'YAML validation successful for namespace: {namespace}, workflow: {workflow_name}'
            )
        except ValueError as e:
            logger.error(
                f'YAML validation failed for namespace: {namespace}, workflow: {workflow_name}: {str(e)}'
            )
            raise InvalidDefinitionError(
                f'Invalid workflow YAML configuration: {str(e)}'
            ) from e
        except (AccessDenied, BlockingPoolBusyError):
            raise  # retryable overload: the app answers 503, not a 400
        except Exception as e:
            # Not a validation error: keep the details in the log, out of the response
            logger.exception(
                f'YAML validation failed unexpectedly for namespace: {namespace}, workflow: {workflow_name}'
            )
            raise InvalidDefinitionError(
                'Invalid workflow YAML configuration: unknown reason'
            ) from e

    async def create_workflow(
        self,
        name: str,
        namespace: str,
        yaml_content: str,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
    ) -> dict:
        """
        Create a new workflow (DB + cloud storage)

        Args:
            name: The workflow name
            namespace: The namespace name (will be created if doesn't exist)
            yaml_content: YAML configuration content

        Returns:
            dict: Created workflow details including YAML content

        Raises:
            ValueError: If workflow already exists or validation fails
        """
        logger.info(f'Creating workflow - namespace: {namespace}, name: {name}')

        # Validate workflow name
        validate_agent_workflow_name(name, type='workflow')

        named_id = await self.namespace_service.id_of(namespace)
        await check_yaml_references(
            self.workflow_repository.session,
            named_id,
            'workflows',
            yaml_content,
            WORKFLOW_YAML,
        )

        # Validate YAML content before proceeding
        with seen_from(named_id):
            await self._validate_yaml_content(
                yaml_content, namespace, name, access_token, app_key
            )

        # Get or create namespace first
        namespace_dict = await self.namespace_service.get_or_create_namespace(namespace)
        namespace_id = namespace_dict['id']

        # Check if workflow with this name already exists in this namespace
        existing_workflow = await self.workflow_repository.find_one(
            name=name, namespace_id=namespace_id
        )
        if existing_workflow:
            logger.warning(
                f'Workflow already exists with name: {name} in namespace: {namespace_dict["name"]}'
            )
            raise ValueError(
                f'Workflow already exists with name: {name} in namespace: {namespace_dict["name"]}'
            )

        # Strict invalidation around the creation (lists, and any lookup of this
        # name); the new workflow is cached by its first read, never written here.
        async with self.cache_manager.invalidating(
            get_workflows_list_cache_key(None),
            get_workflows_list_cache_key(namespace_id),
            get_workflow_current_version_cache_key(namespace_id, name),
            get_workflow_yaml_cache_key(namespace_id, name, 1),
        ):
            # Create workflow identity row, then its first version row. These are two
            # separate, non-atomic calls; if the second one fails, compensate by
            # removing the identity row rather than leaving an orphaned workflow with
            # zero versions that would permanently block this (name, namespace) pair.
            workflow = await self.workflow_repository.create(
                name=name, namespace_id=namespace_id, current_version=1
            )
            try:
                await self.workflow_version_repository.create(
                    workflow_id=workflow.id,
                    namespace_id=workflow.namespace_id,
                    version=1,
                    is_deleted=False,
                )
            except Exception:
                logger.error(
                    f'Failed to create first version for workflow {workflow.id} - rolling back identity row'
                )
                await self.workflow_repository.delete_all(
                    id=workflow.id, namespace_id=workflow.namespace_id
                )
                raise

            # Upload YAML to cloud storage. If this fails (storage error, busy pool,
            # cancelled request), roll back the identity and version rows (the FK
            # cascade removes the version row), as agent create does, so a failed
            # upload doesn't leave a YAML-less workflow blocking this name.
            yaml_key = get_workflow_yaml_key(namespace_id, name, 1)
            yaml_bytes = yaml_content.encode('utf-8')
            try:
                await run_in_pool(
                    Pool.STORAGE,
                    self.cloud_storage_manager.save_small_file,
                    file_content=yaml_bytes,
                    bucket_name=self.bucket_name,
                    key=yaml_key,
                    disable_cache=True,
                )
            except BaseException:
                # Roll back, then re-raise: a busy pool still answers 503.
                logger.error(
                    f'Failed to upload YAML for new workflow {workflow.id} - rolling back identity and version rows'
                )
                await self.workflow_repository.delete_all(
                    id=workflow.id, namespace_id=workflow.namespace_id
                )
                raise

        # Build response with YAML content
        workflow_dict = workflow.to_dict()
        workflow_dict['version'] = 1
        workflow_dict['yaml_content'] = yaml_content

        logger.info(
            f'Successfully created workflow - namespace: {namespace}, name: {name}'
        )
        return workflow_dict

    async def get_workflow(
        self, workflow_id: UUID, version: Optional[int] = None
    ) -> dict:
        """
        Get workflow by ID with YAML content

        Args:
            workflow_id: The workflow UUID
            version: Specific version to fetch; defaults to the workflow's current_version

        Returns:
            dict: Workflow details including YAML content, with 'version' set to
                whichever version was actually resolved

        Raises:
            ValueError: If workflow not found
        """

        async def load_workflow() -> Optional[str]:
            with system_scope('filling a cache that everyone reads'):
                copies = await self.workflow_repository.find_copies(workflow_id)
            return to_cache(copies, Workflow.to_dict) if copies else None

        cached_workflow = await self.cache_manager.read_through(
            get_workflow_by_id_cache_key(workflow_id), load_workflow, ttl=self.cache_ttl
        )
        workflow_dict = from_cache(cached_workflow) if cached_workflow else None
        if workflow_dict is None:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')
        if not is_usable(workflow_dict['namespace_id'], 'workflows', workflow_id):
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        resolved_version = (
            version if version is not None else workflow_dict['current_version']
        )

        if version is not None:
            version_row = await self.workflow_version_repository.find_one(
                workflow_id=workflow_id,
                namespace_id=workflow_dict['namespace_id'],
                version=version,
            )
            if not version_row or version_row.is_deleted:
                raise ResourceNotFound(
                    f'Workflow YAML not found for workflow ID: {workflow_id}, version: {version}'
                )

        # Fetch YAML from cloud storage (with caching)
        yaml_key = get_workflow_yaml_key(
            workflow_dict['namespace_id'], workflow_dict['name'], resolved_version
        )

        async def load_yaml() -> str:
            try:
                yaml_bytes = await run_in_pool(
                    Pool.STORAGE,
                    self.cloud_storage_manager.read_file,
                    self.bucket_name,
                    yaml_key,
                )
            except CloudStorageFileNotFoundError:
                logger.error(
                    f'YAML not found in cloud storage for workflow ID: {workflow_id}, version: {resolved_version}'
                )
                raise ResourceNotFound(
                    f'Workflow YAML not found for workflow ID: {workflow_id}, version: {resolved_version}'
                )
            return yaml_bytes.decode('utf-8')

        yaml_content = await self.cache_manager.read_through(
            get_workflow_yaml_cache_key(
                workflow_dict['namespace_id'], workflow_dict['name'], resolved_version
            ),
            load_yaml,
            ttl=self.cache_ttl,
        )

        # Add version/YAML to response
        workflow_dict['version'] = resolved_version
        workflow_dict['yaml_content'] = yaml_content

        logger.info(
            f'Successfully retrieved workflow - ID: {workflow_id}, version: {resolved_version}'
        )
        return workflow_dict

    async def update_workflow(
        self,
        workflow_id: UUID,
        yaml_content: str,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        version: Optional[int] = None,
        create_new_version: bool = False,
    ) -> dict:
        """
        Update a workflow's YAML configuration - either in place, or as a new version

        Args:
            workflow_id: The workflow UUID
            yaml_content: Updated YAML configuration content
            version: Which existing version to edit in place, or branch a new version
                from; defaults to the workflow's current_version
            create_new_version: If True, create a new version instead of editing
                `version` in place. The new version never becomes current_version
                automatically - it must be explicitly promoted.

        Returns:
            dict: Updated workflow details, with 'version' set to whichever version
                was actually written

        Raises:
            ValueError: If workflow (or the target version) not found, or validation fails
        """
        logger.info(
            f'Updating workflow - ID: {workflow_id}, version: {version}, create_new_version: {create_new_version}'
        )

        # Fetch workflow from DB
        workflow = await self.workflow_repository.find_one(
            id=workflow_id, changing=True
        )
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        target_version = version if version is not None else workflow.current_version

        await check_yaml_references(
            self.workflow_repository.session,
            workflow.namespace_id,
            'workflows',
            yaml_content,
            WORKFLOW_YAML,
        )

        # Validate YAML content. What it names is looked up from its own namespace.
        with seen_from(workflow.namespace_id):
            await self._validate_yaml_content(
                yaml_content,
                workflow.namespace_id,
                workflow.name,
                access_token,
                app_key,
            )

        if create_new_version:
            existing_versions = await self.workflow_version_repository.find(
                workflow_id=workflow.id,
                namespace_id=workflow.namespace_id,
                limit=100000,
            )
            source_version = next(
                (v for v in existing_versions if v.version == target_version), None
            )
            if not source_version or source_version.is_deleted:
                raise ValueError(
                    f'Workflow {workflow_id} has no version {target_version} to branch from'
                )
            write_version = max(v.version for v in existing_versions) + 1
            try:
                new_version = await self.workflow_version_repository.create(
                    workflow_id=workflow.id,
                    namespace_id=workflow.namespace_id,
                    version=write_version,
                    is_deleted=False,
                )
            except IntegrityError as error:
                if is_gone(error):
                    raise MovedMeanwhile() from error
                # Another concurrent create_new_version call already took write_version.
                raise ValueError(
                    f'Concurrent version creation conflict for workflow {workflow_id} - please retry'
                )
        else:
            existing_version = await self.workflow_version_repository.find_one(
                workflow_id=workflow.id,
                namespace_id=workflow.namespace_id,
                version=target_version,
            )
            if not existing_version or existing_version.is_deleted:
                raise ValueError(
                    f'Workflow {workflow_id} has no version {target_version} to update'
                )
            write_version = target_version

        # Strict invalidation around the write: with Redis down this fails (503)
        # before storage changes, and a read racing the edit can never put the
        # old YAML back for this version. When branching, the new version row
        # already exists, so it is rolled back on ANY failure before the upload
        # lands: the strict pre-invalidation, a refused or failed upload, or a
        # cancelled request. An in-place edit has no new row to remove.
        uploaded = False
        try:
            async with (
                self.cache_manager.invalidating(
                    get_workflow_yaml_cache_key(
                        workflow.namespace_id, workflow.name, write_version
                    ),
                    get_workflows_list_cache_key(None),
                    get_workflows_list_cache_key(workflow.namespace_id),
                ),
                # Last, so that a move waits for the file and nothing else.
                held_in_place(
                    self.workflow_repository.session,
                    WORKFLOW,
                    workflow.id,
                    workflow.namespace_id,
                    yaml_content,
                ),
            ):
                yaml_key = get_workflow_yaml_key(
                    workflow.namespace_id, workflow.name, write_version
                )
                await run_in_pool(
                    Pool.STORAGE,
                    self.cloud_storage_manager.save_small_file,
                    file_content=yaml_content.encode('utf-8'),
                    bucket_name=self.bucket_name,
                    key=yaml_key,
                    disable_cache=True,
                )
                uploaded = True
        except BaseException:
            # Roll back, then re-raise: a busy pool or Redis outage still answers 503.
            if create_new_version and not uploaded:
                logger.error(
                    f'Failed to write YAML for new version {write_version} of workflow {workflow_id} - rolling back the new version row'
                )
                # The caller may no longer see it: it may just have been moved.
                with system_scope('undoing a version without a file'):
                    # By its own id: a move takes it to another namespace.
                    await self.workflow_version_repository.delete_all(id=new_version.id)
            raise

        # Build response
        workflow_dict = workflow.to_dict()
        workflow_dict['version'] = write_version
        workflow_dict['yaml_content'] = yaml_content

        logger.info(
            f'Successfully updated workflow - ID: {workflow_id}, version: {write_version}'
        )
        return workflow_dict

    async def delete_workflow(self, workflow_id: UUID) -> bool:
        """
        Delete workflow (DB + cloud storage)

        Args:
            workflow_id: The workflow UUID

        Returns:
            bool: Success status

        Raises:
            ValueError: If workflow not found
        """
        logger.info(f'Deleting workflow - ID: {workflow_id}')

        # Fetch workflow from DB
        workflow = await self.workflow_repository.find_one(
            id=workflow_id, changing=True
        )
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        # Fetch every version so we can clean up storage/caches for each of them
        # before the identity row (and, via FK cascade, the version rows) are deleted.
        versions = await self.workflow_version_repository.find(
            workflow_id=workflow.id,
            namespace_id=workflow.namespace_id,
            limit=100000,
        )

        cache_keys = [
            get_workflow_by_id_cache_key(workflow_id),
            get_workflow_current_version_cache_key(
                workflow.namespace_id, workflow.name
            ),
            get_workflows_list_cache_key(None),
            get_workflows_list_cache_key(workflow.namespace_id),
        ] + [
            get_workflow_yaml_cache_key(workflow.namespace_id, workflow.name, v.version)
            for v in versions
        ]
        async with self.cache_manager.invalidating(*cache_keys):
            # Delete from DB (cascades to workflow_versions)
            await self.workflow_repository.delete_all(
                id=workflow.id, namespace_id=workflow.namespace_id
            )
            # A move takes the versions along, a delete removes them. The id alone
            # would find another namespace's copy.
            with system_scope('see whether it was moved instead of deleted'):
                if versions and await self.workflow_version_repository.find_one(
                    id=versions[0].id
                ):
                    raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

            async def _delete_version_yaml(version: int) -> None:
                yaml_key = get_workflow_yaml_key(
                    workflow.namespace_id, workflow.name, version
                )
                try:
                    await asyncio.to_thread(
                        self.cloud_storage_manager.delete_file,
                        self.bucket_name,
                        yaml_key,
                    )
                except Exception as e:
                    logger.error(f'Failed to delete YAML from cloud storage: {str(e)}')
                    # Continue - DB record is deleted

            await asyncio.gather(*(_delete_version_yaml(v.version) for v in versions))

        logger.info(f'Successfully deleted workflow - ID: {workflow_id}')
        return True

    async def list_workflows(self, namespace: Optional[str] = None) -> List[dict]:
        """
        List workflows from database with optional namespace filtering

        Args:
            namespace: Optional namespace to filter workflows

        Returns:
            List[dict]: List of workflows (without YAML content)
        """

        namespace_id = (
            await self.namespace_service.id_of(namespace) if namespace else None
        )

        async def load() -> str:
            if namespace_id:
                workflows = await self.workflow_repository.find(
                    namespace_id=namespace_id
                )
            else:
                workflows = await self.workflow_repository.find()
            return json.dumps([workflow.to_dict() for workflow in workflows])

        if sees_everything():
            cached_list = await self.cache_manager.read_through(
                get_workflows_list_cache_key(namespace_id),
                load,
                ttl=1800,  # 30 min
            )
        else:
            cached_list = await load()
        workflows_list = json.loads(cached_list)

        logger.info(
            f'Successfully retrieved {len(workflows_list)} workflows - namespace: {namespace}'
        )
        return workflows_list

    async def promote_workflow_version(self, workflow_id: UUID, version: int) -> dict:
        """
        Make an existing version the workflow's current_version

        Args:
            workflow_id: The workflow UUID
            version: The version to promote

        Returns:
            dict: Updated workflow details

        Raises:
            ValueError: If workflow not found, or the version doesn't exist / is deleted
        """
        logger.info(f'Promoting workflow {workflow_id} to version {version}')

        workflow = await self.workflow_repository.find_one(
            id=workflow_id, changing=True
        )
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        target_version = await self.workflow_version_repository.find_one(
            workflow_id=workflow.id,
            namespace_id=workflow.namespace_id,
            version=version,
        )
        if not target_version or target_version.is_deleted:
            raise ValueError(
                f'Workflow {workflow_id} has no live version {version} to promote'
            )

        # Strict: default reads resolve current_version through these keys, so
        # an acknowledged promotion must be visible to them.
        async with self.cache_manager.invalidating(
            get_workflow_by_id_cache_key(workflow_id),
            get_workflow_current_version_cache_key(
                workflow.namespace_id, workflow.name
            ),
            get_workflows_list_cache_key(None),
            get_workflows_list_cache_key(workflow.namespace_id),
        ):
            updated_workflow = await self.workflow_repository.find_one_and_update(
                {'id': workflow.id, 'namespace_id': workflow.namespace_id},
                current_version=version,
                refresh=True,
            )

        # Moved since it was loaded.
        if not updated_workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        logger.info(
            f'Successfully promoted workflow {workflow_id} to version {version}'
        )
        return updated_workflow.to_dict()

    async def list_workflow_versions(self, workflow_id: UUID) -> List[dict]:
        """
        List every live (non-deleted) version of a workflow

        Args:
            workflow_id: The workflow UUID

        Returns:
            List[dict]: Versions sorted ascending, each annotated with 'is_current'

        Raises:
            ValueError: If workflow not found
        """
        workflow = await self.workflow_repository.find_one(id=workflow_id)
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        versions = await self.workflow_version_repository.find(
            workflow_id=workflow.id,
            namespace_id=workflow.namespace_id,
            limit=100000,
        )

        version_dicts = []
        for workflow_version in sorted(versions, key=lambda v: v.version):
            if workflow_version.is_deleted:
                continue
            version_dict = workflow_version.to_dict()
            version_dict['is_current'] = (
                workflow_version.version == workflow.current_version
            )
            version_dicts.append(version_dict)

        return version_dicts

    async def delete_workflow_version(self, workflow_id: UUID, version: int) -> bool:
        """
        Soft-delete a single version of a workflow

        The current_version is never left dangling: deleting the version that is
        currently current_version is rejected until a different version is
        promoted first. Version numbers are never reused.

        Args:
            workflow_id: The workflow UUID
            version: The version to delete

        Returns:
            bool: Success status

        Raises:
            ValueError: If workflow/version not found, or version is the current_version
        """
        logger.info(f'Deleting workflow {workflow_id} version {version}')

        workflow = await self.workflow_repository.find_one(
            id=workflow_id, changing=True
        )
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')

        if version == workflow.current_version:
            raise ValueError(
                f'Cannot delete version {version} of workflow {workflow_id} because it is '
                'the current version - promote a different version first'
            )

        target_version = await self.workflow_version_repository.find_one(
            workflow_id=workflow.id,
            namespace_id=workflow.namespace_id,
            version=version,
        )
        if not target_version or target_version.is_deleted:
            raise ResourceNotFound(
                f'Workflow {workflow_id} has no live version {version} to delete'
            )

        async with self.cache_manager.invalidating(
            get_workflow_yaml_cache_key(workflow.namespace_id, workflow.name, version)
        ):
            await self.workflow_version_repository.find_one_and_update(
                {
                    'workflow_id': workflow.id,
                    'namespace_id': workflow.namespace_id,
                    'version': version,
                },
                is_deleted=True,
            )

        logger.info(f'Successfully deleted workflow {workflow_id} version {version}')
        return True
