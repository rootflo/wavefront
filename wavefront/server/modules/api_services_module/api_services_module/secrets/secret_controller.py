"""Admin API for the named secrets API service definitions reference.

A value is write-only: no route returns it.
"""

from typing import Optional
from uuid import UUID

from authz_module import AccessDenied, Legacy, from_path, requires
from authz_module.enforcement import is_usable
from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..api_services_container import ApiServicesContainer
from ..config.registry import ServiceRegistry
from ..utils.api_change_publisher import ApiChangePublisher, UpdateMessage
from .secret_store_service import SecretNotFound, SecretStoreService

secret_router = APIRouter()


class CreateSecretPayload(BaseModel):
    name: str
    value: str
    description: Optional[str] = None


class UpdateSecretPayload(BaseModel):
    value: Optional[str] = None
    description: Optional[str] = None


def _error(response_formatter: ResponseFormatter, status_code: int, message: str):
    return JSONResponse(
        status_code=status_code,
        content=response_formatter.buildErrorResponse(message),
    )


def _usable(services: list) -> list:
    """Ids of those of ``services``, as (namespace id, id), the caller may read."""
    return sorted(
        {
            service_id
            for namespace_id, service_id in services
            if is_usable(namespace_id, 'api_services', service_id)
        }
    )


async def _services_using(
    secret: dict,
    service_registry: ServiceRegistry,
    secret_store: SecretStoreService,
) -> list:
    """(namespace id, id) of the registered services whose reference means
    ``secret``: the same name in another namespace is another secret."""
    referencing = service_registry.referencing_copies(secret['name'])
    meant_in = await secret_store.meant_by(
        secret, [namespace_id for namespace_id, _ in referencing]
    )
    return [key for key in referencing if key[0] in meant_in]


async def _reload_referencing_services(
    secret: dict,
    service_registry: ServiceRegistry,
    api_change_publisher: ApiChangePublisher,
    secret_store: SecretStoreService,
) -> None:
    """Ask every pod to reload the services that use ``secret``."""
    services = await _services_using(secret, service_registry, secret_store)
    for namespace_id, service_id in services:
        api_change_publisher.publish_message(
            UpdateMessage(
                service_id=service_id,
                operation='update',
                metadata={
                    'reason': 'secret_changed',
                    'secret': secret['name'],
                    'namespace_id': namespace_id,
                },
            )
        )
    if services:
        logger.info(
            f'Secret {secret["name"]} changed; reloading services: '
            f'{", ".join(service_id for _, service_id in services)}'
        )


@secret_router.post(
    '/v1/secrets',
    dependencies=[
        Depends(
            requires(
                'secrets:CreateSecret',
                resource=from_path('secret'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def create_secret(
    request: Request,
    payload: CreateSecretPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_store: SecretStoreService = Depends(
        Provide[ApiServicesContainer.secret_store_service]
    ),
    service_registry: ServiceRegistry = Depends(
        Provide[ApiServicesContainer.service_registry]
    ),
    api_change_publisher: ApiChangePublisher = Depends(
        Provide[ApiServicesContainer.api_change_publisher]
    ),
):
    """Create a secret. The value is stored and never returned."""
    try:
        secret = await secret_store.create(
            name=payload.name, value=payload.value, description=payload.description
        )
    except ValueError as e:
        return _error(response_formatter, status.HTTP_400_BAD_REQUEST, str(e))
    except AccessDenied:
        raise
    except Exception:
        logger.exception('Failed to create secret')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to create secret',
        )

    # A service that referenced this name before it existed was skipped at load.
    await _reload_referencing_services(
        secret, service_registry, api_change_publisher, secret_store
    )
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {'secret': await with_namespace_name(secret)}
        ),
    )


@secret_router.get(
    '/v1/secrets',
    dependencies=[
        Depends(
            requires(
                'secrets:ListSecrets',
                resource=from_path('secret'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def list_secrets(
    request: Request,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_store: SecretStoreService = Depends(
        Provide[ApiServicesContainer.secret_store_service]
    ),
):
    """List secrets, without their values."""
    try:
        secrets = await secret_store.list()
    except AccessDenied:
        raise
    except Exception:
        logger.exception('Failed to list secrets')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to list secrets',
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'secrets': await with_namespace_names(secrets)}
        ),
    )


@secret_router.get(
    '/v1/secrets/{secret_id}',
    dependencies=[
        Depends(
            requires(
                'secrets:GetSecret',
                resource=from_path('secret', 'secret_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def get_secret(
    request: Request,
    secret_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_store: SecretStoreService = Depends(
        Provide[ApiServicesContainer.secret_store_service]
    ),
    service_registry: ServiceRegistry = Depends(
        Provide[ApiServicesContainer.service_registry]
    ),
):
    """One secret, without its value, and the services that reference it."""
    try:
        secret = await secret_store.get(secret_id)
    except SecretNotFound as e:
        return _error(response_formatter, status.HTTP_404_NOT_FOUND, str(e))
    except AccessDenied:
        raise
    except Exception:
        logger.exception(f'Failed to get secret {secret_id}')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to get secret',
        )
    secret['referenced_by'] = _usable(
        await _services_using(secret, service_registry, secret_store)
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'secret': await with_namespace_name(secret)}
        ),
    )


@secret_router.put(
    '/v1/secrets/{secret_id}',
    dependencies=[
        Depends(
            requires(
                'secrets:UpdateSecret',
                resource=from_path('secret', 'secret_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def update_secret(
    request: Request,
    secret_id: UUID,
    payload: UpdateSecretPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_store: SecretStoreService = Depends(
        Provide[ApiServicesContainer.secret_store_service]
    ),
    service_registry: ServiceRegistry = Depends(
        Provide[ApiServicesContainer.service_registry]
    ),
    api_change_publisher: ApiChangePublisher = Depends(
        Provide[ApiServicesContainer.api_change_publisher]
    ),
):
    """Rotate the value and/or edit the description.

    A new value reloads, on every pod, the services that reference the secret.
    """
    try:
        secret = await secret_store.update(
            secret_id, value=payload.value, description=payload.description
        )
    except SecretNotFound as e:
        return _error(response_formatter, status.HTTP_404_NOT_FOUND, str(e))
    except ValueError as e:
        return _error(response_formatter, status.HTTP_400_BAD_REQUEST, str(e))
    except AccessDenied:
        raise
    except Exception:
        logger.exception(f'Failed to update secret {secret_id}')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to update secret',
        )

    if payload.value is not None:
        await _reload_referencing_services(
            secret, service_registry, api_change_publisher, secret_store
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'secret': await with_namespace_name(secret)}
        ),
    )


@secret_router.delete(
    '/v1/secrets/{secret_id}',
    dependencies=[
        Depends(
            requires(
                'secrets:DeleteSecret',
                resource=from_path('secret', 'secret_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def delete_secret(
    request: Request,
    secret_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    secret_store: SecretStoreService = Depends(
        Provide[ApiServicesContainer.secret_store_service]
    ),
    service_registry: ServiceRegistry = Depends(
        Provide[ApiServicesContainer.service_registry]
    ),
):
    """Delete a secret. Refused with 409 while an API service references it."""
    try:
        secret = await secret_store.get(secret_id, changing=True)
    except SecretNotFound as e:
        return _error(response_formatter, status.HTTP_404_NOT_FOUND, str(e))
    except AccessDenied:
        raise
    except Exception:
        logger.exception(f'Failed to delete secret {secret_id}')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to delete secret',
        )

    services = await _services_using(secret, service_registry, secret_store)
    if services:
        shown = _usable(services)
        used_by = ', '.join(shown) or 'in another namespace'
        content = response_formatter.buildErrorResponse(
            f'Secret {secret["name"]} is used by API services: {used_by}'
        )
        content['data'] = {'service_ids': shown}
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=content)

    try:
        await secret_store.delete(secret_id, secret['namespace_id'])
    except SecretNotFound as e:
        return _error(response_formatter, status.HTTP_404_NOT_FOUND, str(e))
    except AccessDenied:
        raise
    except Exception:
        logger.exception(f'Failed to delete secret {secret_id}')
        return _error(
            response_formatter,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Failed to delete secret',
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Secret deleted', 'secret': await with_namespace_name(secret)}
        ),
    )
