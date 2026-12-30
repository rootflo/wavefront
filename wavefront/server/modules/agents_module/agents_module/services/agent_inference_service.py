import asyncio
import copy
import time
from typing import Any, AsyncIterator, Dict, List, Optional
from uuid import UUID

from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.utils.tool_authorization import authorize_tools
from authz_module import AccessDenied, ResourceRef
from authz_module.scope import (
    run_scope,
    seen_from,
    without_namespace_header,
    working_namespace,
)
from agents_module.services.agent_stream_events import (
    AgentEventType,
    StreamingTapLLM,
    can_stream,
    instrument_tools,
    make_event,
)
from agents_module.utils.agent_guardrails import (
    guardrail_llm_provider,
    declare_retract_support,
    guardrails,
)
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_ai import AgentBuilder, Agent, BaseMessage, FloUtils
from flo_ai.helpers.generation_params import normalize_generation_params
from flo_ai.llm import OpenAI, Anthropic, Gemini, OllamaLLM, OpenAIVLLM, AzureOpenAI
from flo_ai.llm.rate_limits import RATE_LIMIT_OPTIONS, apply_rate_limit_options
from flo_ai.models.agent import LLMConfigModel
from flo_ai.tool.base_tool import Tool

try:
    from flo_ai.llm.guarded_llm import GuardrailBlocked
except ImportError:
    # Guardrails is an optional extra (see apply_guardrails). Defining a
    # stand-in keeps the except arm below valid without making every entry
    # point that never asked for enforcement depend on the extra; nothing
    # raises it, so the arm is simply never taken.
    class GuardrailBlocked(Exception):
        retract = False


from flo_cloud.cloud_storage import CloudStorageManager
from common_module.blocking_io import BlockingPoolBusyError, Pool, run_in_pool
from common_module.errors import ResourceNotFound
from common_module.log.logger import logger
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)
from tools_module.registry.tool_loader import ToolLoader
from tools_module.utils.api_service_tool_loader import load_api_service_tool
from api_services_module.core.manager import ApiServicesManager
import yaml


def _seen_from(tool: Tool, namespace_id: str) -> Tool:
    """A copy of ``tool`` that follows links from its agent's namespace, also next
    to the tools of agents from other namespaces."""
    function = tool.function

    async def call(**kwargs):
        with seen_from(namespace_id):
            return await function(**kwargs)

    followed = copy.copy(tool)
    followed.function = call
    return followed


class AgentInferenceService:
    """Service for handling agent inference operations"""

    # Passed explicitly below; a config carrying one would be a duplicate kwarg.
    RESERVED_PARAMETERS = frozenset({'model', 'api_key', 'base_url', 'azure_endpoint'})

    # Groq speaks the OpenAI protocol, so the OpenAI client covers it; it just
    # needs pointing at Groq unless the config names its own endpoint.
    GROQ_BASE_URL = 'https://api.groq.com/openai/v1'

    def __init__(
        self,
        cache_manager: CacheManager,
        tool_loader: ToolLoader,
        agent_crud_service: AgentCrudService,
        message_processor_repository: SQLAlchemyRepository[MessageProcessors],
        cloud_storage_manager: CloudStorageManager,
        message_processor_bucket_name: str,
        api_services_manager: Optional[ApiServicesManager] = None,
        llm_inference_config_service: Optional[LlmInferenceConfigService] = None,
        guardrails_engine: Optional[Any] = None,
        azure_openai_api_version: Optional[str] = None,
    ):
        """
        Initialize the agent inference service

        Args:
            cache_manager: Cache manager instance
            tool_loader: Tool loader instance
            agent_crud_service: Agent CRUD service for fetching agent YAML
            message_processor_repository: Repository for message processors
            cloud_storage_manager: Cloud storage manager instance
            message_processor_bucket_name: Name of the bucket containing message processor YAML files
            api_services_manager: API services manager instance (optional)
            llm_inference_config_service: LLM inference config service for resolving
                rootflo model_id references in agent YAMLs (required for v2 inference)
        """
        self.cache_manager = cache_manager
        self.tool_loader = tool_loader
        self.api_services_manager = api_services_manager
        self.agent_crud_service = agent_crud_service
        self.message_processor_repository = message_processor_repository
        self.cloud_storage_manager = cloud_storage_manager
        self.message_processor_bucket_name = message_processor_bucket_name
        self.llm_inference_config_service = llm_inference_config_service
        self.guardrails_engine = guardrails_engine
        self.azure_openai_api_version = azure_openai_api_version or None

    def _guardrail_provider(self, namespace: Optional[str], principal_agent_id: str):
        """Build the decorator AgentBuilder applies at construction.

        The builder passes its own node name; it is ignored and the caller's
        principal bound instead, because each entry point identifies an agent
        differently -- v1 by id, v2 by name, workflow refs by bare name -- and the
        YAML `name:` is none of them.
        """
        base = guardrail_llm_provider(self.guardrails_engine, namespace)
        if base is None:
            return None
        return lambda llm, _node_name: base(llm, principal_agent_id)

    async def create_agent_from_yaml(
        self,
        yaml_content: str,
        agent_name: str,
        llm_config: Optional[LlmInferenceConfig] = None,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        namespace: Optional[str] = None,
        principal_agent_id: Optional[str] = None,
    ):
        """
        Create agent instance from YAML configuration

        Args:
            yaml_content: YAML configuration content
            agent_name: The name of the agent for logging purposes
            llm_config: Optional LLM configuration to override agent's default LLM.
                When omitted, it is resolved from the YAML's `agent.model` block
                (see _resolve_rootflo_llm_config), so every caller gets the same
                treatment of `provider: rootflo` references.
            access_token: Optional access token
            app_key: Optional app key
            namespace: Optional namespace for the guardrails engine. If omitted, the agent will be unguarded.
            principal_agent_id: Optional principal agent id. Defaults to agent_name if omitted.

        Returns:
            Agent instance created from YAML
        """
        logger.info(f'Creating agent from YAML for agent: {agent_name}')

        # A caller-supplied config always wins; otherwise fall back to the YAML
        if llm_config is None:
            llm_config = await self._resolve_rootflo_llm_config(yaml_content)

        # Add tools if provided in the yaml file
        yaml_data = yaml.safe_load(yaml_content)
        tool_names = yaml_data.get('agent', {}).get('tools', [])
        tool_register = {}
        # What each tool is (datasource, email, message_processor, ...), for
        # the authorization hooks.
        tool_kinds: Dict[str, str] = {}
        if tool_names:
            logger.info(f'Loading tools for agent {agent_name}: {tool_names}')
            for tool in tool_names:
                tool_name = tool.get('name')
                # First try to load from static registry
                tools = self.tool_loader.load_tool_with_name(tool_name)
                if tools is not None:
                    metadata = self.tool_loader.get_tool_metadata(tool_name)
                    category = (
                        metadata.get('category') if isinstance(metadata, dict) else None
                    )
                    tool_kinds[tool_name] = category or 'tool'

                # If not found, try loading as message processor
                if tools is None:
                    tools = await self._try_load_message_processor_tool(tool_name)
                    tool_kinds[tool_name] = 'message_processor'

                # If still not found, try loading as API service
                if tools is None:
                    tools = await self._try_load_api_service_tool(tool_name)
                    tool_kinds[tool_name] = 'api_service'

                if tools:
                    tool_register[tool_name] = tools
                else:
                    logger.warning(
                        f'Tool {tool_name} not found in registry or message processors'
                    )
        else:
            logger.warning(f'No tools were loaded for agent {agent_name}')

        if tool_register:
            tool_register = await authorize_tools(
                ResourceRef('agent', principal_agent_id or agent_name),
                tool_register,
                tool_kinds,
            )

        # Whose links the caller said these are. A tool runs later.
        followed = working_namespace()
        if followed:
            tool_register = {
                name: _seen_from(tool, followed) for name, tool in tool_register.items()
            }

        agent_builder = AgentBuilder.from_yaml(
            yaml_str=yaml_content,
            tool_registry=tool_register,
            access_token=access_token,
            app_key=app_key,
            guardrail_provider=self._guardrail_provider(
                namespace, principal_agent_id or agent_name
            ),
        )

        # Override LLM if config is provided
        if llm_config:
            logger.info(
                f'Overriding LLM with config: {llm_config.display_name} (type: {llm_config.type})'
            )
            # Built here for this agent alone, so the builder can apply its
            # settings in place instead of working on a copy.
            llm_instance = self._create_llm_instance(llm_config)
            agent_builder = agent_builder.with_llm(llm_instance, owned=True)

        agent = agent_builder.build()
        logger.info(f'Successfully created agent for agent: {agent_name}')
        return agent

    async def _try_load_message_processor_tool(self, tool_name: str) -> Optional[Tool]:
        """
        Attempt to load a message processor as a Tool object.

        Args:
            tool_name: Name of the tool (should match message processor name)

        Returns:
            Tool object if message processor found, None otherwise
        """

        try:
            # Query message processor by name
            processor = await self.message_processor_repository.find_one(name=tool_name)

            if not processor:
                return None

            # Load YAML to get input_schema
            yaml_key = f'message_processors/v1/{processor.source}'
            try:
                yaml_bytes = await run_in_pool(
                    Pool.STORAGE,
                    self.cloud_storage_manager.read_file,
                    self.message_processor_bucket_name,
                    yaml_key,
                )
                yaml_content = yaml_bytes.decode('utf-8')
                yaml_dict = yaml.safe_load(yaml_content)

                # Extract parameters from input_schema
                input_schema = yaml_dict.get('input_schema', {})
                properties = input_schema.get('properties', {})

                # Build parameters dict for Tool
                parameters = {
                    'message_processor_id': {
                        'type': 'string',
                        'description': 'UUID of the message processor',
                    }
                }

                for param_name, param_spec in properties.items():
                    parameters[param_name] = {
                        'type': param_spec.get('type', 'string'),
                        'description': param_spec.get('description', ''),
                    }

                # Create Tool object
                description = yaml_dict.get(
                    'description',
                    processor.description or 'Message processor function',
                )

                tool = Tool(
                    name=tool_name,
                    description=description,
                    # The registry's copy has the floware client bound to its
                    # `api` argument; the bare function would be missing it.
                    function=self.tool_loader.function_registry[
                        'trigger_message_processor'
                    ],
                    parameters=parameters,
                )

                logger.info(f'Dynamically loaded message processor tool: {tool_name}')
                return tool

            except (AccessDenied, BlockingPoolBusyError):
                raise  # overload: a 503, not a silently missing tool
            except Exception as e:
                logger.warning(
                    f'Failed to load YAML for message processor {tool_name}: {str(e)}'
                )
                return None

        except (AccessDenied, BlockingPoolBusyError):
            raise
        except Exception as e:
            logger.debug(f'Message processor {tool_name} not found: {str(e)}')
            return None

    async def _try_load_api_service_tool(self, tool_name: str) -> Optional[Tool]:
        """
        Attempt to load an API service as a Tool object.

        Args:
            tool_name: Name of the tool in format "service_id_api_id"

        Returns:
            Tool object if API service found, None otherwise
        """
        # The registry's copy has the floware client bound to its `api`
        # argument; the bare function would be missing it.
        return await load_api_service_tool(
            tool_name,
            self.api_services_manager,
            self.tool_loader.function_registry['trigger_api_service'],
        )

    def _create_llm_instance(self, config: LlmInferenceConfig):
        """
        Create LLM instance based on configuration

        Args:
            config: LLM inference configuration

        Returns:
            LLM instance
        """
        # Declared names (temperature, api_version) bind to the constructor
        # arguments; the rest ride through as **kwargs into the request body.
        # Nulls are dropped so the provider's own defaults still apply, and the
        # token limit is renamed to whatever this provider calls it - a config
        # that was created for one provider and later pointed at another keeps
        # the first one's key, and OpenAI rejects a request carrying both
        # `max_tokens` and `max_completion_tokens`.
        llm_kwargs: Dict[str, Any] = normalize_generation_params(
            {
                key: value
                for key, value in without_namespace_header(
                    config.parameters or {}
                ).items()
                if key not in self.RESERVED_PARAMETERS
            },
            config.type,
        )

        # Empty rather than '' so the SDK falls back to its own default. Passed
        # to every provider that accepts one: a config pointing at LiteLLM, a
        # gateway or a self-hosted OpenAI-compatible endpoint would otherwise
        # reach the vendor's public API instead, with no error to show it.
        base_url = config.base_url or None

        if config.type == 'openai':
            return OpenAI(
                model=config.llm_model,
                api_key=config.api_key,
                base_url=base_url,
                **llm_kwargs,
            )
        elif config.type == 'groq':
            return OpenAI(
                model=config.llm_model,
                api_key=config.api_key,
                base_url=base_url or self.GROQ_BASE_URL,
                **llm_kwargs,
            )
        elif config.type == 'azure_openai':
            # The client will not build without one. A per-config api_version
            # wins; otherwise use the version from config.ini.
            api_version = llm_kwargs.get('api_version') or self.azure_openai_api_version
            if api_version:
                llm_kwargs['api_version'] = api_version

            return AzureOpenAI(
                model=config.llm_model,
                api_key=config.api_key,
                azure_endpoint=config.base_url,
                **llm_kwargs,
            )
        elif config.type == 'anthropic':
            return Anthropic(
                model=config.llm_model,
                api_key=config.api_key,
                base_url=base_url,
                **llm_kwargs,
            )
        elif config.type == 'gemini':
            # The config UI stores Gemini's thinking setting flat; the SDK takes it
            # nested (and drops a flat one with a warning).
            thinking = {
                key: llm_kwargs.pop(key)
                for key in ('thinking_level', 'thinking_budget')
                if key in llm_kwargs
            }
            if thinking:
                llm_kwargs['thinking_config'] = thinking
            return Gemini(
                model=config.llm_model,
                api_key=config.api_key,
                base_url=base_url,
                **llm_kwargs,
            )
        elif config.type == 'ollama':
            # Only when set: OllamaLLM defaults it to localhost and calls
            # .rstrip() on it, so an explicit None is an AttributeError.
            ollama_kwargs = dict(llm_kwargs)
            if base_url:
                ollama_kwargs['base_url'] = base_url
            return OllamaLLM(model=config.llm_model, **ollama_kwargs)
        elif config.type == 'vllm':
            return OpenAIVLLM(
                model=config.llm_model,
                api_key=config.api_key,
                base_url=config.base_url,
                **llm_kwargs,
            )
        else:
            raise ValueError(f'Unsupported LLM type: {config.type}')

    def create_router_llm(self, config: LlmInferenceConfig, model: LLMConfigModel):
        """
        Create the LLM of a workflow router whose model is a stored config

        Args:
            config: The stored config that `model.model_id` names
            model: The router's `model` block. What it sets wins over the config

        Returns:
            LLM instance
        """
        llm = self._create_llm_instance(config)
        # flo_ai's own options, which providers reject
        for option in RATE_LIMIT_OPTIONS:
            llm.kwargs.pop(option, None)
        apply_rate_limit_options(llm, config.parameters)
        if model.temperature is not None:
            llm.temperature = model.temperature
        llm.apply_generation_params({'max_tokens': model.max_tokens})
        return llm

    async def run_agent_inference(
        self,
        agent: Agent,
        inputs: List[BaseMessage] | str,
        variables: Dict[str, Any],
        agent_name: str,
        output_json_enabled: bool = True,
    ) -> tuple[List[BaseMessage], float]:
        """
        Run agent inference with provided variables

        Args:
            agent: Agent instance
            inputs: Inputs to use for inference
            variables: Variables to pass to the agent
            agent_name: The name of the agent for logging purposes
            output_json_enabled: Whether to extract JSON from the response

        Returns:
            tuple: (result, execution_time)
        """
        logger.info(
            f'Running inference for agent {agent_name} with variables: {list(variables.keys())}'
        )
        start_time = time.time()

        # Use a generic prompt that allows the agent to use the variables
        with guardrails():
            result: List[BaseMessage] = await agent.run(inputs, variables=variables)

        execution_time = time.time() - start_time
        logger.info(
            f'Successfully completed inference for agent {agent_name} in {execution_time:.2f} seconds'
        )

        return result, execution_time

    async def perform_inference(
        self,
        agent_id: str,
        namespace: str,
        namespace_id: str,
        variables: Dict[str, Any],
        inputs: List[BaseMessage] | str,
        llm_config: Optional[LlmInferenceConfig] = None,
        output_json_enabled: bool = True,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        version: Optional[int] = None,
    ) -> tuple[str, float]:
        """
        Complete inference workflow: fetch YAML, create agent, run inference

        Args:
            agent_id: The ID of the agent
            namespace: What the caller calls the agent's namespace
            namespace_id: Its id
            variables: Variables to pass to the agent
            inputs: Inputs to use for inference
            llm_config: Optional LLM configuration to override agent's default LLM
            output_json_enabled: Whether to extract JSON from the response
            version: Specific version to run; defaults to the agent's current_version

        Returns:
            tuple: (result, execution_time)
        """

        # Fetch agent YAML using CRUD service
        yaml_content = await self.agent_crud_service.get_agent_yaml_from_bucket(
            agent_id, namespace, version=version
        )

        with run_scope(namespace_id):
            # Create agent from YAML with optional LLM override and tools
            agent = await self.create_agent_from_yaml(
                yaml_content,
                agent_id,
                llm_config,
                access_token,
                app_key,
                namespace=namespace_id,
            )

            # Run inference
            result, execution_time = await self.run_agent_inference(
                agent, inputs, variables, agent_id, output_json_enabled
            )

        return result, execution_time

    async def _resolve_rootflo_llm_config(
        self, yaml_content: str
    ) -> Optional[LlmInferenceConfig]:
        """
        Resolve an LlmInferenceConfig from a YAML's `agent.model` block when the
        provider is `rootflo` and the `model_id` is a UUID pointing to a
        LlmInferenceConfig row.

        Returns None for any other case (no model block, or provider != rootflo)
        so that the caller can fall through to AgentBuilder.from_yaml's default
        behavior (which builds the LLM directly from the YAML model block).

        Raises:
            ValueError: when provider is rootflo but model_id is missing,
                not a valid UUID, or does not resolve to a LlmInferenceConfig row.
        """
        yaml_data = yaml.safe_load(yaml_content)
        model_config = yaml_data.get('agent', {}).get('model')
        if not model_config:
            return None

        if model_config.get('provider') != 'rootflo':
            return None

        return await self.get_rootflo_llm_config(model_config)

    async def get_rootflo_llm_config(
        self, model_config: Dict[str, Any]
    ) -> LlmInferenceConfig:
        """
        The LlmInferenceConfig a `provider: rootflo` model block points at.

        Raises:
            ValueError: when model_id is missing or not a valid UUID.
            ResourceNotFound: when there is no such config.
        """
        model_id = model_config.get('model_id')
        if not model_id:
            raise ValueError('rootflo provider requires "model_id" in the model block')

        try:
            config_uuid = UUID(str(model_id))
        except (ValueError, TypeError):
            raise ValueError(f'rootflo model_id must be a valid UUID, got: {model_id}')

        if not self.llm_inference_config_service:
            raise ValueError(
                'llm_inference_config_service not initialized. '
                'Required to resolve rootflo model_id references.'
            )

        llm_config_dict = await self.llm_inference_config_service.get_runtime_config(
            config_uuid
        )
        if not llm_config_dict:
            raise ResourceNotFound(
                f'LLM inference configuration not found: {config_uuid}'
            )

        return LlmInferenceConfig(**llm_config_dict)

    async def prepare_agent_v2(
        self,
        agent_id: UUID,
        llm_config: Optional[LlmInferenceConfig] = None,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        version: Optional[int] = None,
    ) -> tuple[Agent, str, str]:
        """
        Fetch an agent (v2) from DB + cloud storage and build it, without running it.

        Split out of perform_inference_v2 so the streaming endpoint can build
        the agent while it is still able to choose a status code: everything
        that can fail deterministically - agent missing, rootflo model_id
        unresolvable - fails here, before a StreamingResponse has sent its
        headers.

        Returns:
            tuple: (agent, the namespace's id, name)

        Raises:
            ValueError: If agent_crud_service is not initialized, agent not found,
                or the YAML's rootflo model_id cannot be resolved.
        """
        if not self.agent_crud_service:
            raise ValueError(
                'agent_crud_service not initialized. Required for v2 inference.'
            )

        # Fetch agent from DB + cloud storage (includes YAML content)
        agent_data = await self.agent_crud_service.get_agent(agent_id, version=version)

        # Extract details
        namespace = agent_data['namespace_id']
        name = agent_data['name']
        yaml_content = agent_data['yaml_content']

        logger.info(
            f'Retrieved agent - namespace: {namespace}, name: {name}, agent_id: {agent_id}'
        )

        # Create agent from YAML with optional LLM override and tools.
        # A None llm_config is resolved from the YAML by create_agent_from_yaml.
        with run_scope(namespace):
            agent = await self.create_agent_from_yaml(
                yaml_content,
                name,
                llm_config,
                access_token,
                app_key,
                namespace=namespace,
            )

        return agent, namespace, name

    async def perform_inference_v2(
        self,
        agent_id: UUID,
        variables: Dict[str, Any],
        inputs: List[BaseMessage] | str,
        output_json_enabled: bool = True,
        access_token: Optional[str] = None,
        app_key: Optional[str] = None,
        llm_config: Optional[LlmInferenceConfig] = None,
        version: Optional[int] = None,
    ) -> tuple[List[BaseMessage], float, str]:
        """
        Complete inference workflow (v2): fetch agent from DB + cloud storage, run inference

        The LLM is resolved from the agent YAML itself: when the YAML's
        `agent.model.provider` is `rootflo`, the `model_id` is treated as a
        LlmInferenceConfig UUID and the corresponding LLM is built and applied
        via with_llm(). For any other provider, AgentBuilder.from_yaml builds
        the LLM directly from the YAML.

        Args:
            agent_id: The UUID of the agent
            variables: Variables to pass to the agent
            inputs: Inputs to use for inference
            output_json_enabled: Whether to extract JSON from the response
            version: Specific version to run; defaults to the agent's current_version

        Returns:
            tuple: (result, execution_time, the namespace's id)

        Raises:
            ValueError: If agent_crud_service is not initialized, agent not found,
                or the YAML's rootflo model_id cannot be resolved.
        """
        logger.info(
            f'Starting v2 inference for agent_id: {agent_id}, version: {version}'
        )

        agent, namespace, name = await self.prepare_agent_v2(
            agent_id,
            llm_config=llm_config,
            access_token=access_token,
            app_key=app_key,
            version=version,
        )

        # Run inference
        with run_scope(namespace):
            result, execution_time = await self.run_agent_inference(
                agent, inputs, variables, name, output_json_enabled
            )

        return result, execution_time, namespace

    async def stream_agent_inference(
        self,
        agent: Agent,
        inputs: List[BaseMessage] | str,
        variables: Dict[str, Any],
        agent_name: str,
        namespace: str,
        namespace_id: str,
        agent_id: str,
        output_json_enabled: bool = True,
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Run an already-built agent, yielding event dicts as the run progresses.

        Frames are dicts, not SSE text: framing belongs to the controller, the
        same split the chat endpoint uses, so this stays callable from anything
        that is not an HTTP response.

        What arrives depends on the agent (see `can_stream`):

        - No tools and no output schema: `content_delta` frames carrying the
          reply as the provider produces it, then `output`.
        - Tools or an output schema: no deltas, but a `tool_called`/
          `tool_result` pair per tool call, then the whole reply in `output`.

        A namespace with AFTER_MODEL guardrail checks changes what the deltas
        look like, and how much depends on the policy:

        - Buffered (the default, and forced whenever any configured check
          cannot rule on a prefix): nothing is released until the whole
          response has been vetted, so the reply arrives as one delta at the
          end and looks like non-streaming from the console.
        - Incremental: text is released behind a margin wide enough that a
          finding cannot straddle the boundary. In flo_ai's sizing that is 384
          characters held back and a scan only from 640 characters on, so a
          short reply still arrives in one piece and a long one arrives in
          sentence-sized batches rather than token by token.

        Either way a `retract` can follow, withdrawing text already sent - see
        `AgentEventType.RETRACT`. A consumer that ignores it would leave
        withheld text on screen, which is why `declare_retract_support` is
        called only where the tap is attached.

        The run itself is a task rather than an inline await, because a
        generator cannot yield while it is awaiting: the events have to reach
        the queue from somewhere other than this coroutine.
        """
        queue: asyncio.Queue = asyncio.Queue(maxsize=32)

        # The tap is only attached to an agent whose reply can actually be
        # streamed; on the others it would emit flo_ai's internal
        # classification calls as reply text. Tool events are emitted either
        # way - they are how a tool-using run stays legible without deltas.
        streams_deltas = can_stream(agent)
        if streams_deltas:
            # These two lines are one statement: the tap handles a retract
            # control chunk, which is exactly what lets the guard underneath
            # it release before the response is complete. Neither belongs
            # without the other.
            declare_retract_support(agent.llm)
            agent.llm = StreamingTapLLM(agent.llm, queue.put)
        instrument_tools(agent, queue.put)

        logger.info(
            f'Streaming inference for agent {agent_name} '
            f'[ns={namespace}, tools={len(getattr(agent, "tools", None) or [])}, '
            f'deltas={streams_deltas}]'
        )

        start_time = time.time()

        async def run() -> List[BaseMessage]:
            # Here and not around the loop below: this is a task of its own,
            # and a scope must not be set in a generator.
            with run_scope(namespace_id), guardrails():
                return await agent.run(inputs, variables=variables)

        task = asyncio.create_task(run())

        try:
            # Inside the try, so that a client who hangs up on this first frame
            # still reaches the cancellation branch below and takes the run
            # down with it.
            yield make_event(
                AgentEventType.AGENT_STARTED,
                agent_id=agent_id,
                namespace=namespace,
                agent_name=agent_name,
            )

            get_task = asyncio.create_task(queue.get())
            try:
                while True:
                    done_set, pending = await asyncio.wait(
                        [get_task, task], return_when=asyncio.FIRST_COMPLETED
                    )
                    if get_task in done_set:
                        yield get_task.result()
                        get_task = asyncio.create_task(queue.get())
                    else:
                        while not queue.empty():
                            yield queue.get_nowait()
                        break
            finally:
                if not get_task.done():
                    get_task.cancel()

            result = await task

            execution_time = time.time() - start_time
            # Coerced because the frame is about to be json.dumps'd: an
            # assistant turn's content is a str, but a run that ends on some
            # other message type would otherwise break the stream after the
            # caller has already received a 200 and most of the reply.
            content = result[-1].content if result else ''
            if not isinstance(content, str):
                content = str(content)
            yield make_event(
                AgentEventType.OUTPUT,
                result=FloUtils.extract_jsons_from_string(content)
                if output_json_enabled
                else content,
                agent_id=agent_id,
                namespace=namespace,
                execution_time=execution_time,
                variables=variables,
            )
            logger.info(
                f'Streaming inference completed for agent {agent_name} '
                f'in {execution_time:.2f} seconds'
            )

        except (GeneratorExit, asyncio.CancelledError):
            # The client hung up. Cancel the run rather than leaving it to
            # finish into a queue nobody is draining - it is still calling a
            # provider and, for a tool-using agent, still executing tools.
            #
            # Nothing is yielded here: cleanup runs with GeneratorExit or
            # CancelledError in flight, and yielding under either raises
            # "async generator ignored GeneratorExit".
            task.cancel()
            logger.info(f'Streaming inference cancelled for agent {agent_name}')
            raise

        except GuardrailBlocked as exc:
            # Split from the generic arm below because a block is the one
            # failure that can arrive *after* part of the reply is already on
            # screen. An error frame alone does not take that text back - the
            # console renders the error beside it - so the refused text would
            # sit there permanently. The retract goes first, and empty,
            # because nothing of a blocked response may be shown.
            #
            # Not logged with exception(): the decision was already logged
            # with its operator detail by GuardedLLM, and a policy refusal is
            # not a crash worth a stack trace.
            if getattr(exc, 'retract', False):
                yield make_event(AgentEventType.RETRACT, content='', reason=str(exc))
            logger.warning(
                f'Streaming inference blocked by policy for agent {agent_name} '
                f'(retract={getattr(exc, "retract", False)})'
            )
            yield make_event(AgentEventType.ERROR, error=str(exc))

        except Exception as exc:
            # There is no status code left to set - the 200 went out with the
            # headers - so the failure travels in-band.
            logger.exception(f'Streaming inference failed for agent {agent_name}')
            yield make_event(AgentEventType.ERROR, error=str(exc))
