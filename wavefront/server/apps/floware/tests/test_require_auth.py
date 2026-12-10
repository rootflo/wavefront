"""Unit tests for RequireAuthMiddleware helpers and auth validators."""

import hashlib
import hmac
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response

from common_module.blocking_io import BlockingPoolBusyError
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.cache.cache_manager import CacheUnavailableError
from flo_cloud._types import FloCipher
from flo_testing import add_async_cache_methods, add_async_token_methods
from flo_utils.envelope import EnvelopeCipher

from floware.authorization import (
    RequireAuthMiddleware,
    is_request_hmac,
    matches_any_route,
    matches_dynamic_route,
    mtls_principal_prefixes,
    validate_hmac_signature,
    validate_mtls_auth,
    validate_passthrough_auth,
)
from authz_module import AuthenticationError
from user_management_module.authorization.hmac_secrets import find_hmac_secret
from user_management_module.authorization.session import validate_session_token
from user_management_module.constants.auth import RootfloHeaders, SERVICE_AUTH_ROLE_ID


class FakeKms(FloCipher):
    def encrypt(self, plaintext):
        data = plaintext.encode() if isinstance(plaintext, str) else plaintext
        return b'kms:' + bytes(reversed(data))

    def decrypt(self, ciphertext):
        return bytes(reversed(ciphertext[4:]))

    def encrypt_for_storage(self, plaintext):
        raise NotImplementedError

    def decrypt_from_storage(self, stored):
        raise NotImplementedError


def _cipher(enabled: bool) -> SecretCipher:
    return SecretCipher(
        enabled=enabled, envelope_factory=lambda: EnvelopeCipher(FakeKms())
    )


def _lookup(repo, cipher: SecretCipher):
    """The auth_secrets lookup over this repository and cipher."""

    async def find(client_key):
        return await find_hmac_secret(
            client_key, auth_secrets_repository=repo, secret_cipher=cipher
        )

    return find


def _signed_hmac_request(secret: str):
    ts = str(int(time.time()))
    nonce = 'n' * 32
    signature = hmac.new(
        secret.encode(), f'{nonce}:{ts}'.encode(), hashlib.sha256
    ).hexdigest()
    request = MagicMock()
    request.headers = Headers(
        {
            RootfloHeaders.CLIENT_KEY: 'client',
            RootfloHeaders.SIGNATURE: signature,
            RootfloHeaders.TIMESTAMP: ts,
            RootfloHeaders.NONCE: nonce,
        }
    )
    request.state = SimpleNamespace(request_id='r1')
    return request


def test_matches_dynamic_route_success():
    assert matches_dynamic_route(
        '/floware/v1/triggers/abc/xyz/invoke',
        '/floware/v1/triggers/{trigger_id}/{agentic_id}/invoke',
    )


def test_matches_dynamic_route_rejects_extra_segments():
    assert not matches_dynamic_route(
        '/floware/v1/triggers/abc/xyz/extra/invoke',
        '/floware/v1/triggers/{trigger_id}/{agentic_id}/invoke',
    )


def test_matches_any_route_exact_and_dynamic():
    routes = ['/floware/v1/image/analyse', '/floware/v1/triggers/{t}/{a}/invoke']
    assert matches_any_route('/floware/v1/image/analyse', routes)
    assert matches_any_route('/floware/v1/triggers/t1/a1/invoke', routes)
    assert not matches_any_route('/floware/v1/users', routes)


def test_is_request_hmac_true_when_any_hmac_header_present():
    assert is_request_hmac(Headers({RootfloHeaders.CLIENT_KEY: 'k'}))
    assert is_request_hmac(Headers({RootfloHeaders.SIGNATURE: 's'}))
    assert not is_request_hmac(Headers({'Authorization': 'Bearer x'}))


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True], ids=['flag_off', 'flag_on'])
async def test_validate_hmac_signature_accepts_valid_header_nonce(enabled):
    secret = 'super-secret'
    cipher = _cipher(enabled)
    stored = cipher.protect(secret)
    assert SecretCipher.is_encrypted(stored) is enabled

    repo = AsyncMock()
    repo.find_one = AsyncMock(return_value=SimpleNamespace(client_secret=stored))

    assert (
        await validate_hmac_signature(
            _signed_hmac_request(secret), _lookup(repo, cipher)
        )
        is True
    )


@pytest.mark.asyncio
async def test_validate_hmac_signature_rejects_stored_form_of_the_other_mode():
    secret = 'super-secret'
    repo = AsyncMock()

    # Encrypted secret while encryption is off
    repo.find_one = AsyncMock(
        return_value=SimpleNamespace(client_secret=_cipher(True).protect(secret))
    )
    assert (
        await validate_hmac_signature(
            _signed_hmac_request(secret), _lookup(repo, _cipher(False))
        )
        is False
    )

    # Plaintext secret while encryption is on
    repo.find_one = AsyncMock(return_value=SimpleNamespace(client_secret=secret))
    assert (
        await validate_hmac_signature(
            _signed_hmac_request(secret), _lookup(repo, _cipher(True))
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_hmac_signature_rejects_stale_timestamp():
    request = MagicMock()
    request.headers = Headers(
        {
            RootfloHeaders.CLIENT_KEY: 'client',
            RootfloHeaders.SIGNATURE: 'sig',
            RootfloHeaders.TIMESTAMP: str(int(time.time()) - 1000),
            RootfloHeaders.NONCE: 'n' * 32,
        }
    )
    request.state = SimpleNamespace(request_id='r1')
    repo = AsyncMock()

    assert (
        await validate_hmac_signature(request, _lookup(repo, _cipher(False))) is False
    )
    repo.find_one.assert_not_called()


@pytest.mark.asyncio
async def test_validate_hmac_signature_rejects_missing_headers():
    request = MagicMock()
    request.headers = Headers({})
    request.state = SimpleNamespace(request_id='r1')
    assert (
        await validate_hmac_signature(request, _lookup(AsyncMock(), _cipher(False)))
        is False
    )


@pytest.mark.asyncio
async def test_validate_hmac_signature_does_not_log_an_unknown_client_key(caplog):
    client_key = 'abcd-unknown-client-key-value'
    request = MagicMock()
    request.headers = Headers(
        {
            RootfloHeaders.CLIENT_KEY: client_key,
            RootfloHeaders.SIGNATURE: 'sig',
            RootfloHeaders.TIMESTAMP: str(int(time.time())),
            RootfloHeaders.NONCE: 'n' * 32,
        }
    )
    request.state = SimpleNamespace(request_id='r1')
    repo = AsyncMock()
    repo.find_one = AsyncMock(return_value=None)

    with caplog.at_level(logging.DEBUG):
        assert (
            await validate_hmac_signature(request, _lookup(repo, _cipher(False)))
            is False
        )

    assert client_key not in caplog.text
    assert f'abcd... ({len(client_key)} chars)' in caplog.text


CLIENT_APPS_PREFIXES = mtls_principal_prefixes(['client-applications'])


def test_validate_mtls_auth_accepts_allowed_spiffe():
    request = MagicMock()
    request.headers = Headers(
        {
            'X-Forwarded-Client-Cert': (
                'URI=spiffe://cluster.local/ns/client-applications/sa/app'
            )
        }
    )
    request.state = SimpleNamespace()

    principal = validate_mtls_auth(request, CLIENT_APPS_PREFIXES)
    assert principal is not None
    assert principal.is_service
    assert principal.role_id == SERVICE_AUTH_ROLE_ID
    assert principal.attributes['spiffe_id'].endswith('/sa/app')


def test_validate_mtls_auth_rejects_disallowed_namespace():
    request = MagicMock()
    request.headers = Headers(
        {'X-Forwarded-Client-Cert': 'URI=spiffe://cluster.local/ns/evil/sa/app'}
    )
    request.state = SimpleNamespace()

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


def _passthrough_request(header_value):
    request = MagicMock()
    request.headers = Headers({RootfloHeaders.PASSTHROUGH: header_value})
    request.state = SimpleNamespace()
    return request


@pytest.mark.parametrize('header_value', ['shared-secret', 'wrong-guess'])
def test_validate_passthrough_auth_does_not_log_the_header_value(caplog, header_value):
    with caplog.at_level(logging.DEBUG):
        try:
            validate_passthrough_auth(
                _passthrough_request(header_value), 'shared-secret'
            )
        except AuthenticationError:
            pass  # the wrong guess is rejected; only the log matters here

    assert header_value not in caplog.text
    assert 'PASSTHROUGH header present: True' in caplog.text


def test_validate_passthrough_auth_success():
    principal = validate_passthrough_auth(
        _passthrough_request('shared-secret'), 'shared-secret'
    )

    assert principal.is_service
    assert principal.user_id == 'passthrough'
    assert principal.role_id == SERVICE_AUTH_ROLE_ID


def test_validate_passthrough_auth_mismatch():
    with pytest.raises(AuthenticationError) as exc:
        validate_passthrough_auth(_passthrough_request('wrong'), 'shared-secret')

    assert exc.value.status_code == 401


@pytest.mark.parametrize('secret', [None, ''])
def test_validate_passthrough_auth_unconfigured(secret):
    with pytest.raises(AuthenticationError) as exc:
        validate_passthrough_auth(_passthrough_request('anything'), secret)

    assert exc.value.status_code == 500


_MTLS_NAMESPACES = ('client-applications', 'gpu-processing')


class TestRequireAuthMiddlewareConfig:
    """Auth settings are constructor arguments, not module or environment state."""

    def test_defaults_are_production_safe(self):
        middleware = RequireAuthMiddleware(
            app=MagicMock(), mtls_allowed_namespaces=_MTLS_NAMESPACES
        )

        assert middleware.app_env == 'production'
        assert middleware.passthrough_secret is None
        assert middleware.required_hmac_apis == ['/floware/v1/image/analyse']
        assert middleware.mtls_allowed_principal_prefixes == mtls_principal_prefixes(
            _MTLS_NAMESPACES
        )

    def test_configured_routes_extend_the_builtin_hmac_route(self):
        middleware = RequireAuthMiddleware(
            app=MagicMock(),
            hmac_routes=['/floware/v1/webhooks/{id}'],
            mtls_allowed_namespaces=_MTLS_NAMESPACES,
        )

        assert middleware.required_hmac_apis == [
            '/floware/v1/image/analyse',
            '/floware/v1/webhooks/{id}',
        ]

    def test_namespaces_become_spiffe_prefixes(self):
        middleware = RequireAuthMiddleware(
            app=MagicMock(), mtls_allowed_namespaces=['team-a']
        )

        assert middleware.mtls_allowed_principal_prefixes == (
            'spiffe://cluster.local/ns/team-a/',
        )

    def test_instances_do_not_share_settings(self):
        local = RequireAuthMiddleware(
            app=MagicMock(),
            app_env='dev',
            passthrough_secret='abc',
            mtls_allowed_namespaces=_MTLS_NAMESPACES,
        )
        prod = RequireAuthMiddleware(
            app=MagicMock(), mtls_allowed_namespaces=_MTLS_NAMESPACES
        )

        assert (local.app_env, local.passthrough_secret) == ('dev', 'abc')
        assert (prod.app_env, prod.passthrough_secret) == ('production', None)


def _xfcc_request(xfcc: str):
    request = MagicMock()
    request.headers = Headers({'X-Forwarded-Client-Cert': xfcc})
    request.state = SimpleNamespace()
    return request


def test_validate_mtls_auth_uses_the_last_xfcc_entry():
    # The first entry came in as a request header; the sidecar appended the last
    request = _xfcc_request(
        'By=spiffe://cluster.local/ns/floware/sa/floware;'
        'URI=spiffe://cluster.local/ns/evil/sa/forged,'
        'By=spiffe://cluster.local/ns/floware/sa/floware;Hash=abc;'
        'URI=spiffe://cluster.local/ns/client-applications/sa/call-processing'
    )

    principal = validate_mtls_auth(request, CLIENT_APPS_PREFIXES)
    assert principal is not None
    assert principal.user_id == 'service'
    assert principal.attributes['spiffe_id'].endswith('/sa/call-processing')


def test_validate_mtls_auth_ignores_a_spoofed_first_xfcc_entry():
    request = _xfcc_request(
        'URI=spiffe://cluster.local/ns/client-applications/sa/forged,'
        'By=spiffe://cluster.local/ns/floware/sa/floware;'
        'URI=spiffe://cluster.local/ns/evil/sa/real'
    )

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


def test_validate_mtls_auth_rejects_a_bare_spiffe_header():
    # The sidecar always appends a key=value element; a bare ID is not one.
    request = _xfcc_request('spiffe://cluster.local/ns/client-applications/sa/app')

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


def test_validate_mtls_auth_ignores_a_forged_entry_when_the_last_has_no_uri():
    # The forged identity is the only URI in the header, but it is not in the
    # sidecar's (last) element, so it must not be taken as the caller.
    request = _xfcc_request(
        'URI=spiffe://cluster.local/ns/client-applications/sa/forged,'
        'By=spiffe://cluster.local/ns/floware/sa/floware;Hash=abc'
    )

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


def test_validate_mtls_auth_ignores_a_uri_inside_a_quoted_subject():
    request = _xfcc_request(
        'By=spiffe://cluster.local/ns/floware/sa/floware;'
        'Subject="CN=x,URI=spiffe://cluster.local/ns/client-applications/sa/forged"'
    )

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


@pytest.mark.parametrize(
    'principal',
    [
        'spiffe://cluster.local/ns/client-applications-evil/sa/app',
        'spiffe://cluster.local/ns/client-applications',
    ],
)
def test_validate_mtls_auth_requires_a_namespace_boundary(principal):
    request = _xfcc_request(f'URI={principal}')

    assert validate_mtls_auth(request, CLIENT_APPS_PREFIXES) is None


# ---- secret access ----------------------------------------------------------

_SERVICE_XFCC = 'URI=spiffe://cluster.local/ns/client-applications/sa/app'


def _http_request(path: str = '/floware/v1/llm-inference-configs/x', headers=None):
    return Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': path,
            'query_string': b'',
            'headers': [
                (key.lower().encode(), value.encode())
                for key, value in (headers or {}).items()
            ],
        }
    )


def _jwt_deps():
    token_service = add_async_token_methods(MagicMock())
    token_service.decode_token.return_value = {
        'session_id': 's1',
        'user_id': 'u1',
        'role_id': 'r1',
    }
    cache_manager = add_async_cache_methods(MagicMock())
    cache_manager.get_str.return_value = '{"user_id": "u1"}'
    return {'token_service': token_service, 'cache_manager': cache_manager}


def _middleware(
    app_env='production',
    passthrough_secret=None,
    *,
    token_service=None,
    session_repository=None,
    cache_manager=None,
    auth_secrets_repository=None,
    secret_cipher=None,
):
    """A middleware whose authenticator uses these dependencies, not the containers."""
    middleware = RequireAuthMiddleware(
        app=MagicMock(),
        app_env=app_env,
        passthrough_secret=passthrough_secret,
        mtls_allowed_namespaces=_MTLS_NAMESPACES,
    )
    session_deps = {
        'token_service': token_service or add_async_token_methods(MagicMock()),
        'session_repository': session_repository or AsyncMock(),
        'cache_manager': cache_manager or add_async_cache_methods(MagicMock()),
    }

    async def validate_session(request, token):
        return await validate_session_token(request, token, **session_deps)

    middleware.authenticator.validate_session_token = validate_session
    middleware.authenticator.find_hmac_secret = _lookup(
        auth_secrets_repository or AsyncMock(), secret_cipher or _cipher(False)
    )
    return middleware


async def _secret_access_after_dispatch(middleware, request):
    """Run the middleware and return request.state.secret_access as the route sees it,
    or None when the request never reaches the route."""
    seen = {}

    async def call_next(req):
        seen['secret_access'] = req.state.secret_access
        return Response('ok')

    await middleware.dispatch(request, call_next)
    return seen.get('secret_access')


@pytest.mark.asyncio
async def test_secret_access_granted_to_a_valid_mtls_caller():
    request = _http_request(headers={'X-Forwarded-Client-Cert': _SERVICE_XFCC})

    assert await _secret_access_after_dispatch(_middleware(), request) is True
    assert request.state.principal.user_id == 'service'


@pytest.mark.asyncio
async def test_secret_access_not_granted_to_a_rejected_mtls_caller():
    request = _http_request(
        headers={
            'X-Forwarded-Client-Cert': (
                'URI=spiffe://cluster.local/ns/client-applications-evil/sa/app'
            )
        }
    )

    assert await _secret_access_after_dispatch(_middleware(), request) is None
    assert request.state.secret_access is False


@pytest.mark.asyncio
async def test_secret_access_granted_to_passthrough_outside_production():
    request = _http_request(headers={RootfloHeaders.PASSTHROUGH: 'shared-secret'})

    assert (
        await _secret_access_after_dispatch(
            _middleware(app_env='dev', passthrough_secret='shared-secret'), request
        )
        is True
    )


@pytest.mark.asyncio
async def test_secret_access_denied_to_passthrough_in_production():
    # The passthrough header is ignored in production; the caller gets in on its
    # JWT, which never grants secret access.
    request = _http_request(
        headers={
            RootfloHeaders.PASSTHROUGH: 'shared-secret',
            'Authorization': 'Bearer token',
        }
    )

    assert (
        await _secret_access_after_dispatch(
            _middleware(passthrough_secret='shared-secret', **_jwt_deps()), request
        )
        is False
    )
    assert request.state.principal.user_id == 'u1'


@pytest.mark.asyncio
async def test_secret_access_denied_to_jwt_callers():
    request = _http_request(headers={'Authorization': 'Bearer token'})

    assert (
        await _secret_access_after_dispatch(_middleware(**_jwt_deps()), request)
        is False
    )


@pytest.mark.asyncio
async def test_secret_access_denied_to_jwt_callers_presenting_xfcc():
    # A token takes the JWT path even when an XFCC header is present
    request = _http_request(
        headers={
            'Authorization': 'Bearer token',
            'X-Forwarded-Client-Cert': _SERVICE_XFCC,
        }
    )

    assert (
        await _secret_access_after_dispatch(_middleware(**_jwt_deps()), request)
        is False
    )


@pytest.mark.asyncio
async def test_secret_access_denied_to_hmac_callers():
    secret = 'super-secret'
    signed = _signed_hmac_request(secret)
    request = _http_request(
        path='/floware/v1/image/analyse', headers=dict(signed.headers)
    )
    repo = AsyncMock()
    repo.find_one = AsyncMock(return_value=SimpleNamespace(client_secret=secret))

    assert (
        await _secret_access_after_dispatch(
            _middleware(auth_secrets_repository=repo), request
        )
        is False
    )
    assert request.state.principal.user_id == 'hmac-service'


# ---- session cache: async, with a database fallback --------------------------


def _db_session(user_id='u1'):
    return SimpleNamespace(id='s1', user_id=user_id, device_info='test-agent')


@pytest.mark.asyncio
async def test_session_cache_hit_skips_the_database():
    deps = _jwt_deps()
    session_repository = AsyncMock()
    request = _http_request(headers={'Authorization': 'Bearer token'})

    await _secret_access_after_dispatch(
        _middleware(session_repository=session_repository, **deps), request
    )

    assert request.state.principal.user_id == 'u1'
    deps['cache_manager'].read_through.assert_awaited_once()
    session_repository.find_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_session_cache_outage_falls_back_to_the_database():
    """Redis down must not fail auth: the database is the source of truth."""
    deps = _jwt_deps()
    deps['cache_manager'].get_str.side_effect = CacheUnavailableError('down')
    session_repository = AsyncMock()
    session_repository.find_one.return_value = _db_session()
    request = _http_request(headers={'Authorization': 'Bearer token'})

    secret_access = await _secret_access_after_dispatch(
        _middleware(session_repository=session_repository, **deps), request
    )

    assert secret_access is False  # reached the route
    assert request.state.principal.user_id == 'u1'
    session_repository.find_one.assert_awaited_once_with(id='s1')
    deps['cache_manager'].add.assert_not_called()  # no fill while Redis is down


@pytest.mark.asyncio
async def test_cache_miss_loads_from_the_database_and_fills():
    deps = _jwt_deps()
    deps['cache_manager'].get_str.return_value = None
    session_repository = AsyncMock()
    session_repository.find_one.return_value = _db_session()
    request = _http_request(headers={'Authorization': 'Bearer token'})

    secret_access = await _secret_access_after_dispatch(
        _middleware(session_repository=session_repository, **deps), request
    )

    assert secret_access is False
    deps['cache_manager'].add.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('redis_down', [False, True])
async def test_session_of_another_user_is_rejected(redis_down):
    """Ownership is checked on every path, including the database fallback."""
    deps = _jwt_deps()
    if redis_down:
        deps['cache_manager'].get_str.side_effect = CacheUnavailableError('down')
    else:
        deps['cache_manager'].get_str.return_value = None
    session_repository = AsyncMock()
    session_repository.find_one.return_value = _db_session(user_id='u2')
    request = _http_request(headers={'Authorization': 'Bearer token'})

    secret_access = await _secret_access_after_dispatch(
        _middleware(session_repository=session_repository, **deps), request
    )

    assert secret_access is None  # rejected: never reached the route


@pytest.mark.asyncio
async def test_unknown_session_is_rejected():
    deps = _jwt_deps()
    deps['cache_manager'].get_str.return_value = None
    session_repository = AsyncMock()
    session_repository.find_one.return_value = None
    request = _http_request(headers={'Authorization': 'Bearer token'})

    secret_access = await _secret_access_after_dispatch(
        _middleware(session_repository=session_repository, **deps), request
    )

    assert secret_access is None


async def _must_not_reach_the_route(_req):
    raise AssertionError('must not reach the route')


@pytest.mark.asyncio
async def test_busy_kms_pool_answers_503(monkeypatch):
    # Retry-After comes from the configured queue wait, not from the exception.
    monkeypatch.setattr(
        'floware.authorization.middleware.retry_after_seconds',
        lambda: 10,
    )
    deps = _jwt_deps()
    deps['token_service'].decode_token_async = AsyncMock(
        side_effect=BlockingPoolBusyError('kms', 10)
    )
    request = _http_request(headers={'Authorization': 'Bearer token'})

    response = await _middleware(**deps).dispatch(request, _must_not_reach_the_route)

    assert response.status_code == 503
    assert response.headers['Retry-After'] == '10'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'error',
    [
        jwt.DecodeError('Not enough segments'),
        jwt.InvalidAlgorithmError('The specified alg value is not allowed'),
        jwt.InvalidIssuerError('Invalid issuer'),
        jwt.InvalidAudienceError('Invalid audience'),
    ],
    ids=['malformed', 'bad-alg', 'bad-issuer', 'bad-audience'],
)
async def test_invalid_token_answers_401_not_500(error):
    """Junk from an unauthenticated caller is their mistake: 401, never 500."""
    deps = _jwt_deps()
    deps['token_service'].decode_token_async = AsyncMock(side_effect=error)
    request = _http_request(headers={'Authorization': 'Bearer junk'})

    response = await _middleware(**deps).dispatch(request, _must_not_reach_the_route)

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_unreachable_kms_answers_503_not_401():
    """A KMS outage must not look like a logout: the token may be valid."""
    from common_module.security.public_key_cache import PublicKeyUnavailableError

    deps = _jwt_deps()
    deps['token_service'].decode_token_async = AsyncMock(
        side_effect=PublicKeyUnavailableError('KMS down')
    )
    request = _http_request(headers={'Authorization': 'Bearer token'})

    response = await _middleware(**deps).dispatch(request, _must_not_reach_the_route)

    assert response.status_code == 503
    assert 'Retry-After' in response.headers


# -- log levels and content -----------------------------------------------------


def test_rejected_passthrough_is_a_warning_not_an_error(caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AuthenticationError):
            validate_passthrough_auth(_passthrough_request('wrong'), 'shared-secret')

    rejected = [
        r for r in caplog.records if 'Invalid passthrough secret' in r.getMessage()
    ]
    assert rejected and all(r.levelno == logging.WARNING for r in rejected)


def test_unusable_xfcc_header_is_not_logged(caplog):
    xfcc = 'Hash=abc;Subject="CN=private-client";URI=not-a-spiffe-id'
    with caplog.at_level(logging.DEBUG):
        assert validate_mtls_auth(_xfcc_request(xfcc), CLIENT_APPS_PREFIXES) is None

    assert 'private-client' not in caplog.text
    assert f'({len(xfcc)} chars)' in caplog.text
