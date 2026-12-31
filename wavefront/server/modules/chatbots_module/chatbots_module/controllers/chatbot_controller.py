from authz_module import Legacy, from_path, requires
from uuid import UUID

from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)
from namespaces_module.names import namespace_for_new

from chatbots_module.chatbots_container import ChatbotsContainer
from chatbots_module.models.chatbot_schemas import (
    CreateChatbotPayload,
    UpdateChatbotPayload,
)
from chatbots_module.services.chatbot_service import (
    ChatbotNotFoundError,
    ChatbotService,
    ChatbotValidationError,
)

chatbot_router = APIRouter()

# Every route here is admin-gated, reads included. A chatbot's system_prompt is
# authored content -- it can carry proprietary instructions or embedded
# reference data -- and it is pinned into every session opened against the
# chatbot, so an unprivileged edit would change the premise of other people's
# conversations.
NON_ADMIN_ERROR = 'Only admins can manage chatbots'


@chatbot_router.post(
    '/v1/chatbots',
    dependencies=[
        Depends(
            requires(
                'chatbots:CreateChatbot',
                resource=from_path('chatbot'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def create_chatbot(
    request: Request,
    payload: CreateChatbotPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    chatbot_service: ChatbotService = Depends(
        Provide[ChatbotsContainer.chatbot_service]
    ),
):
    """Create a chatbot. Starts disabled unless `enabled` is passed."""

    try:
        chatbot = await chatbot_service.create_chatbot(
            name=payload.name,
            namespace=namespace_for_new(payload.namespace),
            description=payload.description,
            system_prompt=payload.system_prompt,
            welcome_message=payload.welcome_message,
            llm_config_id=payload.llm_config_id,
            config=payload.config,
            enabled=payload.enabled,
        )
    except ChatbotValidationError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Chatbot created successfully',
                'chatbot': await with_namespace_name(chatbot),
            }
        ),
    )


@chatbot_router.get(
    '/v1/chatbots',
    dependencies=[
        Depends(
            requires(
                'chatbots:ListChatbots',
                resource=from_path('chatbot'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def list_chatbots(
    request: Request,
    namespace: str | None = Query(None, description='Filter by namespace'),
    enabled: bool | None = Query(None, description='Filter by enabled flag'),
    limit: int = Query(100, ge=1, le=500),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    chatbot_service: ChatbotService = Depends(
        Provide[ChatbotsContainer.chatbot_service]
    ),
):
    """List chatbots, including their system prompts. Admin only."""

    chatbots = await chatbot_service.list_chatbots(
        namespace=namespace, enabled=enabled, limit=limit
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'chatbots': await with_namespace_names(chatbots)}
        ),
    )


@chatbot_router.get(
    '/v1/chatbots/{chatbot_id}',
    dependencies=[
        Depends(
            requires(
                'chatbots:GetChatbot',
                resource=from_path('chatbot', 'chatbot_id'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def get_chatbot(
    request: Request,
    chatbot_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    chatbot_service: ChatbotService = Depends(
        Provide[ChatbotsContainer.chatbot_service]
    ),
):
    """Read one chatbot, including its system prompt. Admin only."""

    try:
        chatbot = await chatbot_service.get_chatbot(chatbot_id)
    except ChatbotNotFoundError as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'chatbot': await with_namespace_name(chatbot.to_dict())}
        ),
    )


@chatbot_router.patch(
    '/v1/chatbots/{chatbot_id}',
    dependencies=[
        Depends(
            requires(
                'chatbots:UpdateChatbot',
                resource=from_path('chatbot', 'chatbot_id'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def update_chatbot(
    request: Request,
    chatbot_id: UUID,
    payload: UpdateChatbotPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    chatbot_service: ChatbotService = Depends(
        Provide[ChatbotsContainer.chatbot_service]
    ),
):
    """Partial update.

    Editing `system_prompt` affects new sessions only -- existing ones keep the
    snapshot taken when they were opened.
    """

    try:
        chatbot = await chatbot_service.update_chatbot(
            chatbot_id,
            name=payload.name,
            description=payload.description,
            system_prompt=payload.system_prompt,
            welcome_message=payload.welcome_message,
            llm_config_id=payload.llm_config_id,
            config=payload.config,
            enabled=payload.enabled,
        )
    except ChatbotNotFoundError as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except ChatbotValidationError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Chatbot updated successfully',
                'chatbot': await with_namespace_name(chatbot),
            }
        ),
    )


@chatbot_router.delete(
    '/v1/chatbots/{chatbot_id}',
    dependencies=[
        Depends(
            requires(
                'chatbots:DeleteChatbot',
                resource=from_path('chatbot', 'chatbot_id'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def delete_chatbot(
    request: Request,
    chatbot_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    chatbot_service: ChatbotService = Depends(
        Provide[ChatbotsContainer.chatbot_service]
    ),
):
    """Soft delete. Existing sessions stay readable but accept no new messages."""

    try:
        await chatbot_service.delete_chatbot(chatbot_id)
    except ChatbotNotFoundError as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    logger.info(f'Chatbot soft-deleted: {chatbot_id}')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Chatbot deleted successfully'}
        ),
    )
