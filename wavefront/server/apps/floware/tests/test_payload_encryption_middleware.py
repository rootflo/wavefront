"""PayloadEncryptionMiddleware: sealed bodies are opened before auth and handlers."""

import hashlib
import hmac
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dependency_injector import providers
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from auth_module.auth_container import AuthContainer
from auth_module.services.payload_encryption_service import (
    PayloadEncryptionService,
    derive_key,
    seal_payload,
)
from common_module.common_container import CommonContainer
from common_module.middleware.request_id_middleware import RequestIdMiddleware
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.cache.cache_manager import CacheUnavailableError
from floware.middleware import payload_encryption as middleware_module
from floware.middleware import setup as middleware_setup
from floware.middleware.payload_encryption import PayloadEncryptionMiddleware
from floware.authorization import RequireAuthMiddleware, validate_hmac_signature
from user_management_module.constants.auth import RootfloHeaders

KEY_A = 'hmac_aaaaaaaaaaaaaaaa'
KEY_B = 'hmac_bbbbbbbbbbbbbbbb'
KEY_GONE = 'hmac_gggggggggggggggg'  # in a rule, but no longer in auth_secrets
SECRETS = {KEY_A: 'fake-secret-a', KEY_B: 'fake-secret-b'}

ORDER_PATH = '/floware/v1/orders/{order_id}'
RULES = [
    {'path': ORDER_PATH, 'action': 'allow', 'client_keys': [KEY_A, KEY_GONE]},
    {'path': '/floware/v1/orders/public', 'action': 'deny'},
    {'path': '/floware/v1/signed', 'action': 'allow', 'client_keys': [KEY_A]},
]


class MemoryCache:
    """Just enough of CacheManager for the replay check."""

    def __init__(self):
        self.keys = set()
        self.down = False

    async def aadd(self, key, value, expiry=3600, nx=False):
        if self.down:
            raise CacheUnavailableError('Redis SET failed: ConnectionError')
        if nx and key in self.keys:
            return False
        self.keys.add(key)
        return True


def _service(rules=RULES, cache=None):
    async def find_one(client_key):
        if client_key not in SECRETS:
            return None
        return SimpleNamespace(client_key=client_key, client_secret=SECRETS[client_key])

    auth_secrets_repository = MagicMock()
    auth_secrets_repository.find_one = AsyncMock(side_effect=find_one)
    config_repository = MagicMock()
    config_repository.find_one = AsyncMock(
        return_value=SimpleNamespace(value={'rules': rules})
    )
    return PayloadEncryptionService(
        auth_secrets_repository=auth_secrets_repository,
        config_repository=config_repository,
        cache_manager=cache or MemoryCache(),
        secret_cipher=SecretCipher(enabled=False),
    )


@pytest.fixture
def wire_service():
    """Wire the middleware module against containers serving ``service``."""
    auth = AuthContainer()
    common = CommonContainer()
    auth.wire(modules=[middleware_module])
    common.wire(modules=[middleware_module])

    def _wire(service):
        auth.payload_encryption_service.override(providers.Object(service))
        return service

    yield _wire

    auth.unwire()
    common.unwire()


def _echo_app(**middleware_kwargs) -> FastAPI:
    app = FastAPI()

    @app.post('/floware/v1/orders/{order_id}')
    async def echo(order_id: str, request: Request):
        return {
            'order_id': order_id,
            'body': await request.json(),
            'content_length': request.headers.get('content-length'),
        }

    @app.post('/floware/v1/plain')
    async def plain(request: Request):
        return {'body': await request.json()}

    app.add_middleware(PayloadEncryptionMiddleware, **middleware_kwargs)
    return app


@pytest.fixture
def client(wire_service):
    wire_service(_service())
    return TestClient(_echo_app())


def _sealed(
    body,
    *,
    path='/floware/v1/orders/42',
    aad_path=None,
    client_key=KEY_A,
    secret=None,
    timestamp=None,
    iv=None,
    method='POST',
):
    """Headers and JSON body for a sealed request, as a client would build them."""
    timestamp = str(int(time.time())) if timestamp is None else timestamp
    key = derive_key(secret or SECRETS.get(client_key, 'fake-unknown'), client_key)
    payload = seal_payload(
        key,
        json.dumps(body).encode(),
        method=method,
        path=aad_path or path,
        timestamp=timestamp,
        client_key=client_key,
        iv=iv or os.urandom(12),
    )
    headers = {
        RootfloHeaders.CLIENT_KEY: client_key,
        RootfloHeaders.TIMESTAMP: timestamp,
    }
    return path, headers, {'payload': payload}


def _post(client, path, headers, body):
    return client.post(path, headers=headers, json=body)


def test_round_trip_handler_sees_plaintext(client):
    plaintext = {'amount': 250, 'note': 'ünïcode'}
    path, headers, body = _sealed(plaintext)

    response = _post(client, path, headers, body)

    assert response.status_code == 200
    data = response.json()
    assert data['body'] == plaintext
    assert data['order_id'] == '42'
    assert int(data['content_length']) == len(json.dumps(plaintext).encode())


def test_wrong_secret_fails_decryption(client):
    path, headers, body = _sealed({'a': 1}, secret='not-the-secret')
    response = _post(client, path, headers, body)
    assert response.status_code == 400
    assert response.json()['meta']['error'] == 'Invalid encrypted payload'


def test_key_not_allowed_on_route_is_403(client):
    path, headers, body = _sealed({'a': 1}, client_key=KEY_B)
    assert _post(client, path, headers, body).status_code == 403


def test_unknown_key_is_403(client):
    path, headers, body = _sealed({'a': 1}, client_key=KEY_GONE)
    assert _post(client, path, headers, body).status_code == 403


def test_missing_key_header_is_400(client):
    path, headers, body = _sealed({'a': 1})
    del headers[RootfloHeaders.CLIENT_KEY]
    assert _post(client, path, headers, body).status_code == 400


def test_deny_overrides_allow(client):
    response = client.post('/floware/v1/orders/public', json={'a': 1})
    assert response.status_code == 200
    assert response.json()['body'] == {'a': 1}


def test_tampered_ciphertext_is_400(client):
    path, headers, body = _sealed({'a': 1})
    version, iv, ciphertext = body['payload'].split('.')
    flipped = ('B' if ciphertext[0] == 'A' else 'A') + ciphertext[1:]
    body = {'payload': f'{version}.{iv}.{flipped}'}
    assert _post(client, path, headers, body).status_code == 400


def test_sealed_for_another_path_is_400(client):
    path, headers, body = _sealed({'a': 1}, aad_path='/floware/v1/orders/43')
    assert _post(client, path, headers, body).status_code == 400


def test_sealed_for_another_method_is_400(client):
    path, headers, body = _sealed({'a': 1}, method='PUT')
    assert _post(client, path, headers, body).status_code == 400


def test_stale_timestamp_is_400(client):
    path, headers, body = _sealed({'a': 1}, timestamp=str(int(time.time()) - 301))
    assert _post(client, path, headers, body).status_code == 400


def test_non_numeric_timestamp_is_400(client):
    path, headers, body = _sealed({'a': 1}, timestamp='+1767225600')
    assert _post(client, path, headers, body).status_code == 400


def test_replay_is_409(client):
    path, headers, body = _sealed({'a': 1})
    assert _post(client, path, headers, body).status_code == 200
    response = _post(client, path, headers, body)
    assert response.status_code == 409


def test_replay_cache_down_fails_closed(wire_service):
    cache = MemoryCache()
    cache.down = True
    wire_service(_service(cache=cache))
    path, headers, body = _sealed({'a': 1})

    response = _post(TestClient(_echo_app()), path, headers, body)

    assert response.status_code == 503
    assert response.headers['Retry-After']


def test_non_json_content_type_is_400(client):
    path, headers, body = _sealed({'a': 1})
    response = client.post(
        path,
        headers={**headers, 'Content-Type': 'text/plain'},
        content=json.dumps(body),
    )
    assert response.status_code == 400


def test_extra_keys_in_body_is_400(client):
    path, headers, body = _sealed({'a': 1})
    assert _post(client, path, headers, {**body, 'nonce': 'x' * 32}).status_code == 400


def test_plaintext_on_encrypted_route_is_400(client):
    path, headers, _ = _sealed({'a': 1})
    response = _post(client, path, headers, {'a': 1})
    assert response.status_code == 400
    assert '"a"' not in response.text


def test_unmatched_route_is_untouched(client):
    response = client.post('/floware/v1/plain', json={'a': 1})
    assert response.status_code == 200
    assert response.json() == {'body': {'a': 1}}


def test_options_passes_through(client):
    # No route for OPTIONS: the app's 405, not the middleware's 400.
    assert client.options('/floware/v1/orders/42').status_code == 405


def test_body_over_the_limit_is_413(wire_service):
    wire_service(_service())
    path, headers, body = _sealed({'blob': 'x' * 2048})

    response = _post(TestClient(_echo_app(max_body_bytes=1024)), path, headers, body)

    assert response.status_code == 413


def test_invalid_stored_rules_fail_closed_except_the_settings_route(wire_service):
    wire_service(_service(rules=[{'path': 'no-slash', 'action': 'allow'}]))
    app = _echo_app()

    @app.get('/floware/v1/developer/payload-encryption')
    async def settings_route():
        return {'ok': True}

    client = TestClient(app)
    assert client.post('/floware/v1/plain', json={'a': 1}).status_code == 503
    assert client.get('/floware/v1/developer/payload-encryption').status_code == 200


class _HmacOnly(BaseHTTPMiddleware):
    """RequireAuth's HMAC check on its own, without the rest of its DI."""

    def __init__(self, app, repository):
        super().__init__(app)
        self.repository = repository

    async def dispatch(self, request, call_next):
        async def find_secret(client_key):
            row = await self.repository.find_one(client_key=client_key)
            if row is None:
                return None
            return await SecretCipher(enabled=False).areveal(row.client_secret)

        if not await validate_hmac_signature(request, find_secret):
            return JSONResponse(status_code=401, content={'error': 'hmac'})
        return await call_next(request)


def test_hmac_auth_reads_the_nonce_from_the_decrypted_body(wire_service):
    service = wire_service(_service())
    app = FastAPI()

    @app.post('/floware/v1/signed')
    async def signed(request: Request):
        return await request.json()

    app.add_middleware(_HmacOnly, repository=service.auth_secrets_repository)
    app.add_middleware(PayloadEncryptionMiddleware)

    nonce = 'n' * 32
    path, headers, body = _sealed({'nonce': nonce, 'x': 1}, path='/floware/v1/signed')
    headers[RootfloHeaders.SIGNATURE] = hmac.new(
        SECRETS[KEY_A].encode(),
        f'{nonce}:{headers[RootfloHeaders.TIMESTAMP]}'.encode(),
        hashlib.sha256,
    ).hexdigest()

    response = _post(TestClient(app), path, headers, body)

    assert response.status_code == 200
    assert response.json() == {'nonce': nonce, 'x': 1}


def test_runs_outside_require_auth_and_inside_request_id(monkeypatch):
    monkeypatch.setattr(middleware_setup, 'instrument_fastapi', lambda app: None)
    app = FastAPI()
    middleware_setup.add_middlewares(
        app,
        runtime=SimpleNamespace(
            app_env='test', passthrough_secret=None, allowed_origins=()
        ),
        hmac_routes=(),
        mtls_allowed_namespaces=(),
    )

    order = [entry.cls for entry in app.user_middleware]  # outermost first
    assert (
        order.index(RequestIdMiddleware)
        < order.index(PayloadEncryptionMiddleware)
        < order.index(RequireAuthMiddleware)
    )


def test_bodyless_methods_pass_through(wire_service):
    wire_service(_service())
    app = _echo_app()

    @app.get('/floware/v1/orders/{order_id}')
    async def read(order_id: str):
        return {'order_id': order_id}

    response = TestClient(app).get('/floware/v1/orders/42')
    assert response.status_code == 200
    assert response.json() == {'order_id': '42'}


async def test_last_rules_are_kept_when_the_database_fails():
    service = _service()
    loaded = await service.get_settings()
    service._settings.drop('payload_encryption')
    service.config_repository.find_one.side_effect = ConnectionError('db down')
    assert await service.get_settings() is loaded


async def test_database_failure_before_any_rules_loaded_raises():
    service = _service()
    service.config_repository.find_one.side_effect = ConnectionError('db down')
    with pytest.raises(ConnectionError):
        await service.get_settings()
