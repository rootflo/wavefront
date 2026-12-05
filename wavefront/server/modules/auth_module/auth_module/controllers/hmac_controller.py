import secrets
import uuid
from typing import Optional

from auth_module.auth_container import AuthContainer
from auth_module.services.payload_encryption_service import (
    PayloadEncryptionService,
    PayloadEncryptionSettings,
    UnknownClientKeysError,
)
from common_module.common_container import CommonContainer
from common_module.response_formatter import ResponseFormatter
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.auth_secrets import AuthSecrets
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector.wiring import inject
from dependency_injector.wiring import Provide
from fastapi import Depends
from fastapi import Request
from fastapi import status
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter
from user_management_module.utils.user_utils import check_is_admin
from user_management_module.utils.user_utils import get_current_user

hmac_router = APIRouter()

# Upper bound on the key listing; keys are created by hand, one per integration.
MAX_LISTED_SECRETS = 1000


async def _admin_error(
    request: Request, response_formatter: ResponseFormatter
) -> Optional[JSONResponse]:
    """None when the caller is an admin, otherwise the response to return."""
    if getattr(request.state, 'session', None) is None:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content=response_formatter.buildErrorResponse('Not authenticated'),
        )
    role_id, _, _ = get_current_user(request)
    if not await check_is_admin(role_id):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content=response_formatter.buildErrorResponse('Admin access required'),
        )
    return None


@hmac_router.post('/v1/developer/secrets')
@inject
async def generate_hmac_secret(
    request: Request,
    auth_secrets_repository: SQLAlchemyRepository[AuthSecrets] = Depends(
        Provide[AuthContainer.auth_secrets_repository]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_cipher: SecretCipher = Depends(Provide[CommonContainer.secret_cipher]),
):
    """Generate a new HMAC client key and secret pair."""
    if error := await _admin_error(request, response_formatter):
        return error

    # Generate cryptographically secure random values
    client_key = f'hmac_{uuid.uuid4().hex[:16]}'
    client_secret = secrets.token_hex(32)  # 64 character hex string

    # Store in database
    auth_secret = await auth_secrets_repository.create(
        client_key=client_key, client_secret=await secret_cipher.aprotect(client_secret)
    )

    # The plaintext secret is returned only here, once
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'client_key': auth_secret.client_key,
                'client_secret': client_secret,
                'created_at': auth_secret.created_at.isoformat(),
            }
        ),
    )


@hmac_router.get('/v1/developer/secrets')
@inject
async def list_hmac_secrets(
    request: Request,
    auth_secrets_repository: SQLAlchemyRepository[AuthSecrets] = Depends(
        Provide[AuthContainer.auth_secrets_repository]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """List HMAC client keys. Secrets are never returned after creation."""
    if error := await _admin_error(request, response_formatter):
        return error

    rows = await auth_secrets_repository.find(
        limit=MAX_LISTED_SECRETS, order_by='created_at'
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'secrets': [
                    {
                        'id': str(row.id),
                        'client_key': row.client_key,
                        'created_at': row.created_at.isoformat(),
                    }
                    for row in rows
                ]
            }
        ),
    )


@hmac_router.delete('/v1/developer/secrets/{client_key}')
@inject
async def delete_hmac_secret(
    request: Request,
    client_key: str,
    auth_secrets_repository: SQLAlchemyRepository[AuthSecrets] = Depends(
        Provide[AuthContainer.auth_secrets_repository]
    ),
    payload_encryption_service: PayloadEncryptionService = Depends(
        Provide[AuthContainer.payload_encryption_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Delete an HMAC client key.

    Refused while a payload-encryption rule names the key: the route would
    otherwise keep requiring a key nobody can use any more.
    """
    if error := await _admin_error(request, response_formatter):
        return error

    if not await auth_secrets_repository.find_one(client_key=client_key):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse('Client key not found'),
        )

    settings = await payload_encryption_service.get_settings()
    if paths := settings.paths_using(client_key):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                **response_formatter.buildErrorResponse(
                    'Client key is used by payload encryption rules; '
                    'remove it from them first'
                ),
                'data': {'paths': paths},
            },
        )

    await auth_secrets_repository.delete_all(client_key=client_key)
    payload_encryption_service.forget_key(client_key)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse({'client_key': client_key}),
    )


@hmac_router.get('/v1/developer/payload-encryption')
@inject
async def get_payload_encryption_rules(
    request: Request,
    payload_encryption_service: PayloadEncryptionService = Depends(
        Provide[AuthContainer.payload_encryption_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """The routes that take an encrypted body, and the keys allowed on each."""
    if error := await _admin_error(request, response_formatter):
        return error

    settings = await payload_encryption_service.get_settings()
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(settings.model_dump()),
    )


@hmac_router.put('/v1/developer/payload-encryption')
@inject
async def put_payload_encryption_rules(
    request: Request,
    settings: PayloadEncryptionSettings,
    payload_encryption_service: PayloadEncryptionService = Depends(
        Provide[AuthContainer.payload_encryption_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Replace the payload-encryption rules wholesale.

    Other workers pick the change up within the rules cache TTL (30s).
    """
    if error := await _admin_error(request, response_formatter):
        return error

    try:
        stored = await payload_encryption_service.replace_settings(settings)
    except UnknownClientKeysError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(
                f'Unknown client keys: {", ".join(exc.client_keys)}'
            ),
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(stored.model_dump()),
    )
