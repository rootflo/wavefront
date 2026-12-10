"""Floware session tokens: the JWT, then the session it names, which must be live.

What makes a session token valid is this module's data (the sessions table and
its cache), so the check lives here; the app decides when to ask for it.
"""

from __future__ import annotations

import json
from typing import Optional

import jwt
from auth_module.auth_container import AuthContainer
from auth_module.services.token_service import TokenService
from authz_module import AuthenticationError, Principal, PrincipalType
from common_module.log.logger import logger
from common_module.middleware.request_id_middleware import get_current_request_id
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.session import Session
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector.wiring import Provide, inject
from starlette.requests import HTTPConnection

from user_management_module.constants.cache import get_session_cache_key
from user_management_module.user_container import UserContainer

TOKEN_EXPIRED = 'Token has expired. Please log in again.'


def _request_id(conn: HTTPConnection) -> str:
    return getattr(conn.state, 'request_id', get_current_request_id())


@inject
async def validate_session_token(
    conn: HTTPConnection,
    token: str,
    token_service: TokenService = Provide[AuthContainer.token_service],
    session_repository: SQLAlchemyRepository[Session] = Provide[
        UserContainer.session_repository
    ],
    cache_manager: CacheManager = Provide[UserContainer.cache_manager],
) -> Principal:
    """The user principal for a session token whose session is still live.

    Raises ``AuthenticationError`` (401) for an expired or invalid token, and
    for a session that is gone or belongs to someone else.
    """
    try:
        decoded = await token_service.decode_token_async(token)
    except jwt.ExpiredSignatureError as exc:
        logger.warning(
            f'ExpiredSignatureError in require_auth middleware: {exc} '
            f'[Request ID: {_request_id(conn)}]'
        )
        raise AuthenticationError(TOKEN_EXPIRED)
    except jwt.InvalidTokenError as exc:
        # Malformed token, wrong algorithm, issuer or audience: the caller's
        # mistake, so 401 and a warning, never a 500.
        logger.warning(
            f'Invalid token in require_auth middleware: {type(exc).__name__} '
            f'[Request ID: {_request_id(conn)}]'
        )
        raise AuthenticationError('Invalid token')

    if 'session_id' not in decoded:
        logger.warning(
            f'Invalid token: missing session_id [Request ID: {_request_id(conn)}]'
        )
        raise AuthenticationError('Invalid token: session not found')

    # Session lookup through the generation-checked cache. A slow or
    # unreachable Redis falls back to the database (the source of truth)
    # instead of failing the request, and a fill that raced a logout or
    # revocation can never bring the session back.
    session_cache_key = get_session_cache_key(decoded['session_id'])

    async def load_session() -> Optional[str]:
        session = await session_repository.find_one(id=decoded['session_id'])
        if not session:
            return None
        return json.dumps(
            {
                'id': str(session.id),
                'user_id': str(session.user_id),
                'device_info': session.device_info,
            }
        )

    session_json = await cache_manager.read_through(
        session_cache_key, load_session, ttl=token_service.token_expiry
    )
    try:
        session_data = json.loads(session_json) if session_json else None
    except json.JSONDecodeError:
        session_data = None
    if not session_data or session_data.get('user_id') != decoded['user_id']:
        logger.warning(
            "Invalid session: not found or not this user's "
            f'[Request ID: {_request_id(conn)}]'
        )
        raise AuthenticationError('Invalid session')

    return Principal(
        # The token's own claim, unconverted: handlers have always received
        # whatever the token carried.
        id=decoded['user_id'],
        type=PrincipalType.USER,
        role_id=decoded['role_id'],
        session_id=decoded['session_id'],
    )


__all__ = ['TOKEN_EXPIRED', 'validate_session_token']
