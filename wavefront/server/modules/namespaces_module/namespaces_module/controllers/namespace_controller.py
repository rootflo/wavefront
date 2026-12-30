from typing import Optional, Self

from authz_module import Legacy, enforcement, from_path, principal_of, requires
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from dependency_injector.wiring import inject, Provide
from pydantic import BaseModel, ConfigDict, Field, model_validator

from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from common_module.common_container import CommonContainer
from namespaces_module.access import only_usable
from namespaces_module.errors import (
    NamespaceAlreadyExistsError,
    NamespaceNotEmptyError,
    NamespaceNotFoundError,
    NamespaceProtectedError,
)
from namespaces_module.namespaces_container import NamespacesContainer
from namespaces_module.services.namespace_service import NamespaceService

namespace_router = APIRouter()

NON_ADMIN_ERROR = 'Only admins can manage namespaces'


class CreateNamespacePayload(BaseModel):
    name: str
    description: Optional[str] = Field(None, description='Human-readable description')


class UpdateNamespacePayload(BaseModel):
    model_config = ConfigDict(extra='forbid')

    # Left out or valid: null is refused.
    name: str = Field(None, description='The old name keeps working')
    description: Optional[str] = Field(
        None, description='Replaces the description; null clears it'
    )

    @model_validator(mode='after')
    def _changes_something(self) -> Self:
        if not self.model_fields_set:
            raise ValueError('Send a name or a description')
        return self


@namespace_router.get(
    '/v1/namespaces',
    dependencies=[
        Depends(requires('agents:ListNamespaces', legacy=Legacy.AUTHENTICATED))
    ],
)
@inject
async def list_namespaces(
    request: Request,
    namespace_service: NamespaceService = Depends(
        Provide[NamespacesContainer.namespace_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    List the namespaces the caller may use: all of them, unless namespaces are
    enforced and the authz provider says otherwise

    Returns:
        JSONResponse: The namespaces, and whether they are enforced
    """
    logger.info('Listing namespaces')

    namespaces = await only_usable(request, await namespace_service.list_namespaces())

    logger.info(f'Successfully retrieved {len(namespaces)} namespaces')
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Namespaces retrieved successfully',
                'data': {
                    'namespaces': namespaces,
                    'count': len(namespaces),
                    'enforcement': enforcement.mode(),
                },
            }
        ),
    )


# InvalidNamespaceNameError is left to floware's exception handler, which answers
# 400 for every route that can create a namespace.
@namespace_router.post(
    '/v1/namespaces',
    dependencies=[
        Depends(
            requires(
                'namespaces:CreateNamespace',
                resource=from_path('namespace'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def create_namespace(
    payload: CreateNamespacePayload,
    namespace_service: NamespaceService = Depends(
        Provide[NamespacesContainer.namespace_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Create a namespace"""
    try:
        namespace = await namespace_service.create_namespace(
            payload.name, payload.description
        )
    except NamespaceAlreadyExistsError as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Namespace created successfully', 'data': namespace}
        ),
    )


@namespace_router.patch(
    '/v1/namespaces/{name}',
    dependencies=[
        Depends(
            requires(
                'namespaces:UpdateNamespace',
                resource=from_path('namespace', 'name'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def update_namespace(
    request: Request,
    name: str,
    payload: UpdateNamespacePayload,
    namespace_service: NamespaceService = Depends(
        Provide[NamespacesContainer.namespace_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Change a namespace's name or its description"""
    changes = payload.model_dump(exclude_unset=True)
    try:
        namespace = await namespace_service.update_namespace(name, **changes)
    except NamespaceNotFoundError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except (NamespaceAlreadyExistsError, NamespaceProtectedError) as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    if 'name' in changes:
        logger.info(
            f'Namespace {name}: name is now {changes["name"]}, '
            f'by {principal_of(request).caller}'
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Namespace updated successfully', 'data': namespace}
        ),
    )


@namespace_router.delete(
    '/v1/namespaces/{name}',
    dependencies=[
        Depends(
            requires(
                'namespaces:DeleteNamespace',
                resource=from_path('namespace', 'name'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def delete_namespace(
    name: str,
    namespace_service: NamespaceService = Depends(
        Provide[NamespacesContainer.namespace_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Delete an empty namespace; 409 with what it holds otherwise"""
    try:
        await namespace_service.delete_namespace(name)
    except NamespaceNotFoundError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except NamespaceProtectedError as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(e)),
        )
    except NamespaceNotEmptyError as e:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                **response_formatter.buildErrorResponse(str(e)),
                'data': {'contents': e.contents},
            },
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Namespace deleted successfully'}
        ),
    )
