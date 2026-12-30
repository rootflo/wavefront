from authz_module import Legacy, from_path, requires
from json import JSONDecodeError
from typing import Optional
from uuid import UUID

from agents_module.utils.celery_backpressure import QueueBackpressure
from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse

from triggers_module.models.trigger_schemas import CreateTriggerRequest
from triggers_module.services.trigger_crud_service import (
    EntityNotFound,
    InvalidTriggerState,
    TriggerCrudService,
    TriggerNotFound,
)
from triggers_module.services.trigger_push_receiver import (
    TriggerMismatch,
    TriggerPushReceiver,
)
from triggers_module.triggers_container import TriggersContainer


trigger_router = APIRouter(prefix='/v1/triggers', tags=['triggers'])


@trigger_router.post(
    '',
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(
            requires(
                'triggers:CreateTrigger',
                resource=from_path('trigger'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def create_trigger(
    request: Request,
    payload: CreateTriggerRequest,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        result = await trigger_crud_service.create_trigger(payload)
    except EntityNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except InvalidTriggerState as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Trigger created',
                'data': result.model_dump(mode='json'),
            }
        ),
    )


@trigger_router.get(
    '',
    dependencies=[
        Depends(
            requires(
                'triggers:ListTriggers',
                resource=from_path('trigger'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def list_triggers(
    request: Request,
    provider: Optional[str] = Query(default=None),
    namespace: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias='status'),
    limit: int = Query(default=100, ge=1, le=500),
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    triggers = await trigger_crud_service.list_triggers(
        provider=provider, namespace=namespace, status=status_filter, limit=limit
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'data': await with_namespace_names(
                    t.model_dump(mode='json') for t in triggers
                )
            }
        ),
    )


@trigger_router.get(
    '/{trigger_id}',
    dependencies=[
        Depends(
            requires(
                'triggers:GetTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def get_trigger(
    request: Request,
    trigger_id: UUID,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        result = await trigger_crud_service.get_trigger(trigger_id)
    except TriggerNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'data': await with_namespace_name(result.model_dump(mode='json'))}
        ),
    )


@trigger_router.post(
    '/{trigger_id}/pause',
    dependencies=[
        Depends(
            requires(
                'triggers:PauseTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def pause_trigger(
    request: Request,
    trigger_id: UUID,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        result = await trigger_crud_service.pause_trigger(trigger_id)
    except TriggerNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'data': await with_namespace_name(result.model_dump(mode='json'))}
        ),
    )


@trigger_router.post(
    '/{trigger_id}/resume',
    dependencies=[
        Depends(
            requires(
                'triggers:ResumeTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def resume_trigger(
    request: Request,
    trigger_id: UUID,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        result = await trigger_crud_service.resume_trigger(trigger_id)
    except TriggerNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'data': await with_namespace_name(result.model_dump(mode='json'))}
        ),
    )


@trigger_router.post(
    '/{trigger_id}/retry',
    dependencies=[
        Depends(
            requires(
                'triggers:RetryTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def retry_trigger(
    request: Request,
    trigger_id: UUID,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        result = await trigger_crud_service.retry_trigger(trigger_id)
    except TriggerNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except InvalidTriggerState as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'data': await with_namespace_name(result.model_dump(mode='json'))}
        ),
    )


@trigger_router.delete(
    '/{trigger_id}',
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[
        Depends(
            requires(
                'triggers:DeleteTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def delete_trigger(
    request: Request,
    trigger_id: UUID,
    trigger_crud_service: TriggerCrudService = Depends(
        Provide[TriggersContainer.trigger_crud_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    try:
        await trigger_crud_service.delete_trigger(trigger_id)
    except TriggerNotFound:
        pass
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@trigger_router.post(
    '/{trigger_id}/{agentic_id}/invoke',
    dependencies=[
        Depends(
            requires(
                'triggers:InvokeTrigger',
                resource=from_path('trigger', 'trigger_id'),
                legacy=Legacy.PUBLIC,
            )
        )
    ],
)
@inject
async def invoke_trigger(
    request: Request,
    trigger_id: UUID,
    agentic_id: UUID,
    authorization: Optional[str] = Header(default=None),
    push_receiver: TriggerPushReceiver = Depends(
        Provide[TriggersContainer.trigger_push_receiver]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Inbox push webhook. Authenticated by provider OIDC, not by admin session."""
    try:
        raw_payload = await request.json()
    except (JSONDecodeError, ValueError) as exc:
        logger.warning(f'Trigger invoke received invalid JSON for {trigger_id}: {exc}')
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse('invalid_json_payload'),
        )

    try:
        result = await push_receiver.handle_push(
            trigger_id=trigger_id,
            agentic_id=agentic_id,
            raw_payload=raw_payload,
            authorization_header=authorization,
        )
    except TriggerMismatch as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except QueueBackpressure as exc:
        logger.warning(f'Trigger invoke refused for {trigger_id}: {exc}')
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content=response_formatter.buildErrorResponse(
                'Execution queue is saturated. Please retry shortly.'
            ),
            headers={'Retry-After': str(exc.retry_after)},
        )
    except Exception as exc:
        logger.exception(f'Trigger invoke failed for {trigger_id}: {exc}')
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse('internal_error'),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(result),
    )
