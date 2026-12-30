import time
from typing import Any, Dict, List, Optional, Callable, Tuple
from uuid import UUID
import yaml

from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from agents_module.utils.agent_guardrails import (
    guardrail_llm_provider,
    guardrails,
)
from flo_ai import BaseMessage, FloUtils, Arium, Agent
from flo_cloud.cloud_storage import CloudStorageManager
from common_module.blocking_io import BlockingPoolBusyError, Pool, run_in_pool
from common_module.errors import ResourceNotFound
from common_module.log.logger import logger
from agents_module.utils.arium_builder import arium_builder
from agents_module.utils.reference_checks import check_model_references
from agents_module.utils.workflow_utils import get_workflow_yaml_key
from agents_module.utils.cache_utils import (
    get_workflow_current_version_cache_key,
    get_workflow_yaml_cache_key,
)
from agents_module.utils.version_reference_utils import (
    parse_versioned_reference,
    resolve_entity_current_version,
)
from agents_module.utils.workflow_reference_utils import (
    ARIUM_ONLY_AGENT_KEYS,
    extract_agent_references,
    extract_inline_agent_definitions,
    extract_rootflo_router_models,
    inline_subworkflow_references,
)
from flo_ai.arium import AriumEventType, AriumEvent, MessageMemoryItem
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.agent_inference_service import AgentInferenceService
from agents_module.utils.tool_authorization import guard_function_nodes
from authz_module import AccessDenied, ResourceRef
from authz_module.enforcement import is_usable
from authz_module.scope import run_scope, seen_from, working_namespace
from agents_module.utils.trace_utils import serialize_memory_trace
from namespaces_module.services.namespace_service import NamespaceService
from tools_module.registry.tool_loader import ToolLoader


class WorkflowInferenceService:
    """Service for handling workflow inference operations"""

    def __init__(
        self,
        cloud_storage_manager: CloudStorageManager,
        cache_manager: CacheManager,
        bucket_name: str,
        workflow_repository: Optional[SQLAlchemyRepository[Workflow]] = None,
        workflow_version_repository: Optional[
            SQLAlchemyRepository[WorkflowVersion]
        ] = None,
        agent_crud_service: Optional[AgentCrudService] = None,
        tool_loader: Optional[ToolLoader] = None,
        agent_inference_service: Optional[AgentInferenceService] = None,
        guardrails_engine: Optional[Any] = None,
        *,
        namespace_service: NamespaceService,
    ):
        """
        Initialize the workflow inference service

        Args:
            cloud_storage_manager: Cloud storage manager instance
            cache_manager: Cache manager instance
            bucket_name: Name of the bucket containing workflow YAML files
            workflow_repository: Workflow repository, used to resolve current_version
                for name-based lookups (i.e. no explicit version given)
            workflow_version_repository: WorkflowVersion repository, used to reject
                explicitly requested versions that don't exist or are soft-deleted
            agent_crud_service: Agent CRUD service for fetching agent YAMLs
            tool_loader: Unused; agent tools are loaded by agent_inference_service
            agent_inference_service: Agent inference service, used to build the
                agents a workflow references so they get the same LLM config
                resolution and tool support as standalone agents
            guardrails_engine: Guardrails engine. Agents run unguarded when absent,
                so entry points that do not build the guardrails stack still work.
            namespace_service: Finds the namespace that a reference names
        """
        self.cloud_storage_manager = cloud_storage_manager
        self.guardrails_engine = guardrails_engine
        self.namespace_service = namespace_service
        self.bucket_name = bucket_name
        self.cache_manager = cache_manager
        self.workflow_repository = workflow_repository
        self.workflow_version_repository = workflow_version_repository
        self.agent_crud_service = agent_crud_service
        self.tool_loader = tool_loader
        self.agent_inference_service = agent_inference_service
        self.current_version_cache_ttl = (
            60  # short TTL for name-based version resolution
        )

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

    async def find_workflow(self, workflow_id: UUID) -> Workflow:
        """Where a workflow is now. It may have moved since a run was queued, and
        another one may have its old name.

        Raises:
            ResourceNotFound: If it is gone, or the caller can't see it
        """
        workflow = await self.workflow_repository.find_one(id=workflow_id)
        if not workflow:
            raise ResourceNotFound(f'Workflow not found with ID: {workflow_id}')
        return workflow

    async def fetch_workflow_yaml(
        self, workflow_name: str, namespace: str, version: Optional[int] = None
    ) -> str:
        """
        Fetch workflow YAML configuration from cloud storage

        Args:
            workflow_name: The name of the workflow
            namespace: The workflow's namespace: its id, or what a reference calls it
            version: Specific version to fetch; defaults to the workflow's current_version

        Returns:
            str: YAML content as string
        """
        namespace_id = await self.namespace_service.id_of(namespace)
        if not is_usable(namespace_id, 'workflows', f'{namespace}/{workflow_name}'):
            raise ResourceNotFound(f'Workflow not found: {namespace}/{workflow_name}')

        resolved_version = version
        if resolved_version is None:
            resolved_version = await self._resolve_workflow_current_version(
                workflow_name, namespace, namespace_id
            )
        elif (
            self.workflow_version_repository is not None
            and self.workflow_repository is not None
        ):
            # Explicit version: reject it if it doesn't exist or was soft-deleted,
            # so a deleted version can't be run just because its YAML still lives
            # in the bucket (delete-version is a soft delete).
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
        cache_key = get_workflow_yaml_cache_key(
            namespace_id, workflow_name, resolved_version
        )

        async def load() -> str:
            yaml_bytes: bytes = await run_in_pool(
                Pool.STORAGE,
                self.cloud_storage_manager.read_file,
                self.bucket_name,
                yaml_key,
            )
            return yaml_bytes.decode('utf-8')

        yaml_content = await self.cache_manager.read_through(cache_key, load, ttl=3600)

        logger.info(
            f'Successfully fetched workflow YAML for namespace: {namespace}, workflow: {workflow_name}, version: {resolved_version}'
        )
        return yaml_content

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
                    f'Fetching and building agent: namespace={namespace}, agent_name={agent_name}, version={version}'
                )

                namespace_id = await self.namespace_service.id_of(namespace)

                # Use AgentCrudService to fetch agent YAML (handles caching automatically)
                agent_yaml_content = (
                    await self.agent_crud_service.get_agent_yaml_from_bucket(
                        agent_name, namespace, version=version
                    )
                )

                # Build through the agent service so workflow agents get the same
                # LLM config resolution and tool support as standalone agents
                with seen_from(namespace_id):  # its links are its own
                    agent = await self.agent_inference_service.create_agent_from_yaml(
                        agent_yaml_content,
                        agent_ref,
                        access_token=access_token,
                        app_key=app_key,
                        namespace=namespace_id,  # the referenced agent's namespace
                        principal_agent_id=agent_name,  # bare name, version stripped
                    )

                agents_dict[agent_ref] = agent
                logger.info(f'Successfully built agent: {agent_ref}')

            except (AccessDenied, BlockingPoolBusyError):
                raise  # retryable overload: the app answers 503, not a build error
            except ResourceNotFound as e:
                raise ResourceNotFound(
                    f'Failed to build referenced agent {agent_ref}: {e}'
                ) from e
            except Exception as e:
                logger.error(f'Error building referenced agent {agent_ref}: {str(e)}')
                raise ValueError(
                    f'Failed to build referenced agent {agent_ref}: {str(e)}'
                )

        return agents_dict

    async def _build_inline_agents(
        self,
        inline_definitions: List[Tuple[str, Dict[str, Any]]],
        namespace: Optional[str] = None,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        links_of: Optional[Dict[int, str]] = None,
    ) -> Dict[str, Agent]:
        """
        Build agents defined inline in the workflow YAML.

        AriumBuilder would otherwise build these itself, and it has no database access,
        so a `provider: rootflo` model_id never resolves to its LlmInferenceConfig and
        every configured parameter is dropped. Building them here routes them through
        the same path standalone agents use.

        Args:
            inline_definitions: (name, agent_def) pairs from extract_inline_agent_definitions
            namespace: The workflow's namespace, used as the guardrail principal
            links_of: For the definitions that come from a subworkflow, its
                namespace by the ``id()`` of the definition

        Returns:
            Dictionary mapping agent name to built Agent instance
        """
        agents_dict = {}

        for agent_name, agent_def in inline_definitions:
            try:
                logger.info(f'Building inline agent: {agent_name}')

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

                followed = (links_of or {}).get(id(agent_def))
                with seen_from(followed or working_namespace()):
                    agent = await self.agent_inference_service.create_agent_from_yaml(
                        agent_yaml_content,
                        agent_name,
                        access_token=access_token,
                        app_key=app_key,
                        namespace=namespace,
                    )

                # AriumBuilder applies this only on the path we are bypassing, so
                # without it the agent would read every prior node's output.
                input_filter = agent_def.get('input_filter')
                if input_filter is not None:
                    agent.input_filter = input_filter

                agents_dict[agent_name] = agent
                logger.info(f'Successfully built inline agent: {agent_name}')

            except (AccessDenied, BlockingPoolBusyError):
                raise  # retryable overload: the app answers 503, not a build error
            except Exception as e:
                logger.error(f'Error building inline agent {agent_name}: {str(e)}')
                raise ValueError(f'Failed to build inline agent {agent_name}: {str(e)}')

        return agents_dict

    async def create_workflow_from_yaml(
        self,
        yaml_content: str,
        workflow_name: str,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        namespace: Optional[str] = None,
    ):
        """
        Create workflow instance from YAML configuration

        Args:
            yaml_content: YAML configuration content
            workflow_name: The name of the workflow for logging purposes
            namespace: The workflow's namespace, which selects the guardrail
                policy for the nodes built here. Inline agents carry no
                namespace of their own — unlike a `namespace/name` reference —
                so the workflow's own is the only one that applies. Omitted
                means unguarded, for callers that never had a namespace.

        Returns:
            Workflow instance created from YAML
        """
        logger.info(f'Creating workflow from YAML for workflow: {workflow_name}')

        # Recursively inline subworkflow references at any nesting depth, then
        # rebuild the YAML string the AriumBuilder consumes.
        yaml_data = yaml.safe_load(yaml_content) or {}
        arium_config = yaml_data.get('arium', {}) or {}
        origins: Dict[int, str] = {}
        inlined_arium = await inline_subworkflow_references(
            arium_config, self.fetch_workflow_yaml, origins=origins
        )
        # A subworkflow's agents and routers follow their links from its namespace.
        links_of = {
            key: await self.namespace_service.id_of(name)
            for key, name in origins.items()
        }
        if inlined_arium is not arium_config:
            yaml_data['arium'] = inlined_arium
            yaml_content = yaml.dump(
                yaml_data, default_flow_style=False, sort_keys=False
            )

        if namespace and self.workflow_repository is not None:
            await check_model_references(
                self.workflow_repository.session, namespace, yaml_data
            )

        # Extract and build referenced agents (at any nesting depth)
        agent_references = extract_agent_references(inlined_arium)
        agents_dict = {}

        if agent_references:
            logger.info(
                f'Building {len(agent_references)} referenced agents for workflow {workflow_name}'
            )
            agents_dict = await self._build_referenced_agents(
                agent_references, access_token, app_key
            )

        # Agents written inline in the workflow YAML need building here too, so their
        # LLM config resolves the same way a referenced agent's does
        inline_definitions = extract_inline_agent_definitions(inlined_arium)
        if inline_definitions:
            logger.info(
                f'Building {len(inline_definitions)} inline agents for workflow {workflow_name}'
            )
            agents_dict.update(
                await self._build_inline_agents(
                    inline_definitions, namespace, access_token, app_key, links_of
                )
            )

        # The routers' models, which the builder can't look up itself
        router_configs = {}
        for model in extract_rootflo_router_models(inlined_arium):
            with seen_from(links_of.get(id(model)) or working_namespace()):
                config = await self.agent_inference_service.get_rootflo_llm_config(
                    model
                )
            router_configs[model['model_id']] = config

        # Build workflow with pre-built agents and inlined subworkflows.
        #
        # Every agent above is guarded as it is built. The decorator covers
        # what this service does not construct itself: each router's model,
        # which the builder creates. Without it a workflow was only as
        # guarded as its nodes happened to be declared.
        # No access token: nothing the builder makes itself calls floware.
        workflow_builder = arium_builder(
            lambda model: self.agent_inference_service.create_router_llm(
                router_configs[model.model_id], model
            )
        ).from_yaml(
            agents=agents_dict,
            yaml_str=yaml_content,
            function_registry=guard_function_nodes(
                ResourceRef('workflow', workflow_name),
                self.tool_loader.function_node_registry,
                self._function_node_kinds(),
            ),
            guardrail_provider=guardrail_llm_provider(
                self.guardrails_engine, namespace
            ),
        )
        workflow = workflow_builder.build()

        logger.info(f'Successfully created workflow for workflow: {workflow_name}')
        return workflow

    def _function_node_kinds(self) -> Dict[str, str]:
        tools = self.tool_loader.get_available_tools()
        if not isinstance(tools, dict):
            return {}
        return {
            name: metadata.get('category') or 'tool'
            for name, metadata in tools.items()
            if isinstance(metadata, dict)
        }

    async def run_workflow_inference(
        self,
        workflow: Arium,
        inputs: List[BaseMessage] | str,
        variables: Dict[str, Any],
        workflow_name: str,
        output_json_enabled: bool = True,
        event_callback: Optional[Callable[[AriumEvent], None]] = None,
        events_filter: Optional[List[AriumEventType]] = None,
    ) -> tuple[str, float, List[Dict[str, Any]]]:
        """
        Run workflow inference with provided variables

        Args:
            workflow: Workflow instance
            inputs: Inputs to use for inference
            variables: Variables to pass to the workflow
            workflow_name: The name of the workflow for logging purposes
            output_json_enabled: Whether to extract JSON from the response
            event_callback: Optional callback function for workflow events
            events_filter: Optional list of event types to filter

        Returns:
            tuple: (result, execution_time, trace) — trace is the full
                per-node memory (every node's output plus the initial
                inputs), serialized for history.json.
        """
        logger.info(
            f'Running inference for workflow {workflow_name} with variables: {list(variables.keys())}'
        )
        start_time = time.time()

        # Convert string input to list if necessary
        if isinstance(inputs, str):
            processed_inputs = [inputs]
        else:
            processed_inputs = inputs

        # Run workflow inference with optional event streaming
        with guardrails():
            result_list: List[MessageMemoryItem] = await workflow.run(
                processed_inputs,
                variables=variables,
                event_callback=event_callback,
                events_filter=events_filter,
            )

        result_str = str(result_list[-1].result.content)
        trace = serialize_memory_trace(result_list)

        # Conditionally extract JSON based on output_json_enabled flag
        if output_json_enabled:
            result = FloUtils.extract_jsons_from_string(result_str)
        else:
            result = result_str

        execution_time = time.time() - start_time
        logger.info(
            f'Successfully completed inference for workflow {workflow_name} in {execution_time:.2f} seconds'
        )

        return result, execution_time, trace

    async def perform_inference(
        self,
        workflow_name: str,
        namespace: str,
        variables: Dict[str, Any],
        inputs: List[BaseMessage] | str,
        output_json_enabled: bool = True,
        event_callback: Optional[Callable[[AriumEvent], None]] = None,
        events_filter: Optional[List[AriumEventType]] = None,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        version: Optional[int] = None,
    ) -> tuple[str, float]:
        """
        Complete inference workflow: fetch YAML, create workflow, run inference

        Args:
            workflow_name: The ID of the workflow
            namespace: What the caller calls the workflow's namespace
            variables: Variables to pass to the workflow
            inputs: Inputs to use for inference
            output_json_enabled: Whether to extract JSON from the response
            event_callback: Optional callback function for workflow events
            events_filter: Optional list of event types to filter
            version: Specific version to run; defaults to the workflow's current_version

        Returns:
            tuple: (result, execution_time)
        """

        # Fetch workflow YAML
        yaml_content = await self.fetch_workflow_yaml(workflow_name, namespace, version)

        namespace_id = await self.namespace_service.id_of(namespace)
        with run_scope(namespace_id):
            # Create workflow from YAML
            workflow = await self.create_workflow_from_yaml(
                yaml_content,
                workflow_name,
                access_token,
                app_key,
                namespace=namespace_id,
            )

            # Run inference with optional event streaming
            result, execution_time, _trace = await self.run_workflow_inference(
                workflow,
                inputs,
                variables,
                workflow_name,
                output_json_enabled,
                event_callback,
                events_filter,
            )

        return result, execution_time

    async def perform_inference_v2(
        self,
        workflow_data: dict,
        variables: Dict[str, Any],
        inputs: List[BaseMessage] | str,
        output_json_enabled: bool = True,
        event_callback: Optional[Callable[[AriumEvent], None]] = None,
        events_filter: Optional[List[AriumEventType]] = None,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
    ) -> tuple[str, float, List[Dict[str, Any]]]:
        """
        Complete inference workflow (v2): use pre-fetched workflow data, run inference

        Args:
            workflow_data: Workflow data dict, typically from workflow_crud_service.get_workflow().
                If it already contains 'yaml_content' (i.e. the caller resolved a
                specific version up front - e.g. a pipeline's pinned
                workflow_version), that content is used directly rather than
                re-fetched, so inference runs exactly the version workflow_data
                was resolved to. Otherwise YAML is fetched by name+namespace,
                honoring workflow_data['version'] if present or falling back to
                current_version.
            variables: Variables to pass to the workflow
            inputs: Inputs to use for inference
            output_json_enabled: Whether to extract JSON from the response
            event_callback: Optional callback function for workflow events
            events_filter: Optional list of event types to filter

        Returns:
            tuple: (result, execution_time, trace) — trace is the full
                per-node memory (every node's output plus the initial
                inputs), serialized for history.json.
        """
        # Extract details from pre-fetched workflow data
        namespace = workflow_data['namespace_id']
        workflow_name = workflow_data['name']
        workflow_id = workflow_data['id']
        version = workflow_data.get('version')

        logger.info(
            f'Starting v2 inference - namespace: {namespace}, name: {workflow_name}, workflow_id: {workflow_id}, version: {version}'
        )

        if 'yaml_content' in workflow_data:
            yaml_content = workflow_data['yaml_content']
        else:
            yaml_content = await self.fetch_workflow_yaml(
                workflow_name, namespace, version
            )

        with run_scope(namespace):
            # Create workflow from YAML
            workflow = await self.create_workflow_from_yaml(
                yaml_content, workflow_name, access_token, app_key, namespace=namespace
            )

            # Run inference with optional event streaming
            result, execution_time, trace = await self.run_workflow_inference(
                workflow,
                inputs,
                variables,
                workflow_name,
                output_json_enabled,
                event_callback,
                events_filter,
            )

        return result, execution_time, trace
