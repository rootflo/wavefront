from authz_module import Legacy, from_path, requires
from uuid import UUID

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Path, Query, Request, status
from fastapi.responses import JSONResponse

from common_module.common_container import CommonContainer
from common_module.response_formatter import ResponseFormatter
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)
from authz_module.authn import require_secret_access
from voice_agents_module.models.tts_schemas import (
    CreateTtsConfigPayload,
    UpdateTtsConfigPayload,
    UNSET,
)
from voice_agents_module.services.tts_config_service import TtsConfigService
from voice_agents_module.voice_agents_container import VoiceAgentsContainer

tts_config_router = APIRouter()


@tts_config_router.post(
    '/v1/tts-configs',
    dependencies=[
        Depends(
            requires(
                'voice:CreateTtsConfig',
                resource=from_path('tts_config'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def create_tts_config(
    request: Request,
    payload: CreateTtsConfigPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tts_config_service: TtsConfigService = Depends(
        Provide[VoiceAgentsContainer.tts_config_service]
    ),
):
    """
    Create a new TTS configuration

    Creates a Text-to-Speech provider configuration with credentials only.

    Args:
        payload: Configuration details including provider and api_key

    Returns:
        JSONResponse: Created configuration (api_key excluded)
    """
    config = await tts_config_service.create_config(
        display_name=payload.display_name,
        description=payload.description,
        provider=payload.provider.value,
        api_key=payload.api_key,
        region=payload.region,
    )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'TTS configuration created successfully',
                'tts_config_id': str(config['id']),
            }
        ),
    )


@tts_config_router.get(
    '/v1/tts-configs',
    dependencies=[
        Depends(
            requires(
                'voice:ListTtsConfigs',
                resource=from_path('tts_config'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def list_tts_configs(
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tts_config_service: TtsConfigService = Depends(
        Provide[VoiceAgentsContainer.tts_config_service]
    ),
):
    """
    List all TTS configurations

    Returns:
        JSONResponse: List of configurations (api_key excluded)
    """
    configs_data = await with_namespace_names(await tts_config_service.list_configs())

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse({'tts_configs': configs_data}),
    )


@tts_config_router.get(
    '/v1/tts-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'voice:GetTtsConfig',
                resource=from_path('tts_config', 'config_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def get_tts_config(
    request: Request,
    config_id: UUID = Path(..., description='The ID of the TTS configuration'),
    include_secrets: bool = Query(
        False, description='Return the api_key in plaintext (internal services only)'
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tts_config_service: TtsConfigService = Depends(
        Provide[VoiceAgentsContainer.tts_config_service]
    ),
):
    """
    Get a single TTS configuration by ID

    Args:
        config_id: UUID of the configuration to retrieve
        include_secrets: Return the api_key in plaintext. Only internal
            service callers may set it. Used by call_processing.

    Returns:
        JSONResponse: Configuration details (has_api_key instead of api_key,
        unless include_secrets)
    """
    if include_secrets:
        require_secret_access(request)
        config_dict = await tts_config_service.get_runtime_config(config_id)
    else:
        config_dict = await tts_config_service.get_config(config_id)

    if not config_dict:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(
                f'TTS configuration not found with id: {config_id}'
            ),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            await with_namespace_name(config_dict)
        ),
    )


@tts_config_router.put(
    '/v1/tts-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'voice:UpdateTtsConfig',
                resource=from_path('tts_config', 'config_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def update_tts_config(
    config_id: UUID = Path(..., description='The ID of the TTS configuration'),
    payload: UpdateTtsConfigPayload = ...,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tts_config_service: TtsConfigService = Depends(
        Provide[VoiceAgentsContainer.tts_config_service]
    ),
):
    """
    Update a TTS configuration

    Updates specified fields of a TTS configuration.
    Only provided fields will be updated.

    Args:
        config_id: UUID of the configuration to update
        payload: Fields to update

    Returns:
        JSONResponse: Success message
    """
    # Build update dict (only include set fields)
    update_data = {}
    if payload.display_name is not UNSET:
        update_data['display_name'] = payload.display_name
    if payload.description is not UNSET:
        update_data['description'] = payload.description
    if payload.api_key is not UNSET:
        update_data['api_key'] = payload.api_key
    if payload.region is not UNSET:
        update_data['region'] = payload.region

    if not update_data:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse('No fields to update'),
        )

    updated_config = await tts_config_service.update_config(config_id, **update_data)

    if not updated_config:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(
                f'TTS configuration not found with id: {config_id}'
            ),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'TTS configuration updated successfully',
                'tts_config_id': str(config_id),
            }
        ),
    )


@tts_config_router.delete(
    '/v1/tts-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'voice:DeleteTtsConfig',
                resource=from_path('tts_config', 'config_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def delete_tts_config(
    config_id: UUID = Path(..., description='The ID of the TTS configuration'),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    tts_config_service: TtsConfigService = Depends(
        Provide[VoiceAgentsContainer.tts_config_service]
    ),
):
    """
    Delete a TTS configuration (soft delete)

    Marks the configuration as deleted (sets is_deleted=True).

    Args:
        config_id: UUID of the configuration to delete

    Returns:
        JSONResponse: Success message
    """
    deleted = await tts_config_service.delete_config(config_id)

    if not deleted:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(
                f'TTS configuration not found with id: {config_id}'
            ),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'TTS configuration deleted successfully',
                'tts_config_id': str(config_id),
            }
        ),
    )
