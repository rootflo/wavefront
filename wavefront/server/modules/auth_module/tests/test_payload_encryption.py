"""Payload encryption: the envelope contract, the rules, and the admin routes."""

from datetime import datetime

import pytest
from dependency_injector import providers
from flo_testing import make_test_client
from pydantic import ValidationError

from auth_module.controllers.hmac_controller import hmac_router
from auth_module.services.payload_encryption_service import (
    Envelope,
    PayloadEncryptionError,
    PayloadEncryptionSettings,
    build_aad,
    derive_key,
    open_envelope,
    parse_envelope,
    seal_payload,
)
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.auth_secrets import AuthSecrets
from db_repo_module.models.config import Config

HMAC_CONTROLLER = 'auth_module.controllers.hmac_controller'

# The test vector published in documentation/wavefront/payload-encryption.mdx.
# If this test fails, the client contract changed: every integration breaks.
VECTOR = {
    'client_key': 'hmac_0123456789abcdef',
    'client_secret': 'FAKE-SECRET-FOR-DOCUMENTATION-ONLY',
    'method': 'POST',
    'path': '/floware/v1/orders/42',
    'timestamp': '1767225600',
    'iv': bytes(range(12)),
    'plaintext': b'{"order_id":"42","amount":250}',
    'key_hex': 'bc00d2b84a6cea84ecdf789184d3b4c308ba64c0dccf6bd3a19622e94315c460',
    'aad': b'v1:POST:/floware/v1/orders/42:1767225600:hmac_0123456789abcdef',
    'payload': (
        'v1.AAECAwQFBgcICQoL.'
        'GeWPzB8Hslb4gEtag4A6VcIOGkgwMgb_kq-5saeZIvbUWPIFYcLFGvhl1t6D4Q'
    ),
}


def test_documented_test_vector():
    key = derive_key(VECTOR['client_secret'], VECTOR['client_key'])
    assert key.hex() == VECTOR['key_hex']
    aad = build_aad(
        VECTOR['method'], VECTOR['path'], VECTOR['timestamp'], VECTOR['client_key']
    )
    assert aad == VECTOR['aad']
    payload = seal_payload(
        key,
        VECTOR['plaintext'],
        method=VECTOR['method'],
        path=VECTOR['path'],
        timestamp=VECTOR['timestamp'],
        client_key=VECTOR['client_key'],
        iv=VECTOR['iv'],
    )
    assert payload == VECTOR['payload']

    envelope = parse_envelope(f'{{"payload": "{payload}"}}'.encode())
    assert open_envelope(key, envelope, aad) == VECTOR['plaintext']


def test_envelope_accepts_padded_base64url():
    # 12 bytes encode without padding; a 31-byte ciphertext needs one '='.
    iv_part, ct_part = VECTOR['payload'].split('.')[1:]
    padded = f'v1.{iv_part}.{ct_part}='
    envelope = parse_envelope(f'{{"payload": "{padded}"}}'.encode())
    assert envelope == parse_envelope(f'{{"payload": "{VECTOR["payload"]}"}}'.encode())


@pytest.mark.parametrize(
    'body',
    [
        b'not json',
        b'[]',
        b'{"payload": 1}',
        b'{"payload": "v1.AAECAwQFBgcICQoL.GeWP", "extra": 1}',
        b'{"payload": "v2.AAECAwQFBgcICQoL.GeWPzB8Hslb4gEtag4A6VcIOGkgw"}',
        b'{"payload": "v1.AAECAwQFBgcICQoL"}',
        b'{"payload": "v1.AAEC.GeWPzB8Hslb4gEtag4A6VcIOGkgw"}',  # short iv
        b'{"payload": "v1.AAECAwQFBgcICQoL.GeWP"}',  # shorter than a tag
        b'{"payload": "v1.AAECAwQF+gcICQoL.GeWPzB8Hslb4gEtag4A6VcIOGkgw"}',
    ],
)
def test_malformed_envelopes_are_rejected(body):
    with pytest.raises(PayloadEncryptionError) as exc:
        parse_envelope(body)
    assert exc.value.status_code == 400


def test_plaintext_must_be_json():
    key = derive_key('s', 'k')
    aad = build_aad('POST', '/p', '1', 'k')
    sealed = seal_payload(
        key,
        b'not json',
        method='POST',
        path='/p',
        timestamp='1',
        client_key='k',
        iv=bytes(12),
    )
    iv_part, ct_part = sealed.split('.')[1:]
    envelope = parse_envelope(f'{{"payload": "v1.{iv_part}.{ct_part}"}}'.encode())
    with pytest.raises(PayloadEncryptionError, match='plaintext is not JSON'):
        open_envelope(key, envelope, aad)


def test_tampered_ciphertext_fails_the_tag():
    key = derive_key(VECTOR['client_secret'], VECTOR['client_key'])
    envelope = parse_envelope(f'{{"payload": "{VECTOR["payload"]}"}}'.encode())
    flipped = bytes([envelope.ciphertext[0] ^ 1]) + envelope.ciphertext[1:]
    with pytest.raises(PayloadEncryptionError, match='decryption failed'):
        open_envelope(key, Envelope(envelope.iv, flipped), VECTOR['aad'])


# ---- rules ----------------------------------------------------------------


def _settings(*rules):
    return PayloadEncryptionSettings.model_validate({'rules': list(rules)})


def test_allowed_keys_are_the_union_of_matching_allow_rules():
    settings = _settings(
        {'path': '/floware/v1/orders/{id}', 'action': 'allow', 'client_keys': ['a']},
        {'path': '/floware/v1/orders/42', 'action': 'allow', 'client_keys': ['b']},
    )
    assert settings.allowed_keys('/floware/v1/orders/42') == {'a', 'b'}
    assert settings.allowed_keys('/floware/v1/orders/7') == {'a'}
    assert settings.allowed_keys('/floware/v1/orders/7/items') is None
    assert settings.allowed_keys('/floware/v1/other') is None


def test_deny_wins_over_allow():
    settings = _settings(
        {'path': '/floware/v1/orders/{id}', 'action': 'allow', 'client_keys': ['a']},
        {'path': '/floware/v1/orders/public', 'action': 'deny'},
    )
    assert settings.allowed_keys('/floware/v1/orders/public') is None
    assert settings.allowed_keys('/floware/v1/orders/42') == {'a'}


@pytest.mark.parametrize(
    'rule',
    [
        {'path': '/x', 'action': 'allow', 'client_keys': []},
        {'path': '/x', 'action': 'allow'},
        {'path': '/x', 'action': 'deny', 'client_keys': ['a']},
        {'path': 'x', 'action': 'allow', 'client_keys': ['a']},
        {'path': '/x y', 'action': 'allow', 'client_keys': ['a']},
        {'path': '/x', 'action': 'encrypt', 'client_keys': ['a']},
        {'path': '/x', 'action': 'allow', 'client_keys': ['a'], 'extra': 1},
    ],
)
def test_invalid_rules_are_rejected(rule):
    with pytest.raises(ValidationError):
        _settings(rule)


# ---- admin routes (database) ---------------------------------------------


@pytest.fixture
def containers(core_containers):
    core_containers.auth.secret_cipher.override(
        providers.Object(SecretCipher(enabled=False))
    )
    packages = ['auth_module.controllers', 'user_management_module.authorization']
    core_containers.wire(core_containers.common, packages=packages)
    core_containers.wire(core_containers.auth, packages=packages)
    core_containers.wire(core_containers.user, packages=packages)
    return core_containers


@pytest.fixture
def client(containers):
    return make_test_client(hmac_router)


@pytest.fixture
def as_admin(patch_auth):
    patch_auth(HMAC_CONTROLLER)


@pytest.fixture
def as_non_admin(patch_auth):
    patch_auth(HMAC_CONTROLLER, is_admin=False)


async def _add_secret(test_session, client_key, client_secret='fake-secret'):
    async with test_session() as session:
        session.add(
            AuthSecrets(
                client_key=client_key,
                client_secret=client_secret,
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 1),
            )
        )
        await session.commit()


async def _set_rules(test_session, rules):
    async with test_session() as session:
        session.add(Config(key='payload_encryption', value={'rules': rules}))
        await session.commit()


async def test_list_secrets_never_returns_secrets(
    client, auth_headers, as_admin, test_session
):
    await _add_secret(test_session, 'hmac_a')
    await _add_secret(test_session, 'hmac_b')

    response = client.get('/floware/v1/developer/secrets', headers=auth_headers)

    assert response.status_code == 200
    listed = response.json()['data']['secrets']
    assert {row['client_key'] for row in listed} == {'hmac_a', 'hmac_b'}
    assert all(set(row) == {'id', 'client_key', 'created_at'} for row in listed)
    assert 'fake-secret' not in response.text


async def test_secret_routes_need_an_admin(client, auth_headers, as_non_admin):
    assert (
        client.get('/floware/v1/developer/secrets', headers=auth_headers).status_code
        == 403
    )
    assert (
        client.delete(
            '/floware/v1/developer/secrets/hmac_a', headers=auth_headers
        ).status_code
        == 403
    )
    assert (
        client.get(
            '/floware/v1/developer/payload-encryption', headers=auth_headers
        ).status_code
        == 403
    )
    response = client.put(
        '/floware/v1/developer/payload-encryption',
        headers=auth_headers,
        json={'rules': []},
    )
    assert response.status_code == 403


async def test_delete_unknown_secret_is_404(client, auth_headers, as_admin):
    response = client.delete(
        '/floware/v1/developer/secrets/hmac_missing', headers=auth_headers
    )
    assert response.status_code == 404


async def test_delete_secret_referenced_by_a_rule_is_409(
    client, auth_headers, as_admin, test_session, containers
):
    await _add_secret(test_session, 'hmac_a')
    await _set_rules(
        test_session,
        [
            {
                'path': '/floware/v1/orders/{id}',
                'action': 'allow',
                'client_keys': ['hmac_a'],
            }
        ],
    )

    response = client.delete(
        '/floware/v1/developer/secrets/hmac_a', headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()['data'] == {'paths': ['/floware/v1/orders/{id}']}
    remaining = await containers.auth.auth_secrets_repository().find(
        client_key='hmac_a'
    )
    assert len(remaining) == 1


async def test_delete_secret_removes_it_and_forgets_the_derived_key(
    client, auth_headers, as_admin, test_session, containers
):
    await _add_secret(test_session, 'hmac_a')
    service = containers.auth.payload_encryption_service()
    assert await service.get_key('hmac_a') is not None  # now cached

    response = client.delete(
        '/floware/v1/developer/secrets/hmac_a', headers=auth_headers
    )

    assert response.status_code == 200
    assert (
        await containers.auth.auth_secrets_repository().find_one(client_key='hmac_a')
        is None
    )
    assert await service.get_key('hmac_a') is None


async def test_put_then_get_rules(client, auth_headers, as_admin, test_session):
    await _add_secret(test_session, 'hmac_a')
    await _add_secret(test_session, 'hmac_b')
    rules = [
        {
            'path': '/floware/v1/orders/{id}',
            'action': 'allow',
            'client_keys': ['hmac_a', 'hmac_b', 'hmac_a'],
        },
        {'path': '/floware/v1/orders/public', 'action': 'deny'},
    ]

    put = client.put(
        '/floware/v1/developer/payload-encryption',
        headers=auth_headers,
        json={'rules': rules},
    )
    got = client.get('/floware/v1/developer/payload-encryption', headers=auth_headers)

    assert put.status_code == 200
    assert got.status_code == 200
    assert got.json()['data']['rules'] == [
        {
            'path': '/floware/v1/orders/{id}',
            'action': 'allow',
            'client_keys': ['hmac_a', 'hmac_b'],
        },
        {'path': '/floware/v1/orders/public', 'action': 'deny', 'client_keys': []},
    ]


async def test_put_rules_with_an_unknown_key_is_400(
    client, auth_headers, as_admin, test_session
):
    await _add_secret(test_session, 'hmac_a')

    response = client.put(
        '/floware/v1/developer/payload-encryption',
        headers=auth_headers,
        json={
            'rules': [
                {
                    'path': '/floware/v1/orders',
                    'action': 'allow',
                    'client_keys': ['hmac_a', 'hmac_nope'],
                }
            ]
        },
    )

    assert response.status_code == 400
    assert 'hmac_nope' in response.json()['meta']['error']


async def test_put_invalid_rules_is_422(client, auth_headers, as_admin):
    response = client.put(
        '/floware/v1/developer/payload-encryption',
        headers=auth_headers,
        json={'rules': [{'path': '/x', 'action': 'allow', 'client_keys': []}]},
    )
    assert response.status_code == 422


async def test_get_rules_when_none_are_stored(client, auth_headers, as_admin):
    response = client.get(
        '/floware/v1/developer/payload-encryption', headers=auth_headers
    )
    assert response.status_code == 200
    assert response.json()['data'] == {'rules': []}
