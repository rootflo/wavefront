from typing import Any, Dict, List, Optional

from authz_module import Legacy, from_path, principal_of, requires
from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from floware.di.application_container import ApplicationContainer
from floware.namespace_move.copier import NamespaceCopier
from floware.namespace_move.mover import NamespaceMover
from namespaces_module.controllers.namespace_controller import NON_ADMIN_ERROR
from namespaces_module.errors import NamespaceNotFoundError
from pydantic import BaseModel, Field

# Not in namespaces_module: finding what uses a thing needs agents_module, which
# depends on it.
namespace_resource_router = APIRouter()


class ResourceItem(BaseModel):
    kind: str = Field(..., description='As the list of resources names it')
    id: str
    # Where it is now. Needed for a copy: without it, the original is meant.
    namespace: Optional[str] = None


class MoveResourcesPayload(BaseModel):
    items: List[ResourceItem] = Field(..., min_length=1)
    dry_run: bool = Field(True, description='Only say what the move would do')


class CopyResourcesPayload(BaseModel):
    items: List[ResourceItem] = Field(..., min_length=1)
    with_uses: bool = Field(
        False, description='Also copy what they use and the namespace does not have'
    )
    dry_run: bool = Field(True, description='Only say what the copy would do')


@namespace_resource_router.get(
    '/v1/namespaces/{name}/resources',
    dependencies=[
        Depends(
            requires(
                'namespaces:ListResources',
                resource=from_path('namespace', 'name'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def list_resources(
    name: str,
    namespace_mover: NamespaceMover = Depends(
        Provide[ApplicationContainer.namespace_mover]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Kind, id and name of everything in a namespace"""
    try:
        resources = await namespace_mover.list_resources(name)
    except NamespaceNotFoundError as e:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(e)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Resources retrieved successfully',
                'data': {'resources': resources, 'count': len(resources)},
            }
        ),
    )


@namespace_resource_router.post(
    '/v1/namespaces/{name}/resources',
    dependencies=[
        Depends(
            requires(
                'namespaces:MoveResources',
                resource=from_path('namespace', 'name'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def move_resources(
    request: Request,
    name: str,
    payload: MoveResourcesPayload,
    namespace_mover: NamespaceMover = Depends(
        Provide[ApplicationContainer.namespace_mover]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Move things into a namespace, or only say what that would break. 409 if
    something stands in the way: then nothing is moved"""
    result = await namespace_mover.move(
        [(item.kind, item.id, item.namespace) for item in payload.items],
        name,
        payload.dry_run,
    )
    return _answer(request, name, 'moved', result, response_formatter)


@namespace_resource_router.post(
    '/v1/namespaces/{name}/copy',
    dependencies=[
        Depends(
            requires(
                'namespaces:CopyResources',
                resource=from_path('namespace', 'name'),
                legacy=Legacy.ADMIN,
                deny_message=NON_ADMIN_ERROR,
            )
        )
    ],
)
@inject
async def copy_resources(
    request: Request,
    name: str,
    payload: CopyResourcesPayload,
    namespace_copier: NamespaceCopier = Depends(
        Provide[ApplicationContainer.namespace_copier]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """Copy things into a namespace, or only say what that would do. A copy keeps its
    id. 409 if something stands in the way: then nothing is copied"""
    result = await namespace_copier.copy(
        [(item.kind, item.id, item.namespace) for item in payload.items],
        name,
        payload.with_uses,
        payload.dry_run,
    )
    return _answer(request, name, 'copied', result, response_formatter)


def _answer(
    request: Request,
    name: str,
    done: str,
    result: Dict[str, Any],
    response_formatter: ResponseFormatter,
) -> JSONResponse:
    """``done`` is `moved` or `copied`, and where the result has what was."""
    if result['dry_run']:
        message = f'Nothing {done}: this was a dry run'
    elif result['blockers']:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                **response_formatter.buildErrorResponse(
                    f"Nothing was {done} to '{name}'"
                ),
                'data': result,
            },
        )
    else:
        message = f'Resources {done} successfully'
        things = ', '.join(
            f"{thing['kind']} {thing['id']} (from {thing['namespace']})"
            for thing in result[done]
        )
        logger.info(
            f'Namespace {name}: {done} {things or "nothing"}, '
            f'by {principal_of(request).caller}'
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': message, 'data': result}
        ),
    )
