from authz_module import Legacy, from_path, requires
from authz_module.scope import run_scope
from typing import Optional
from uuid import UUID
from fastapi import APIRouter, Depends, status, Path, Request, Query
from fastapi.responses import JSONResponse, StreamingResponse
from dependency_injector.wiring import inject, Provide

from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from common_module.common_container import CommonContainer
from agents_module.agents_container import AgentsContainer
from agents_module.services.agent_inference_service import AgentInferenceService
from agents_module.services.agent_crud_service import AgentCrudService
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from llm_inference_config_module.container import LlmInferenceConfigContainer
from agents_module.models.agent_schemas import (
    AgentInferenceRequest,
    AgentInferenceResponse,
)
from agents_module.models.yaml_validation_schemas import YamlValidationResult
from agents_module.utils.input_processing_utils import process_inference_inputs
from agents_module.utils.auth_utils import extract_auth_credentials
from agents_module.utils.sse_utils import SSE_HEADERS, format_sse
from agents_module.utils.validation_utils import InvalidDefinitionError
from agents_module.utils.yaml_validation import decode_yaml_body
from db_repo_module.namespace_names import (
    namespace_id_of,
    namespace_name_of,
    with_namespace_name,
    with_namespace_names,
)
from namespaces_module.names import namespace_for_new
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)
from tools_module.registry.tool_loader import ToolLoader
from flo_ai import FloUtils

agents_router = APIRouter()


@agents_router.post(
    '/v1/agents/{namespace}/{agent_id}/inference',
    response_model=AgentInferenceResponse,
    dependencies=[
        Depends(
            requires(
                'agents:InvokeAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def agent_inference(
    request: Request,
    namespace: str = Path(..., description='The namespace of the agent'),
    agent_id: str = Path(..., description='The ID of the agent to run inference with'),
    agent_inference_payload: AgentInferenceRequest = ...,
    version: Optional[int] = Query(
        None, description='Specific agent version to run; defaults to current_version'
    ),
    agent_inference_service: AgentInferenceService = Depends(
        Provide[AgentsContainer.agent_inference_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    """
    Run inference using a flo_ai agent

    This endpoint:
    1. Fetches the agent YAML configuration from cloud storage using namespace and agent_id as key (agents/{namespace}/{agent_id}.yaml)
    2. Creates an agent instance from the YAML using flo_ai.AgentBuilder
    3. Runs inference with the provided variables
    4. Returns the result along with execution metadata

    Args:
        namespace: The namespace of the agent
        agent_id: The unique identifier for the agent
        agent_inference_payload: AgentInferenceRequest containing variables for the agent

    Returns:
        AgentInferenceResponse: Contains the inference result and metadata

    """
    logger.info(f'Starting inference for namespace: {namespace}, agent_id: {agent_id}')

    # Extract authentication credentials
    access_token, app_key = extract_auth_credentials(request)
    namespace_id = await namespace_id_of(namespace)

    # Fetch LLM config if provided
    llm_config = None
    if agent_inference_payload.llm_inference_config_id:
        # Chosen by the caller, but it must be one the agent's namespace can use.
        with run_scope(namespace_id):
            llm_config_dict = await llm_inference_config_service.get_runtime_config(
                agent_inference_payload.llm_inference_config_id
            )
        if not llm_config_dict:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {agent_inference_payload.llm_inference_config_id}'
                ),
            )
        else:
            llm_config = LlmInferenceConfig(**llm_config_dict)

    # Process inputs using common utility function
    resolved_inputs = process_inference_inputs(agent_inference_payload.inputs)

    # Perform the complete inference workflow
    result, execution_time = await agent_inference_service.perform_inference(
        agent_id=agent_id,
        namespace=namespace,
        namespace_id=namespace_id,
        variables=agent_inference_payload.variables or {},
        inputs=resolved_inputs,
        llm_config=llm_config,
        output_json_enabled=agent_inference_payload.output_json_enabled,
        access_token=access_token,
        app_key=app_key,
        version=version,
    )

    response_data = AgentInferenceResponse(
        result=result[-1].content,
        agent_id=agent_id,
        namespace=namespace,
        execution_time=execution_time,
        variables=agent_inference_payload.variables,
    )

    logger.info(
        f'Successfully completed inference for namespace: {namespace}, agent_id: {agent_id}'
    )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent inference completed successfully',
                'data': response_data.model_dump(),
            }
        ),
    )


@agents_router.post(
    '/v2/agents/{agent_id}/inference',
    response_model=AgentInferenceResponse,
    dependencies=[
        Depends(
            requires(
                'agents:InvokeAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def agent_inference_v2(
    request: Request,
    agent_inference_payload: AgentInferenceRequest,
    agent_id: UUID = Path(
        ..., description='The UUID of the agent to run inference with'
    ),
    version: Optional[int] = Query(
        None, description='Specific agent version to run; defaults to current_version'
    ),
    stream: bool = Query(
        False,
        description=(
            'Stream the run as server-sent events instead of returning one '
            'JSON response'
        ),
    ),
    agent_inference_service: AgentInferenceService = Depends(
        Provide[AgentsContainer.agent_inference_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Run inference using a flo_ai agent (v2 - UUID-based)

    This endpoint:
    1. Fetches the agent from DB by UUID
    2. Retrieves YAML configuration from cloud storage
    3. Creates an agent instance from the YAML using flo_ai.AgentBuilder
    4. Runs inference with the provided variables
    5. Returns the result along with execution metadata

    The LLM is resolved from the agent YAML. When `agent.model.provider` is
    `rootflo`, the `model_id` is treated as a LlmInferenceConfig UUID and the
    LLM is built from that config. Any `llm_inference_config_id` on the payload
    is ignored in v2.

    With `stream=true` the response is `text/event-stream` instead: one JSON
    object per `data:` frame, carrying `agent_started`, `content_delta`,
    `tool_called`/`tool_result` and finally `output` or `error`. See
    AgentInferenceService.stream_agent_inference for which agents produce
    deltas.

    Args:
        agent_id: The UUID of the agent
        request: Request containing variables for the agent
        stream: Whether to return the run as an SSE stream

    Returns:
        AgentInferenceResponse: Contains the inference result and metadata.
        When JSON output is requested but no valid JSON object is found,
        returns HTTP 502 with an error instead of a successful empty result.
    """
    logger.info(f'Starting v2 inference for agent_id: {agent_id}, stream: {stream}')

    # Extract authentication credentials
    access_token, app_key = extract_auth_credentials(request)

    # Process inputs using common utility function
    resolved_inputs = process_inference_inputs(agent_inference_payload.inputs)

    if stream:
        # Built before the response, not inside the generator: an async
        # generator does not run until Starlette iterates it, which is after
        # the 200 and the headers have gone out. A missing agent or an
        # unresolvable rootflo model_id would then be reported as a success
        # with the error hidden in the stream.
        try:
            agent, namespace_id, name = await agent_inference_service.prepare_agent_v2(
                agent_id,
                access_token=access_token,
                app_key=app_key,
                version=version,
            )
        except ValueError as e:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(str(e)),
            )

        namespace = await namespace_name_of(namespace_id)

        async def event_stream():
            events = agent_inference_service.stream_agent_inference(
                agent=agent,
                inputs=resolved_inputs
                if isinstance(resolved_inputs, list)
                else [resolved_inputs],
                variables=agent_inference_payload.variables or {},
                agent_name=name,
                namespace=namespace,
                namespace_id=namespace_id,
                agent_id=str(agent_id),
                output_json_enabled=agent_inference_payload.output_json_enabled,
            )
            async for event in events:
                yield format_sse(event)

        return StreamingResponse(
            event_stream(),
            media_type='text/event-stream',
            headers=SSE_HEADERS,
        )

    try:
        # Perform the complete inference workflow (v2)
        (
            result,
            execution_time,
            namespace_id,
        ) = await agent_inference_service.perform_inference_v2(
            agent_id=agent_id,
            variables=agent_inference_payload.variables or {},
            inputs=resolved_inputs
            if isinstance(resolved_inputs, list)
            else [resolved_inputs],
            output_json_enabled=agent_inference_payload.output_json_enabled,
            access_token=access_token,
            app_key=app_key,
            version=version,
        )
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    if agent_inference_payload.output_json_enabled:
        try:
            result = FloUtils.extract_jsons_from_string(result[-1].content, strict=True)
        except ValueError:
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content=response_formatter.buildErrorResponse(
                    'Agent response contains no valid JSON object. '
                    'Set output_json_enabled=false to receive plain-text output.'
                ),
            )
    else:
        result = result[-1].content

    response_data = AgentInferenceResponse(
        result=result,
        agent_id=str(agent_id),
        namespace=await namespace_name_of(namespace_id),
        execution_time=execution_time,
        variables=agent_inference_payload.variables,
    )

    logger.info(f'Successfully completed v2 inference for agent_id: {agent_id}')

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent inference completed successfully',
                'data': response_data.model_dump(),
            }
        ),
    )


@agents_router.post(
    '/v1/agent-management/agents/{name}',
    dependencies=[
        Depends(
            requires(
                'agents:CreateAgent',
                resource=from_path('agent'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def create_agent(
    request: Request,
    name: str = Path(..., description='The name of the agent to create'),
    namespace: Optional[str] = Query(None, description='The namespace for the agent'),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tool_loader: ToolLoader = Depends(Provide[AgentsContainer.tool_loader]),
):
    """
    Create a new agent

    Args:
        name: The agent name (unique globally)
        namespace: The namespace. Defaults to the one named in the header, else to
            'default', and is created if it doesn't exist
        request: Request containing raw YAML content as text/plain

    Returns:
        JSONResponse: Success or error response with agent details
    """
    namespace = namespace_for_new(namespace)
    logger.info(f'Creating agent - namespace: {namespace}, name: {name}')

    # Extract authentication credentials
    access_token, app_key = extract_auth_credentials(request)

    # Read raw YAML content from request body
    yaml_content = (await request.body()).decode('utf-8')

    try:
        agent = await agent_crud_service.create_agent(
            name=name,
            namespace=namespace,
            yaml_content=yaml_content,
            tool_available=tool_loader.load_all_tools(),
            access_token=access_token,
            app_key=app_key,
        )
    except InvalidDefinitionError as e:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    logger.info(f'Successfully created agent - namespace: {namespace}, name: {name}')
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent created successfully',
                'data': await with_namespace_name(agent),
            }
        ),
    )


# A ':validate' custom method rather than '/agents/validate', which the
# '/agents/{name}' create route above would shadow and which would reserve the
# agent name 'validate'
@agents_router.post(
    '/v1/agent-management/agents:validate',
    dependencies=[
        Depends(
            requires(
                'agents:ValidateAgent',
                resource=from_path('agent'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def validate_agent(
    request: Request,
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tool_loader: ToolLoader = Depends(Provide[AgentsContainer.tool_loader]),
):
    """
    Validate agent YAML without saving it

    Runs the same checks create and update run, except that no LLM client is
    constructed, so this makes no network calls. A document with problems is not
    an error: it answers 200 with valid=false and one entry per problem.

    Args:
        request: Request containing raw YAML content as text/plain

    Returns:
        JSONResponse: {valid, errors: [{path, message}]}
    """
    yaml_content, errors = decode_yaml_body(await request.body())
    if yaml_content is not None:
        errors = await agent_crud_service.validate_yaml(
            yaml_content, tool_available=tool_loader.load_all_tools()
        )

    result = YamlValidationResult(valid=not errors, errors=errors)
    logger.info(f'Validated agent YAML - valid: {result.valid}, errors: {len(errors)}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent YAML is valid'
                if result.valid
                else f'Agent YAML has {len(errors)} error(s)',
                'data': result.model_dump(),
            }
        ),
    )


@agents_router.get(
    '/v1/agent-management/agents/{agent_id}',
    dependencies=[
        Depends(
            requires(
                'agents:GetAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def get_agent(
    agent_id: UUID = Path(..., description='The UUID of the agent to retrieve'),
    version: Optional[int] = Query(
        None, description='Specific version to fetch; defaults to current_version'
    ),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Get agent by UUID with YAML configuration

    Args:
        agent_id: The agent UUID
        version: Specific version to fetch; defaults to current_version

    Returns:
        JSONResponse: Agent details including YAML content
    """
    logger.info(f'Getting agent by ID: {agent_id}, version: {version}')

    agent = await agent_crud_service.get_agent(agent_id, version=version)

    logger.info(f'Successfully retrieved agent - ID: {agent_id}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent retrieved successfully',
                'data': await with_namespace_name(agent),
            }
        ),
    )


@agents_router.get(
    '/v1/agent-management/agents/{agent_id}/versions',
    dependencies=[
        Depends(
            requires(
                'agents:ListAgentVersions',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def list_agent_versions(
    agent_id: UUID = Path(..., description='The UUID of the agent'),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    List every live version of an agent

    Args:
        agent_id: The agent UUID

    Returns:
        JSONResponse: List of versions, each annotated with is_current
    """
    logger.info(f'Listing versions for agent - ID: {agent_id}')

    versions = await agent_crud_service.list_agent_versions(agent_id)

    logger.info(
        f'Successfully retrieved {len(versions)} versions for agent - ID: {agent_id}'
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent versions retrieved successfully',
                'data': {'versions': versions, 'count': len(versions)},
            }
        ),
    )


@agents_router.patch(
    '/v1/agent-management/agents/{agent_id}/current-version',
    dependencies=[
        Depends(
            requires(
                'agents:UpdateAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def promote_agent_version(
    agent_id: UUID = Path(..., description='The UUID of the agent'),
    version: int = Query(..., description='The version to promote to current_version'),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Promote an existing version to be the agent's current_version

    Args:
        agent_id: The agent UUID
        version: The version to promote

    Returns:
        JSONResponse: Updated agent details
    """
    logger.info(f'Promoting agent {agent_id} to version {version}')

    agent = await agent_crud_service.promote_agent_version(agent_id, version)

    logger.info(f'Successfully promoted agent {agent_id} to version {version}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent version promoted successfully',
                'data': await with_namespace_name(agent),
            }
        ),
    )


@agents_router.delete(
    '/v1/agent-management/agents/{agent_id}/versions/{version}',
    dependencies=[
        Depends(
            requires(
                'agents:DeleteAgentVersion',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def delete_agent_version(
    agent_id: UUID = Path(..., description='The UUID of the agent'),
    version: int = Path(..., description='The version to delete'),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Delete a single version of an agent (soft delete; version numbers are never reused)

    Args:
        agent_id: The agent UUID
        version: The version to delete

    Returns:
        JSONResponse: Success response

    Raises:
        Rejected if `version` is the agent's current_version
    """
    logger.info(f'Deleting agent {agent_id} version {version}')

    await agent_crud_service.delete_agent_version(agent_id, version)

    logger.info(f'Successfully deleted agent {agent_id} version {version}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent version deleted successfully',
                'data': {'agent_id': str(agent_id), 'version': version},
            }
        ),
    )


@agents_router.put(
    '/v1/agent-management/agents/{agent_id}',
    dependencies=[
        Depends(
            requires(
                'agents:UpdateAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def update_agent(
    request: Request,
    agent_id: UUID = Path(..., description='The UUID of the agent to update'),
    version: Optional[int] = Query(
        None,
        description='Which existing version to edit/branch from; defaults to current_version',
    ),
    create_new_version: bool = Query(
        False, description='If true, create a new version instead of editing in place'
    ),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tool_loader: ToolLoader = Depends(Provide[AgentsContainer.tool_loader]),
):
    """
    Update existing agent YAML configuration - in place, or as a new version

    Args:
        agent_id: The agent UUID
        request: Request containing raw YAML content as text/plain
        version: Which existing version to edit/branch from; defaults to current_version
        create_new_version: If true, create a new version instead of editing in place

    Returns:
        JSONResponse: Success or error response with updated agent details
    """
    logger.info(
        f'Updating agent - ID: {agent_id}, version: {version}, create_new_version: {create_new_version}'
    )

    # Extract authentication credentials
    access_token, app_key = extract_auth_credentials(request)

    # Read raw YAML content from request body
    yaml_content = (await request.body()).decode('utf-8')

    try:
        agent = await agent_crud_service.update_agent(
            agent_id=agent_id,
            yaml_content=yaml_content,
            tool_available=tool_loader.load_all_tools(),
            access_token=access_token,
            app_key=app_key,
            version=version,
            create_new_version=create_new_version,
        )
    except InvalidDefinitionError as e:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    logger.info(f'Successfully updated agent - ID: {agent_id}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent updated successfully',
                'data': await with_namespace_name(agent),
            }
        ),
    )


@agents_router.get(
    '/v1/agent-management/agents',
    dependencies=[
        Depends(
            requires(
                'agents:ListAgents',
                resource=from_path('agent'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def list_agents(
    namespace: str | None = Query(
        None, description='Optional namespace to filter agents'
    ),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    List agents with optional namespace filtering

    Args:
        namespace: Optional namespace to filter agents (returns all if not provided)

    Returns:
        JSONResponse: List of agents (without YAML content)
    """
    logger.info(f'Listing agents - namespace filter: {namespace}')

    agents_list = await with_namespace_names(
        await agent_crud_service.list_agents(namespace=namespace)
    )

    logger.info(f'Successfully retrieved {len(agents_list)} agents')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agents retrieved successfully',
                'data': {'agents': agents_list, 'count': len(agents_list)},
            }
        ),
    )


@agents_router.delete(
    '/v1/agent-management/agents/{agent_id}',
    dependencies=[
        Depends(
            requires(
                'agents:DeleteAgent',
                resource=from_path('agent', 'agent_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def delete_agent(
    agent_id: UUID = Path(..., description='The UUID of the agent to delete'),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Delete an agent by UUID

    Args:
        agent_id: The agent UUID

    Returns:
        JSONResponse: Success or error response
    """
    logger.info(f'Deleting agent - ID: {agent_id}')

    await agent_crud_service.delete_agent(agent_id)

    logger.info(f'Successfully deleted agent - ID: {agent_id}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent deleted successfully',
                'data': {'agent_id': str(agent_id)},
            }
        ),
    )
