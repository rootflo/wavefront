from authz_module import Legacy, define_action, is_allowed, principal_of, requires
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from common_module.response_formatter import ResponseFormatter
from common_module.common_container import CommonContainer
from dependency_injector.wiring import Provide, inject
from product_analysis_module.models.product_analysis import (
    CreateProductAnalysisPayload,
    ProductAnalysis,
)
from product_analysis_module.product_analysis_container import ProductAnalysisContainer
from product_analysis_module.product_analysis_service import ProductAnalysisService


product_analysis_router = APIRouter(prefix='/v1')

define_action(
    'analytics:GetAllLoginStats',
    legacy=Legacy.ADMIN,
    description="Login stats for every user, not only the caller's groups",
)

MAX_LOGIN_STATS_SPAN_DAYS = 366


def _access_denied(response_formatter: ResponseFormatter) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content=response_formatter.buildErrorResponse('Access denied'),
    )


def _forbidden(response_formatter: ResponseFormatter) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content=response_formatter.buildErrorResponse('Access denied'),
    )


def _validate_login_stats_range(
    start_date: date,
    end_date: date,
    response_formatter: ResponseFormatter,
) -> JSONResponse | None:
    if start_date > end_date:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(
                'start_date must be less than or equal to end_date'
            ),
        )
    if (end_date - start_date) > timedelta(days=MAX_LOGIN_STATS_SPAN_DAYS):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(
                f'date range too large (max {MAX_LOGIN_STATS_SPAN_DAYS} days)'
            ),
        )
    return None


async def _authorize_login_stats(
    request: Request,
    group_id: str | None,
    product_analysis_service: ProductAnalysisService,
    response_formatter: ResponseFormatter,
) -> tuple[list[str] | None, JSONResponse | None]:
    """Admit admins and managers, and say which groups the caller may see.

    Returns the groups to restrict the stats to, where None means every user.
    Admins are unrestricted and may narrow to any group; managers only ever see
    the groups they belong to, so a manager in no group sees nobody rather than
    everybody.
    """
    principal = principal_of(request)
    user_id = principal.id
    if principal.is_anonymous:
        return None, _access_denied(response_formatter)

    # Reaching here already took analytics:GetLoginStats (managers and admins).
    if await is_allowed(request, 'analytics:GetAllLoginStats'):
        return ([group_id] if group_id else None), None

    accessible_group_ids = await product_analysis_service.get_accessible_group_ids(
        user_id
    )
    if group_id:
        if group_id not in accessible_group_ids:
            return None, _forbidden(response_formatter)
        return [group_id], None

    return accessible_group_ids, None


@product_analysis_router.post(
    '/product-analysis',
    dependencies=[
        Depends(requires('analytics:CreateEvent', legacy=Legacy.AUTHENTICATED))
    ],
)
@inject
async def create_product_analysis(
    request: Request,
    payload: CreateProductAnalysisPayload,
    product_analysis_service: ProductAnalysisService = Depends(
        Provide[ProductAnalysisContainer.product_analysis_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    This endpoint is used to create a product analysis event.
    """

    principal = principal_of(request)
    user_role, user_id, session_id = (
        principal.role_id,
        principal.id,
        principal.session_id,
    )
    if principal.is_anonymous:
        return _access_denied(response_formatter)

    # Create ProductAnalysis object from the payload with server-added fields
    product_analysis = ProductAnalysis(
        event_name=payload.event_name,
        type=payload.type,
        sub_type=payload.sub_type,
        category=payload.category,
        sub_category=payload.sub_category,
        action=payload.action,
        action_type=payload.action_type,
        page=payload.page,
        page_path=payload.page_path,
        matadata=payload.matadata,
        user_id=user_id,
        user_role=user_role,
        session_id=session_id,
        created_at=datetime.now(),
    )

    await product_analysis_service.create_product_analysis(product_analysis)

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {'message': 'The event has been logged successfully'}
        ),
    )


@product_analysis_router.get(
    '/product-analysis',
    dependencies=[
        Depends(
            requires(
                'analytics:ListEvents',
                legacy=Legacy.ADMIN,
                deny_status=status.HTTP_401_UNAUTHORIZED,
                deny_message='Access denied',
            )
        )
    ],
)
@inject
async def get_product_analysis(
    request: Request,
    product_analysis_service: ProductAnalysisService = Depends(
        Provide[ProductAnalysisContainer.product_analysis_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    This endpoint is used to get the product analysis events if the user is an admin.
    """
    principal = principal_of(request)
    if principal.is_anonymous:
        return _access_denied(response_formatter)

    product_analysis = await product_analysis_service.get_product_analysis()
    product_analysis_response = [item.to_dict() for item in product_analysis]

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'product_analysis': product_analysis_response}
        ),
    )


@product_analysis_router.get(
    '/product-analysis/stats/login/summary',
    dependencies=[
        Depends(
            requires(
                'analytics:GetLoginStats',
                legacy=Legacy.MANAGER_OR_ADMIN,
                deny_message='Access denied',
            )
        )
    ],
)
@inject
async def get_product_login_stats_summary(
    request: Request,
    start_date: date = Query(...),
    end_date: date = Query(...),
    group_id: str | None = Query(None),
    product_analysis_service: ProductAnalysisService = Depends(
        Provide[ProductAnalysisContainer.product_analysis_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Admin or manager endpoint for login-stats summary cards.

    Managers only see users in groups they belong to.
    """
    group_ids, access_error = await _authorize_login_stats(
        request, group_id, product_analysis_service, response_formatter
    )
    if access_error:
        return access_error

    range_error = _validate_login_stats_range(start_date, end_date, response_formatter)
    if range_error:
        return range_error

    summary = await product_analysis_service.get_login_stats_summary(
        start_date=start_date,
        end_date=end_date,
        group_ids=group_ids,
    )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(summary),
    )


@product_analysis_router.get(
    '/product-analysis/stats/login',
    dependencies=[
        Depends(
            requires(
                'analytics:GetLoginStats',
                legacy=Legacy.MANAGER_OR_ADMIN,
                deny_message='Access denied',
            )
        )
    ],
)
@inject
async def get_product_login_stats(
    request: Request,
    start_date: date = Query(...),
    end_date: date = Query(...),
    group_id: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    product_analysis_service: ProductAnalysisService = Depends(
        Provide[ProductAnalysisContainer.product_analysis_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
):
    """
    Admin or manager endpoint for per-user login stats.

    Managers only see users in groups they belong to.
    """
    group_ids, access_error = await _authorize_login_stats(
        request, group_id, product_analysis_service, response_formatter
    )
    if access_error:
        return access_error

    range_error = _validate_login_stats_range(start_date, end_date, response_formatter)
    if range_error:
        return range_error

    login_stats, total = await product_analysis_service.get_login_stats(
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        offset=offset,
        group_ids=group_ids,
    )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'login_stats': login_stats,
                'total': total,
                'offset': offset,
                'limit': limit,
            }
        ),
    )
