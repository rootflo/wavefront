"""Console request authentication and authorization.

Authentication accepts a console session token only. Authorization is what each
route declares, decided by the provider ``AUTHZ_PROVIDER`` selects; by default
each action's legacy rule, where ``ADMIN`` means a console owner.
"""

from __future__ import annotations

from uuid import UUID

import jwt
from authz_module import (
    AuthenticationError,
    AuthzProvider,
    Principal,
    PrincipalType,
    install,
    load_provider,
)
from authz_module.authn import bearer_token
from authz_module.default import DefaultAuthorizer
from authz_module.middleware import AuthzMiddleware
from common_module.blocking_io import BlockingPoolBusyError, retry_after_seconds
from common_module.log.logger import logger
from common_module.response_formatter import ResponseFormatter
from common_module.security.public_key_cache import PublicKeyUnavailableError
from dependency_injector.wiring import Provide, inject
from fastapi import Request, status
from fastapi.responses import JSONResponse

from floconsole.constants.auth import AUTH_ROLE_ID
from floconsole.constants.user import UserRole
from floconsole.db.models.session import Session
from floconsole.db.models.user import User
from floconsole.db.repositories.sql_alchemy_repository import SQLAlchemyRepository
from floconsole.di.application_container import ApplicationContainer
from floconsole.services.token_service import TokenService

PUBLIC_PATHS = ('/', '/docs', '/openapi.json')
TOKEN_EXPIRED = 'Token has expired. Please log in again.'


def render_error(
    status_code: int, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content=ResponseFormatter().buildErrorResponse(error=message),
    )


class ConsoleAuthenticator:
    @inject
    async def authenticate(
        self,
        request: Request,
        token_service: TokenService = Provide[ApplicationContainer.token_service],
        session_repository: SQLAlchemyRepository[Session] = Provide[
            ApplicationContainer.session_repository
        ],
    ) -> Principal | None:
        token = bearer_token(request.headers)
        if token is None:
            return None

        try:
            decoded = await token_service.decode_token_async(token)
        except ValueError as e:
            logger.warning(f'Token validation error: {e}')
            raise AuthenticationError('Invalid token format')
        except jwt.ExpiredSignatureError as exc:
            logger.warning(f'ExpiredSignatureError in require_auth middleware: {exc}')
            raise AuthenticationError(TOKEN_EXPIRED)
        except jwt.InvalidTokenError as exc:
            # Malformed token, wrong algorithm, issuer or audience: the caller's
            # mistake, so 401 and a warning, never a 500.
            logger.warning(
                f'Invalid token in require_auth middleware: {type(exc).__name__}'
            )
            raise AuthenticationError('Invalid token')

        if 'session_id' not in decoded:
            logger.warning('Invalid token: missing session_id')
            raise AuthenticationError('Invalid token: session not found')

        if 'role_id' not in decoded or decoded['role_id'] != AUTH_ROLE_ID:
            logger.warning('Invalid token: Not the console user')
            raise AuthenticationError('Invalid token: Not the console user')

        session = await session_repository.find_one(id=decoded['session_id'])
        if not session:
            logger.warning('Invalid session: session not found in database')
            raise AuthenticationError('Invalid session')

        if str(session.user_id) != decoded['user_id']:
            logger.warning('Invalid session: session does not belong to user')
            raise AuthenticationError('Invalid session')

        return Principal(
            id=decoded['user_id'],
            type=PrincipalType.USER,
            role_id=decoded['role_id'],
            session_id=decoded['session_id'],
        )


class ConsoleLegacyResolver:
    """``ADMIN`` is a console owner; every authenticated caller is a console user."""

    async def is_admin(self, principal: Principal) -> bool:
        return await _is_owner(principal.id)

    async def is_manager(self, principal: Principal) -> bool:
        return False

    async def is_console_user(self, principal: Principal) -> bool:
        return principal.role_id == AUTH_ROLE_ID

    async def has_resource_scope(self, principal: Principal, scope: str) -> bool:
        return False

    def flag_enabled(self, flag: str) -> bool:
        return False

    async def row_filters(self, principal: Principal, datasource) -> list:
        # floconsole serves no datasources.
        return []


@inject
async def _is_owner(
    user_id: str,
    user_repository: SQLAlchemyRepository[User] = Provide[
        ApplicationContainer.user_repository
    ],
) -> bool:
    user = await user_repository.find_one(id=user_id)
    return bool(user) and user.role == UserRole.OWNER.value


def same_user(a: object, b: object) -> bool:
    try:
        return UUID(str(a)) == UUID(str(b))
    except ValueError:
        return False


def default_provider() -> AuthzProvider:
    return AuthzProvider(
        authenticator=ConsoleAuthenticator(),
        authorizer=DefaultAuthorizer(ConsoleLegacyResolver()),
    )


class RequireAuthMiddleware(AuthzMiddleware):
    def __init__(self, app, *, provider: AuthzProvider | None = None):
        if provider is None:
            provider = load_provider(service='floconsole', default=default_provider())
        install(provider)
        super().__init__(
            app,
            provider=provider,
            render_error=render_error,
            public_paths=PUBLIC_PATHS,
        )

    async def dispatch(self, request: Request, call_next):
        try:
            return await super().dispatch(request, call_next)
        except BlockingPoolBusyError as exc:
            # Middleware errors skip the app's exception handlers, so answer here.
            logger.warning(f'Auth busy on {request.method} {request.url.path!r}: {exc}')
            return render_error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                'The server is busy. Please try again shortly.',
                headers={'Retry-After': str(retry_after_seconds())},
            )
        except PublicKeyUnavailableError as exc:
            # KMS is down: the token may be valid, so 503 (retry), never 401,
            # which clients treat as "logged out".
            logger.error(f'Token key unavailable: {exc}')
            return render_error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                'Authentication is temporarily unavailable. Please try again shortly.',
                headers={'Retry-After': str(retry_after_seconds())},
            )
        except jwt.ExpiredSignatureError as exc:
            logger.warning(f'ExpiredSignatureError in require_auth middleware: {exc}')
            return render_error(status.HTTP_401_UNAUTHORIZED, TOKEN_EXPIRED)
        except jwt.InvalidTokenError as exc:
            logger.warning(
                f'Invalid token in require_auth middleware: {type(exc).__name__}'
            )
            return render_error(status.HTTP_401_UNAUTHORIZED, 'Invalid token')
