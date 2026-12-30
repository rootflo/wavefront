from authz_module import Legacy, define_action, from_path, is_allowed, requires
from authz_module.scope import narrowed_to, run_scope, seen_from, use_scope
from uuid import UUID
from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from dependency_injector.wiring import inject, Provide

from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from common_module.common_container import CommonContainer
from agents_module.agents_container import AgentsContainer
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
    CancellationIncomplete,
    ExecutionNotCancellable,
    ExecutionNotRetryable,
)
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.workflow_crud_service import WorkflowCrudService
from agents_module.models.agent_schemas import AgentInferenceRequest
from agents_module.models.workflow_schemas import WorkflowInferenceRequest
from agents_module.utils.auth_utils import extract_auth_credentials
from agents_module.utils.celery_backpressure import QueueBackpressure
from agents_module.utils.celery_broker import BrokerUnavailable
from agents_module.utils.input_processing_utils import validate_inference_inputs_media
from agents_module.utils.validation_utils import validate_variable_filters
from llm_inference_config_module.container import LlmInferenceConfigContainer
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)

async_router = APIRouter()

define_action(
    'agents:GetExecutionError',
    legacy=Legacy.ADMIN,
    resource_type='agent_execution',
    description="Read an execution's stored error text (show_error=true)",
)

_SHOW_ERROR_DESCRIPTION = (
    'Return the stored error text instead of a generic message. Honoured for '
    'admin callers only; everyone else gets the generic message regardless.'
)

# Params under this prefix filter the stored `variables`, not a column. The
# prefix is not decoration: variable names are the caller's own, so one may
# collide with a real filter and a bare `?status=` could mean either.
VARIABLE_FILTER_PREFIX = 'variable.'


def _extract_variable_filters(request: Request) -> Dict[str, str]:
    """Pull `variable.<key>=<value>` pairs out of the query string.

    Read off the raw query string because the names are the caller's data, not
    a fixed set FastAPI could declare as arguments. A repeated key collapses to
    its last value, which under AND semantics is the only reading that can
    match. A bare `?variable.=x` is kept as the empty key it strips to, so the
    validator 400s it rather than answering a filtered request unfiltered.
    """
    return {
        key[len(VARIABLE_FILTER_PREFIX) :]: value
        for key, value in request.query_params.items()
        if key.startswith(VARIABLE_FILTER_PREFIX)
    }


def _queue_saturated_json(
    response_formatter: ResponseFormatter,
    retry_after: int,
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content=response_formatter.buildErrorResponse(
            'Execution queue is saturated. Please retry shortly.'
        ),
        headers={'Retry-After': str(retry_after)},
    )


async def _queue_saturated_response(
    async_agentic_execution_service: AsyncAgenticExecutionService,
    response_formatter: ResponseFormatter,
) -> Optional[JSONResponse]:
    """A 429 when the broker queue is over its limit, otherwise None."""
    if not await async_agentic_execution_service.queue_is_saturated():
        return None

    return _queue_saturated_json(
        response_formatter,
        async_agentic_execution_service.backpressure_retry_after_seconds,
    )


async def _may_see_error(request: Request, show_error: bool) -> bool:
    """Both halves must hold: the caller asks, and the caller is an admin.

    Asking is a query param, so on its own it gates nothing — anyone can set
    it. The admin check is what actually restricts the disclosure; the param
    keeps the error text out of the default payload even for admins, so it
    can't reach a UI by accident.
    """
    if not show_error:
        return False

    return await is_allowed(request, 'agents:GetExecutionError')


@async_router.post(
    '/v3/agents/{agent_id}/inference',
    status_code=status.HTTP_202_ACCEPTED,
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
async def async_agent_inference(
    request: Request,
    agent_id: UUID,
    payload: AgentInferenceRequest,
    version: Optional[int] = Query(
        None, description='Specific agent version to run; defaults to current_version'
    ),
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    logger.info(
        f'Async agent inference requested for agent_id: {agent_id}, version: {version}'
    )

    access_token, app_key = extract_auth_credentials(request)

    # Before the version lookup and before pre_save_binary_inputs uploads
    # anything: an unsupported file should cost the caller a 400, not a 202
    # plus a stored blob and a failed execution.
    validate_inference_inputs_media(payload.inputs)

    # Before any I/O, so a refusal leaves no blob or row behind.
    queue_full = await _queue_saturated_response(
        async_agentic_execution_service, response_formatter
    )
    if queue_full is not None:
        return queue_full

    # Resolve the concrete version now (rejecting a missing/deleted explicit
    # version) so the enqueued job runs the version observed by this request,
    # not whatever is current when the worker later picks it up.
    try:
        agent_data = await agent_crud_service.get_agent(agent_id, version=version)
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    resolved_version = agent_data['version']

    # Only the id is enqueued; the worker fetches the config, key included,
    # from floware when it runs. Checked here so a bad id is a 404, not a
    # failed execution.
    if payload.llm_inference_config_id:
        with run_scope(agent_data['namespace_id']):
            llm_config = await llm_inference_config_service.get_public_config(
                payload.llm_inference_config_id
            )
        if not llm_config:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {payload.llm_inference_config_id}'
                ),
            )

    try:
        result = await async_agentic_execution_service.create_and_enqueue_agent(
            agent_id=agent_id,
            namespace=agent_data['namespace_id'],
            inputs=payload.inputs,
            variables=payload.variables,
            output_json_enabled=payload.output_json_enabled,
            access_token=access_token,
            app_key=app_key,
            llm_inference_config_id=payload.llm_inference_config_id,
            version=resolved_version,
        )
    except QueueBackpressure as e:
        # The queue filled up after the pre-check above.
        logger.warning(f'Refusing inference at enqueue: {e}')
        return _queue_saturated_json(response_formatter, e.retry_after)
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    logger.info(f'Agent execution enqueued: {result.execution_id}')
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Agent inference queued successfully',
                'data': result.model_dump(mode='json'),
            }
        ),
    )


@async_router.post(
    '/v3/workflows/{workflow_id}/inference',
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(
            requires(
                'workflows:InvokeWorkflow',
                resource=from_path('workflow', 'workflow_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def async_workflow_inference(
    request: Request,
    workflow_id: UUID,
    payload: WorkflowInferenceRequest,
    version: Optional[int] = Query(
        None,
        description='Specific workflow version to run; defaults to current_version',
    ),
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    workflow_crud_service: WorkflowCrudService = Depends(
        Provide[AgentsContainer.workflow_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    logger.info(
        f'Async workflow inference requested for workflow_id: {workflow_id}, version: {version}'
    )

    access_token, app_key = extract_auth_credentials(request)

    validate_inference_inputs_media(payload.inputs)

    queue_full = await _queue_saturated_response(
        async_agentic_execution_service, response_formatter
    )
    if queue_full is not None:
        return queue_full

    try:
        workflow_data = await workflow_crud_service.get_workflow(
            workflow_id, version=version
        )
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    try:
        result = await async_agentic_execution_service.create_and_enqueue_workflow(
            workflow_id=workflow_id,
            workflow_name=workflow_data['name'],
            namespace=workflow_data['namespace_id'],
            inputs=payload.inputs,
            variables=payload.variables,
            output_json_enabled=payload.output_json_enabled,
            access_token=access_token,
            app_key=app_key,
            version=workflow_data.get('version'),
        )
    except QueueBackpressure as e:
        logger.warning(f'Refusing inference at enqueue: {e}')
        return _queue_saturated_json(response_formatter, e.retry_after)
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    logger.info(f'Workflow execution enqueued: {result.execution_id}')
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Workflow inference queued successfully',
                'data': result.model_dump(mode='json'),
            }
        ),
    )


@async_router.get(
    '/v1/agentic-executions/{execution_id}',
    dependencies=[
        Depends(
            requires(
                'agents:GetExecution',
                resource=from_path('agent_execution', 'execution_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def get_execution_status(
    request: Request,
    execution_id: UUID,
    show_error: bool = Query(False, description=_SHOW_ERROR_DESCRIPTION),
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    include_error = await _may_see_error(request, show_error)

    try:
        result = await async_agentic_execution_service.get_execution_status(
            execution_id, include_error=include_error
        )
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Execution status retrieved successfully',
                'data': result.model_dump(mode='json'),
            }
        ),
    )


@async_router.post(
    '/v1/agentic-executions/{execution_id}/cancel',
    dependencies=[
        Depends(
            requires(
                'agents:CancelExecution',
                resource=from_path('agent_execution', 'execution_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def cancel_execution(
    request: Request,
    execution_id: UUID,
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Admin only. Cancel a pending execution that no worker has picked up."""
    logger.info(f'Cancelling pending execution: {execution_id}')

    try:
        result = await async_agentic_execution_service.cancel_execution(execution_id)
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except ExecutionNotCancellable as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except BrokerUnavailable as e:
        # Nothing changed; safe to retry.
        logger.error(f'Failed to cancel execution {execution_id}: {e}')
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=response_formatter.buildErrorResponse(
                'Execution queue is unavailable. Please retry shortly.'
            ),
        )
    except CancellationIncomplete as e:
        # The task will not run, but the row wasn't updated. Not retryable.
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Execution cancelled successfully',
                'data': {
                    'execution_id': str(result.id),
                    'status': result.status,
                    'cancelled_at': result.completed_at.isoformat()
                    if result.completed_at
                    else None,
                },
            }
        ),
    )


@async_router.post(
    '/v1/agentic-executions/{execution_id}/retry',
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(
            requires(
                'agents:RetryExecution',
                resource=from_path('agent_execution', 'execution_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def retry_execution(
    request: Request,
    execution_id: UUID,
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    agent_crud_service: AgentCrudService = Depends(
        Provide[AgentsContainer.agent_crud_service]
    ),
    workflow_crud_service: WorkflowCrudService = Depends(
        Provide[AgentsContainer.workflow_crud_service]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Re-run a failed execution with its stored inputs and variables.

    Runs the entity's current version. Only the newest run of a chain can be
    retried, up to the configured number of attempts.
    """
    logger.info(f'Retry requested for execution: {execution_id}')

    access_token, app_key = extract_auth_credentials(request)

    queue_full = await _queue_saturated_response(
        async_agentic_execution_service, response_formatter
    )
    if queue_full is not None:
        return queue_full

    try:
        parent = await async_agentic_execution_service.get_retryable_execution(
            execution_id
        )
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except ExecutionNotRetryable as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    workflow_name = None
    try:
        # The one the failed run used, whoever asks for the retry.
        with seen_from(parent.namespace_id):
            if parent.entity_type == 'agent':
                entity_data = await agent_crud_service.get_agent(parent.entity_id)
            else:
                entity_data = await workflow_crud_service.get_workflow(parent.entity_id)
                workflow_name = entity_data['name']
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    if parent.llm_inference_config_id:
        with use_scope(narrowed_to(entity_data['namespace_id'])):
            llm_config = await llm_inference_config_service.get_public_config(
                parent.llm_inference_config_id
            )
        if not llm_config:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {parent.llm_inference_config_id}'
                ),
            )

    try:
        result = await async_agentic_execution_service.retry_execution(
            parent,
            access_token=access_token,
            app_key=app_key,
            version=entity_data.get('version'),
            namespace=entity_data['namespace_id'],
            workflow_name=workflow_name,
        )
    except QueueBackpressure as e:
        logger.warning(f'Refusing retry at enqueue: {e}')
        return _queue_saturated_json(response_formatter, e.retry_after)
    except ExecutionNotRetryable as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    logger.info(f'Execution {execution_id} retried as {result.execution_id}')
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Execution retry queued successfully',
                'data': result.model_dump(mode='json'),
            }
        ),
    )


@async_router.get(
    '/v1/agentic-executions',
    dependencies=[
        Depends(
            requires(
                'agents:ListExecutions',
                resource=from_path('agent_execution'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def list_executions(
    request: Request,
    entity_id: Optional[UUID] = Query(
        None, description='Filter by agent or workflow UUID'
    ),
    entity_type: Optional[str] = Query(
        None, description='Filter by entity type: agent or workflow'
    ),
    execution_status: Optional[str] = Query(
        None, alias='status', description='Filter by status'
    ),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    show_error: bool = Query(False, description=_SHOW_ERROR_DESCRIPTION),
    async_agentic_execution_service: AsyncAgenticExecutionService = Depends(
        Provide[AgentsContainer.async_agentic_execution_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """List executions, newest first.

    The run's stored `variables` are filtered with `?variable.<key>=<value>`,
    and several AND together: an execution qualifies only if it carries every
    pair given. Being the caller's own names rather than a fixed set, these are
    read off the raw query string and do not appear in the OpenAPI schema.
    """
    include_error = await _may_see_error(request, show_error)

    # Rejected before the query: an unusable filter is a 400, not an empty page
    # that reads like a real answer.
    try:
        variable_filters = validate_variable_filters(_extract_variable_filters(request))
    except ValueError as e:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    results, total = await async_agentic_execution_service.list_executions(
        entity_id=entity_id,
        entity_type=entity_type,
        status=execution_status,
        variables=variable_filters or None,
        offset=offset,
        limit=limit,
        include_error=include_error,
    )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Executions retrieved successfully',
                'data': {
                    'executions': [r.model_dump(mode='json') for r in results],
                    'count': len(results),
                    'total': total,
                    'offset': offset,
                    'limit': limit,
                },
            }
        ),
    )
