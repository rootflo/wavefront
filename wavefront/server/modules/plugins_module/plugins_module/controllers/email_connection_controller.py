from authz_module import Legacy, from_path, principal_of, public_route, requires
from authz_module.scope import system_scope
from typing import Optional
from urllib.parse import urlencode, urlparse
from uuid import UUID

from common_module.common_container import CommonContainer
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from db_repo_module.namespace_names import (
    with_namespace_name,
    with_namespace_names,
)
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from mailer import EmailProviderError

from plugins_module.plugins_container import PluginsContainer
from plugins_module.services.oauth_app_service import OAuthAppNotFound
from plugins_module.services.email_connection_service import (
    ConnectionNotFound,
    EmailAppNotConfigured,
    EmailConnectionService,
    InsufficientScope,
    InvalidConnectionState,
    MailboxMismatch,
)
from plugins_module.services.email_send_service import EmailSendService
from plugins_module.utils.email_helper import (
    AuthorizeEmailConnectionPayload,
    CreateEmailConnectionPayload,
    SendEmailPayload,
    is_allowed_client_redirect,
)

email_connection_router = APIRouter(prefix='/v1/email-connections', tags=['email'])


def _client_redirect(
    url: Optional[str],
    web_url: str,
    *,
    error: Optional[str] = None,
) -> Optional[str]:
    """Return an absolute client URL when it matches `[web].url` origin."""
    if not url or not is_allowed_client_redirect(url, web_url):
        return None
    if error:
        separator = '&' if urlparse(url).query else '?'
        return f'{url}{separator}{urlencode({"error": error})}'
    return url


# Unauthenticated OAuth callback: never echo exception text (mailbox addresses,
# state details) to the browser. Map failures to fixed public messages; details
# stay in server logs.
_OAUTH_CALLBACK_PUBLIC_ERRORS = {
    status.HTTP_400_BAD_REQUEST: 'Email connection could not be completed.',
    status.HTTP_404_NOT_FOUND: 'Email connection could not be completed.',
    status.HTTP_502_BAD_GATEWAY: 'Email provider authorization failed. Please try again.',
}
_OAUTH_STATE_PUBLIC_ERROR = 'Invalid or expired authorization request.'


# Declared before '/{connection_id}': FastAPI matches in declaration order, so
# the dynamic route would otherwise swallow this with connection_id='oauth'.
@email_connection_router.get('/oauth/callback', dependencies=[Depends(public_route)])
@inject
async def email_oauth_callback(
    state: str = Query(...),
    code: str = Query(...),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    config: dict = Depends(Provide[PluginsContainer.config]),
):
    """Where the provider returns after consent.

    Unauthenticated by necessity: the user arrives here from the provider's
    domain. `state` is an opaque nonce; connection id and redirects come from
    the server-side record. The initiating session bound into that record must
    still be live before any authorization code is exchanged.
    """
    web_url = ((config.get('web') or {}).get('url') or '').strip()

    try:
        # No caller to take a scope from. Everything this touches comes from the
        # state floware stored.
        with system_scope('email OAuth callback'):
            (
                connection,
                success_redirect_url,
                failure_redirect_url,
            ) = await email_connection_service.complete_oauth(state=state, code=code)
    except ValueError as exc:
        logger.warning('Email OAuth callback rejected invalid state: %s', exc)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(_OAUTH_STATE_PUBLIC_ERROR),
        )
    except ConnectionNotFound as exc:
        return _callback_failure(
            exc,
            status.HTTP_404_NOT_FOUND,
            getattr(exc, 'oauth_failure_redirect_url', None),
            web_url,
            response_formatter,
        )
    except (MailboxMismatch, InvalidConnectionState, EmailAppNotConfigured) as exc:
        return _callback_failure(
            exc,
            status.HTTP_400_BAD_REQUEST,
            getattr(exc, 'oauth_failure_redirect_url', None),
            web_url,
            response_formatter,
        )
    except EmailProviderError as exc:
        return _callback_failure(
            exc,
            status.HTTP_502_BAD_GATEWAY,
            getattr(exc, 'oauth_failure_redirect_url', None),
            web_url,
            response_formatter,
        )

    redirect = _client_redirect(success_redirect_url, web_url)
    if redirect:
        return RedirectResponse(url=redirect)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Mailbox connected',
                'connection': await with_namespace_name(connection),
            }
        ),
    )


def _callback_failure(
    exc: Exception,
    status_code: int,
    failure_redirect_url: Optional[str],
    web_url: str,
    response_formatter: ResponseFormatter,
):
    logger.warning(
        'Email OAuth callback failed (%s): %s', type(exc).__name__, exc, exc_info=True
    )
    public_message = _OAUTH_CALLBACK_PUBLIC_ERRORS.get(
        status_code, 'Email connection could not be completed.'
    )
    redirect = _client_redirect(failure_redirect_url, web_url, error=public_message)
    if redirect:
        return RedirectResponse(url=redirect)
    return JSONResponse(
        status_code=status_code,
        content=response_formatter.buildErrorResponse(public_message),
    )


@email_connection_router.post(
    '',
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(
            requires(
                'email:CreateConnection',
                resource=from_path('email_connection'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def create_email_connection(
    request: Request,
    payload: CreateEmailConnectionPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
    config: dict = Depends(Provide[PluginsContainer.config]),
):
    """Start connecting a mailbox: returns the consent URL to send the user to."""
    web_url = ((config.get('web') or {}).get('url') or '').strip()
    for field_name, redirect_url in (
        ('success_redirect_url', payload.success_redirect_url),
        ('failure_redirect_url', payload.failure_redirect_url),
    ):
        if redirect_url and not is_allowed_client_redirect(redirect_url, web_url):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content=response_formatter.buildErrorResponse(
                    f'{field_name} must match the configured web URL origin'
                ),
            )

    try:
        principal = principal_of(request)
        user_id, session_id = principal.id, principal.session_id
        connection, consent_url = await email_connection_service.create_connection(
            name=payload.name,
            provider=payload.provider,
            capabilities=payload.capabilities,
            oauth_app_id=UUID(payload.oauth_app_id),
            created_by=user_id,
            session_id=session_id,
            success_redirect_url=payload.success_redirect_url,
            failure_redirect_url=payload.failure_redirect_url,
        )
    except EmailAppNotConfigured as exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Email connection created; authorize it to finish',
                'connection': await with_namespace_name(connection),
                'authorization_url': consent_url,
            }
        ),
    )


@email_connection_router.get(
    '',
    dependencies=[
        Depends(
            requires(
                'email:ListConnections',
                resource=from_path('email_connection'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def list_email_connections(
    request: Request,
    provider: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias='status'),
    limit: int = Query(default=100, ge=1, le=500),
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
):
    """List connections. Admin-only until email RBAC is configured."""
    try:
        connections = await email_connection_service.list_connections(
            provider=provider, status=status_filter, limit=limit
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse(
                {'connections': await with_namespace_names(connections)}
            ),
        )
    except Exception:
        logger.exception('Failed to list email connections')
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_formatter.buildErrorResponse(
                'Failed to list email connections'
            ),
        )


@email_connection_router.get(
    '/{connection_id}',
    dependencies=[
        Depends(
            requires(
                'email:GetConnection',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def get_email_connection(
    request: Request,
    connection_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
):
    """Fetch one connection. Admin-only until email RBAC is configured."""
    try:
        connection = await email_connection_service.get_connection(connection_id)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_formatter.buildSuccessResponse(
                {'connection': await with_namespace_name(connection)}
            ),
        )
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )


@email_connection_router.post(
    '/{connection_id}/authorize',
    dependencies=[
        Depends(
            requires(
                'email:AuthorizeConnection',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def authorize_email_connection(
    request: Request,
    connection_id: UUID,
    payload: AuthorizeEmailConnectionPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
    config: dict = Depends(Provide[PluginsContainer.config]),
):
    """Consent URL for a first grant or to add capabilities to an existing one.

    Already-granted capabilities are included automatically, so upgrading never
    costs the connection its existing permissions.
    """
    web_url = ((config.get('web') or {}).get('url') or '').strip()
    for field_name, redirect_url in (
        ('success_redirect_url', payload.success_redirect_url),
        ('failure_redirect_url', payload.failure_redirect_url),
    ):
        if redirect_url and not is_allowed_client_redirect(redirect_url, web_url):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content=response_formatter.buildErrorResponse(
                    f'{field_name} must match the configured web URL origin'
                ),
            )

    try:
        principal = principal_of(request)
        user_id, session_id = principal.id, principal.session_id
        url = await email_connection_service.build_authorize_url(
            connection_id,
            payload.capabilities,
            session_id=session_id,
            user_id=user_id,
            success_redirect_url=payload.success_redirect_url,
            failure_redirect_url=payload.failure_redirect_url,
        )
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except (EmailAppNotConfigured, OAuthAppNotFound) as exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse({'authorization_url': url}),
    )


@email_connection_router.post(
    '/{connection_id}/verify',
    dependencies=[
        Depends(
            requires(
                'email:VerifyConnection',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def verify_email_connection(
    request: Request,
    connection_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
):
    """Refresh if needed and confirm the provider still accepts the tokens.

    Updates `status` / `last_error` so admins can tell a revoked grant from a
    still-working connection without waiting for the next send or trigger.
    """
    try:
        connection = await email_connection_service.verify_connection(connection_id)
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except MailboxMismatch as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except (InvalidConnectionState, EmailAppNotConfigured, OAuthAppNotFound) as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except EmailProviderError as exc:
        logger.exception(f'Provider rejected verify for connection {connection_id}')
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Email connection verified',
                'connection': await with_namespace_name(connection),
            }
        ),
    )


@email_connection_router.post(
    '/{connection_id}/set-primary',
    dependencies=[
        Depends(
            requires(
                'email:UpdateConnection',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def set_primary_email_connection(
    request: Request,
    connection_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
):
    """Make this connection the platform sender used by password reset mail and
    by any job that does not name its own sender."""
    try:
        connection = await email_connection_service.set_primary(connection_id)
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except InsufficientScope as exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except (InvalidConnectionState, EmailAppNotConfigured) as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {
                'message': 'Primary email connection updated',
                'connection': await with_namespace_name(connection),
            }
        ),
    )


@email_connection_router.post(
    '/{connection_id}/send',
    dependencies=[
        Depends(
            requires(
                'email:SendEmail',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def send_from_email_connection(
    request: Request,
    connection_id: UUID,
    payload: SendEmailPayload,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_send_service: EmailSendService = Depends(
        Provide[PluginsContainer.email_send_service]
    ),
):
    """Send one message from this connection.

    Admin-only until email RBAC is configured. The agent email tool posts here
    so it never handles tokens itself.
    """
    try:
        await email_send_service.send(
            subject=payload.subject,
            body_html=payload.body,
            recipients=payload.to,
            connection_id=connection_id,
            sender_display_name=payload.sender_display_name,
        )
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except InsufficientScope as exc:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except (InvalidConnectionState, EmailAppNotConfigured, ValueError) as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=response_formatter.buildErrorResponse(str(exc)),
        )
    except EmailProviderError as exc:
        logger.exception(f'Provider rejected send from connection {connection_id}')
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse({'message': 'Email sent'}),
    )


@email_connection_router.delete(
    '/{connection_id}',
    dependencies=[
        Depends(
            requires(
                'email:DeleteConnection',
                resource=from_path('email_connection', 'connection_id'),
                legacy=Legacy.ADMIN,
                deny_message='Admin access required',
            )
        )
    ],
)
@inject
async def delete_email_connection(
    request: Request,
    connection_id: UUID,
    response_formatter: ResponseFormatter = Depends(
        Provide[CommonContainer.response_formatter]
    ),
    email_connection_service: EmailConnectionService = Depends(
        Provide[PluginsContainer.email_connection_service]
    ),
):
    """Delete a connection and discard its tokens."""
    try:
        await email_connection_service.delete_connection(connection_id)
    except ConnectionNotFound as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=response_formatter.buildErrorResponse(str(exc)),
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=response_formatter.buildSuccessResponse(
            {'message': 'Email connection deleted'}
        ),
    )
