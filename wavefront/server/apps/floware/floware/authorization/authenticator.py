"""Floware's authenticator: which credentials it accepts, and in what order.

1. passthrough secret (outside production only)
2. mTLS client certificate (SPIFFE ID), when no token or HMAC headers are sent
3. HMAC signature, on the HMAC routes, when no Authorization header is sent
4. a session token

The credential checks themselves are ``authz_module.authn``'s; the session
token and the HMAC client secrets are ``user_management_module``'s data.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence

from authz_module import AuthenticationError, Principal
from authz_module.authn import (
    XFCC_HEADER,
    bearer_token,
    grant_secret_access,
    hmac_signature_matches,
    hmac_timestamp_is_fresh,
    passthrough_matches,
    peer_spiffe_id,
    revoke_secret_access,
    spiffe_namespace_prefixes,
)
from authz_module.principal import service_principal
from common_module.log.logger import logger
from common_module.middleware.request_id_middleware import get_current_request_id
from fastapi import status
from starlette.datastructures import Headers
from starlette.requests import Request
from user_management_module.authorization.hmac_secrets import find_hmac_secret
from user_management_module.authorization.session import validate_session_token
from user_management_module.constants.auth import SERVICE_AUTH_ROLE_ID, RootfloHeaders

# Always HMAC-authenticated, on top of any routes the app configures.
BASE_HMAC_APIS = ('/floware/v1/image/analyse',)

HmacSecretLookup = Callable[[str], Awaitable[str | None]]
SessionValidator = Callable[[Request, str], Awaitable[Principal]]


def _request_id(request: Request) -> str:
    return getattr(request.state, 'request_id', get_current_request_id())


def mtls_principal_prefixes(namespaces: Sequence[str]) -> tuple[str, ...]:
    """SPIFFE ID prefixes a caller in one of ``namespaces`` presents."""
    return spiffe_namespace_prefixes(namespaces)


def matches_dynamic_route(path: str, route_pattern: str) -> bool:
    """Whether ``path`` matches a pattern with ``{param}`` placeholders.

    A placeholder matches exactly one path segment.
    """
    regex_pattern = re.sub(r'\{[^}]+\}', 'PLACEHOLDER', route_pattern)
    regex_pattern = re.escape(regex_pattern)
    regex_pattern = regex_pattern.replace('PLACEHOLDER', r'[^/]+')
    return bool(re.match(f'^{regex_pattern}$', path))


def matches_any_route(path: str, route_patterns: Sequence[str]) -> bool:
    """Check if a path matches any route in the list (supports {param} placeholders)."""
    return any(
        path == pattern if '{' not in pattern else matches_dynamic_route(path, pattern)
        for pattern in route_patterns
    )


def is_request_hmac(headers: Headers) -> bool:
    """Check whether a request is attempting HMAC authentication.

    Any of the HMAC headers counts: a caller that sends a signature but omits the
    timestamp is still attempting HMAC, and should get the HMAC error rather than
    falling through to another auth path.
    """
    return any(
        headers.get(header)
        for header in (
            RootfloHeaders.SIGNATURE,
            RootfloHeaders.CLIENT_KEY,
            RootfloHeaders.TIMESTAMP,
        )
    )


def passthrough_principal() -> Principal:
    return service_principal(
        'passthrough', role_id=SERVICE_AUTH_ROLE_ID, session_id='passthrough-token'
    )


def mtls_principal(spiffe_id: str) -> Principal:
    return service_principal(
        'service',
        role_id=SERVICE_AUTH_ROLE_ID,
        session_id='service-token',
        attributes={'spiffe_id': spiffe_id},
    )


def hmac_principal(client_key: str | None) -> Principal:
    return service_principal(
        'hmac-service',
        role_id=SERVICE_AUTH_ROLE_ID,
        session_id='hmac-token',
        attributes={'client_key': client_key} if client_key else None,
    )


def validate_passthrough_auth(
    request: Request, passthrough_secret: str | None
) -> Principal:
    """The service principal for a valid passthrough secret.

    Raises ``AuthenticationError``: 500 when no secret is configured, 401 when
    the header does not match it.
    """
    passthrough = request.headers.get(RootfloHeaders.PASSTHROUGH)
    # Never log the value: the header carries the shared secret.
    logger.info(f'PASSTHROUGH header present: {passthrough is not None}')

    if not passthrough_secret:
        logger.error(
            f'passthrough secret is not configured [Request ID: {_request_id(request)}]'
        )
        raise AuthenticationError(
            'passthrough is not configured', status.HTTP_500_INTERNAL_SERVER_ERROR
        )

    if not passthrough_matches(passthrough, passthrough_secret):
        logger.warning(
            f'Invalid passthrough secret provided [Request ID: {_request_id(request)}]'
        )
        raise AuthenticationError('Invalid passthrough secret')

    return passthrough_principal()


def validate_mtls_auth(
    request: Request, allowed_principal_prefixes: tuple[str, ...]
) -> Principal | None:
    """The service principal for an allowed SPIFFE ID in X-Forwarded-Client-Cert.

    Only the peer the sidecar appended (the header's last element) counts; see
    ``authz_module.authn.mtls``.
    """
    xfcc = request.headers.get(XFCC_HEADER)
    if not xfcc:
        return None

    spiffe_id = peer_spiffe_id(xfcc)
    if spiffe_id is None:
        # Not the raw header: it carries the client certificate's identity.
        logger.warning(
            f'mTLS header present but no valid principal found '
            f'({len(xfcc)} chars) [Request ID: {_request_id(request)}]'
        )
        return None

    if not spiffe_id.startswith(allowed_principal_prefixes):
        logger.warning(f'Invalid mTLS authentication. Principal: {spiffe_id}')
        return None

    logger.info(
        f'Valid mTLS authentication. Principal: {spiffe_id} '
        f'[Request ID: {_request_id(request)}]'
    )
    return mtls_principal(spiffe_id)


async def validate_hmac_signature(
    request: Request, find_secret: HmacSecretLookup
) -> bool:
    """Validate HMAC signature from request headers.

    ``find_secret(client_key)`` returns the client's plaintext secret, or None
    for an unknown key.
    """
    try:
        client_key = request.headers.get(RootfloHeaders.CLIENT_KEY)
        signature = request.headers.get(RootfloHeaders.SIGNATURE)
        timestamp = request.headers.get(RootfloHeaders.TIMESTAMP)

        if not all([client_key, signature, timestamp]):
            logger.warning(
                f'Missing HMAC headers: client_key={bool(client_key)}, '
                f'signature={bool(signature)}, timestamp={bool(timestamp)} '
                f'[Request ID: {_request_id(request)}]'
            )
            return False

        # Validate timestamp to prevent replay attacks (5 minute window)
        try:
            if not hmac_timestamp_is_fresh(timestamp):
                logger.warning(
                    f'Request timestamp too old or in future: {timestamp} '
                    f'[Request ID: {_request_id(request)}]'
                )
                return False
        except ValueError:
            logger.warning(
                f'Invalid timestamp format: {timestamp} '
                f'[Request ID: {_request_id(request)}]'
            )
            return False

        client_secret = await find_secret(client_key)
        if client_secret is None:
            logger.warning(
                # A prefix is enough to tell which client is misconfigured.
                f'Invalid client_key: {(client_key or "")[:4]}... '
                f'({len(client_key or "")} chars) [Request ID: {_request_id(request)}]'
            )
            return False

        nonce = request.headers.get(RootfloHeaders.NONCE)
        if not nonce:
            body = await request.body()
            try:
                parsed_body = json.loads(body.decode('utf-8'))
                nonce = parsed_body.get('nonce')
                if not nonce:
                    logger.warning(
                        "Missing 'nonce' field in request body "
                        f'[Request ID: {_request_id(request)}]'
                    )
                    return False
                if len(nonce) < 32:
                    logger.warning(
                        "Minimum 'nonce' length required is 32 "
                        f'[Request ID: {_request_id(request)}]'
                    )
                    return False
            except (json.JSONDecodeError, UnicodeDecodeError):
                logger.warning(
                    f'Invalid JSON in request body [Request ID: {_request_id(request)}]'
                )
                return False

        if not hmac_signature_matches(signature, client_secret, nonce, timestamp):
            logger.warning(
                f'Invalid HMAC signature [Request ID: {_request_id(request)}]'
            )
            return False

        logger.info(f'Valid HMAC signature [Request ID: {_request_id(request)}]')
        return True

    except Exception as e:
        logger.error(
            f'Error validating HMAC signature: {str(e)} '
            f'[Request ID: {_request_id(request)}]'
        )
        return False


class FlowareAuthenticator:
    def __init__(
        self,
        *,
        app_env: str = 'production',
        passthrough_secret: str | None = None,
        hmac_routes: Sequence[str] = (),
        mtls_allowed_namespaces: Sequence[str],
        find_hmac_secret: HmacSecretLookup = find_hmac_secret,
        validate_session_token: SessionValidator = validate_session_token,
    ):
        """
        Args:
            app_env: Passthrough auth is only honoured when this is not
                ``production``.
            passthrough_secret: Shared secret for passthrough auth (local use);
                optional.
            hmac_routes: Extra routes authenticated by HMAC signature.
            mtls_allowed_namespaces: Namespaces whose SPIFFE identities are
                accepted for mTLS auth.
            find_hmac_secret: Looks up an HMAC client's secret; the
                auth_secrets table by default.
            validate_session_token: Turns a session token into a principal;
                floware's sessions by default.
        """
        self.app_env = app_env
        self.passthrough_secret = passthrough_secret
        self.required_hmac_apis = [*BASE_HMAC_APIS, *hmac_routes]
        self.mtls_allowed_principal_prefixes = mtls_principal_prefixes(
            mtls_allowed_namespaces
        )
        self.find_hmac_secret = find_hmac_secret
        self.validate_session_token = validate_session_token

    async def authenticate(self, request: Request) -> Principal | None:
        # Whether the caller may receive plaintext secrets (?include_secrets=true).
        # Only internal service callers (mTLS, or passthrough outside production).
        revoke_secret_access(request)

        authorization = request.headers.get('Authorization')
        token = bearer_token(request.headers)

        if self.app_env != 'production' and request.headers.get(
            RootfloHeaders.PASSTHROUGH
        ):
            principal = validate_passthrough_auth(request, self.passthrough_secret)
            grant_secret_access(request)
            return principal

        # mTLS only when the caller presents neither a token nor HMAC headers.
        mtls_header = request.headers.get(XFCC_HEADER)
        if mtls_header and not token and not is_request_hmac(request.headers):
            logger.info('mTLS authentication attempt')
            principal = validate_mtls_auth(
                request, self.mtls_allowed_principal_prefixes
            )
            if principal is None:
                logger.warning(f'Invalid mTLS authentication for {request.url.path}')
                raise AuthenticationError(
                    'Invalid mTLS authentication', status.HTTP_403_FORBIDDEN
                )
            grant_secret_access(request)
            return principal

        if not authorization and matches_any_route(
            request.url.path, self.required_hmac_apis
        ):
            if not await validate_hmac_signature(request, self.find_hmac_secret):
                logger.warning(
                    f'HMAC validation failed for {request.url.path} '
                    f'[Request ID: {_request_id(request)}]'
                )
                raise AuthenticationError('Invalid HMAC signature')
            return hmac_principal(request.headers.get(RootfloHeaders.CLIENT_KEY))

        if not token:
            logger.warning(
                f'Token missing in request for {request.url.path} '
                f'[Request ID: {_request_id(request)}]'
            )
            return None

        return await self.validate_session_token(request, token)
