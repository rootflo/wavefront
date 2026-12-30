from authz_module import AccessDenied, Legacy, from_path, requires
import uuid

from common_module.common_container import CommonContainer
from common_module.response_formatter import ResponseFormatter
from db_repo_module.namespace_names import with_namespace_names
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from llm_inference_config_module.container import LlmInferenceConfigContainer
from llm_inference_config_module.models.schemas import (
    CreateLlmInferenceConfigPayload,
    UpdateLlmInferenceConfigPayload,
    InferenceEngineType,
    UNSET,
)
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)
from authz_module.authn import require_secret_access

llm_inference_config_router = APIRouter()


@llm_inference_config_router.post(
    '/v1/llm-inference-configs',
    dependencies=[
        Depends(
            requires(
                'models:CreateModelConfig',
                resource=from_path('llm_inference_config'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required to manage models in the Model Hub',
            )
        )
    ],
)
@inject
async def create_llm_inference_config(
    request: Request,
    payload: CreateLlmInferenceConfigPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    try:
        config_dict = await llm_inference_config_service.create_config(
            llm_model=payload.llm_model,
            display_name=payload.display_name,
            api_key=payload.api_key,
            type=payload.type.value,
            base_url=payload.base_url,
            parameters=payload.parameters,
            model_type=payload.model_type,
        )

        return JSONResponse(
            status_code=status.HTTP_201_CREATED,
            content=response_formatter.buildSuccessResponse(
                {
                    'message': 'LLM inference configuration created successfully',
                    'config': config_dict,
                }
            ),
        )
    except AccessDenied:
        raise
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )


@llm_inference_config_router.get(
    '/v1/llm-inference-configs',
    dependencies=[
        Depends(
            requires(
                'models:ListModelConfigs',
                resource=from_path('llm_inference_config'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required to manage models in the Model Hub',
            )
        )
    ],
)
@inject
async def get_llm_inference_configs(
    request: Request,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    try:
        configs_list = await with_namespace_names(
            await llm_inference_config_service.list_configs()
        )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse({'configs': configs_list}),
        )
    except AccessDenied:
        raise
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )


@llm_inference_config_router.get(
    '/v1/llm-inference-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'models:GetModelConfig',
                resource=from_path('llm_inference_config', 'config_id'),
                legacy=Legacy.AUTHENTICATED,
            )
        )
    ],
)
@inject
async def get_llm_inference_config(
    request: Request,
    config_id: uuid.UUID,
    include_secrets: bool = False,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    if include_secrets:
        require_secret_access(request)

    try:
        # include_secrets returns the plaintext api_key to internal services
        if include_secrets:
            config_dict = await llm_inference_config_service.get_runtime_config(
                config_id
            )
        else:
            config_dict = await llm_inference_config_service.get_public_config(
                config_id
            )
        if not config_dict:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {config_id}'
                ),
            )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse(config_dict),
        )
    except AccessDenied:
        raise
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )


@llm_inference_config_router.patch(
    '/v1/llm-inference-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'models:UpdateModelConfig',
                resource=from_path('llm_inference_config', 'config_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required to manage models in the Model Hub',
            )
        )
    ],
)
@inject
async def update_llm_inference_config(
    request: Request,
    config_id: uuid.UUID,
    payload: UpdateLlmInferenceConfigPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    try:
        # Validate payload fields before update
        update_data = {}
        if payload.llm_model is not UNSET:
            update_data['llm_model'] = payload.llm_model
        if payload.display_name is not UNSET:
            if payload.display_name is None or (
                isinstance(payload.display_name, str)
                and not payload.display_name.strip()
            ):
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=response_formatter.buildErrorResponse(
                        'display_name cannot be null or empty'
                    ),
                )
            update_data['display_name'] = payload.display_name
        if payload.api_key is not UNSET:
            update_data['api_key'] = payload.api_key
        if payload.type is not UNSET:
            if payload.type is None:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=response_formatter.buildErrorResponse(
                        'type cannot be null or empty'
                    ),
                )
            if hasattr(payload.type, 'value'):
                # It's an enum object
                update_data['type'] = payload.type.value
            elif isinstance(payload.type, str) and payload.type in [
                e.value for e in InferenceEngineType
            ]:
                # It's a valid enum value string
                update_data['type'] = payload.type
            else:
                # Invalid value
                valid_values = [e.value for e in InferenceEngineType]
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=response_formatter.buildErrorResponse(
                        f'Invalid type value. Must be one of: {valid_values}'
                    ),
                )
        if payload.model_type is not UNSET:
            if payload.model_type is None:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=response_formatter.buildErrorResponse(
                        'model_type cannot be null'
                    ),
                )
            if payload.model_type not in ['llm', 'embedding']:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=response_formatter.buildErrorResponse(
                        'Invalid model_type value. Must be "llm" or "embedding"'
                    ),
                )
            update_data['model_type'] = payload.model_type
        if payload.base_url is not UNSET:
            update_data['base_url'] = payload.base_url
        if payload.parameters is not UNSET:
            update_data['parameters'] = payload.parameters

        if not update_data:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content=response_formatter.buildErrorResponse(
                    'No valid fields provided for update'
                ),
            )

        # Update via service (handles caching)
        config_dict = await llm_inference_config_service.update_config(
            config_id, **update_data
        )

        if not config_dict:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {config_id}'
                ),
            )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse(
                {
                    'message': 'LLM inference configuration updated successfully',
                    'config': config_dict,
                }
            ),
        )
    except AccessDenied:
        raise
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )


@llm_inference_config_router.delete(
    '/v1/llm-inference-configs/{config_id}',
    dependencies=[
        Depends(
            requires(
                'models:DeleteModelConfig',
                resource=from_path('llm_inference_config', 'config_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required to manage models in the Model Hub',
            )
        )
    ],
)
@inject
async def delete_llm_inference_config(
    request: Request,
    config_id: uuid.UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    llm_inference_config_service: LlmInferenceConfigService = Depends(
        Provide[LlmInferenceConfigContainer.llm_inference_config_service]
    ),
):
    try:
        deleted = await llm_inference_config_service.delete_config(config_id)
        if not deleted:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=response_formatter.buildErrorResponse(
                    f'LLM inference configuration not found: {config_id}'
                ),
            )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse(
                {
                    'message': 'LLM inference configuration deleted successfully',
                    'config_id': str(config_id),
                }
            ),
        )
    except AccessDenied:
        raise
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(str(e)),
        )
