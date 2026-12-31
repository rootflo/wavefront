"""While namespaces are enforced, only our own services may use the internal routes."""

import json
from pathlib import Path

import pytest
from authz_module import (
    AuthzProvider,
    Legacy,
    enforcement,
    public_route,
    requires,
)
from authz_module.default import DefaultAuthorizer, DenyingResolver
from call_processing.authorization import (
    CallProcessingAuthenticator,
    CallProcessingAuthMiddleware,
)
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

OURS = 'spiffe://cluster.local/ns/wavefront/sa/wavefront'
CLIENTS = 'spiffe://cluster.local/ns/client/sa/backend'
SECRET = 'passthrough-secret'


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def client(app_env='production', platform_services=(OURS,)):
    app = FastAPI()

    @app.post(
        '/rooms',
        dependencies=[
            Depends(requires('test_calls:Join', legacy=Legacy.AUTHENTICATED))
        ],
    )
    def rooms():
        return 'joined'

    @app.post('/webhooks/call', dependencies=[Depends(public_route)])
    def webhook():
        return 'answered'

    app.add_middleware(
        CallProcessingAuthMiddleware,
        provider=AuthzProvider(
            CallProcessingAuthenticator(app_env=app_env, passthrough_secret=SECRET),
            DefaultAuthorizer(DenyingResolver()),
        ),
        platform_services=platform_services,
    )
    return TestClient(app)


def called_by(spiffe_id):
    return {'x-forwarded-client-cert': f'By=spiffe://x;Hash=a;URI={spiffe_id}'}


@pytest.mark.parametrize(
    'headers, caller',
    [(called_by(CLIENTS), CLIENTS), ({}, 'service-mesh')],
    ids=['another service', 'no identity'],
)
def test_other_mesh_callers(headers, caller, caplog):
    calls = client()
    assert calls.post('/rooms', headers=headers).status_code == 200
    assert 'namespace_would_refuse' not in caplog.text

    enforcement.configure('report')
    assert calls.post('/rooms', headers=headers).status_code == 200
    assert f'caller={caller} route=POST /rooms' in caplog.text

    enforcement.configure('enforce')
    refused = calls.post('/rooms', headers=headers)
    assert refused.status_code == 403
    assert 'Only Wavefront services' in refused.text


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
def test_our_own_services(mode, caplog):
    enforcement.configure(mode)

    assert client().post('/rooms', headers=called_by(OURS)).status_code == 200
    by_secret = client(app_env='dev', platform_services=())
    assert by_secret.post('/rooms', headers={'x-passthrough': SECRET}).is_success

    assert 'namespace_would_refuse' not in caplog.text


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
def test_telephony_and_browsers_still_get_in(mode, caplog):
    enforcement.configure(mode)

    assert client().post('/webhooks/call').status_code == 200

    assert 'namespace_would_refuse' not in caplog.text


def test_the_internal_routes_are_the_ones_that_need_a_caller():
    """A route that is public, or declares nothing, is never checked."""
    snapshot = Path(__file__).parents[1] / 'authz_snapshot.json'
    checked = {
        route['path']
        for route in json.loads(snapshot.read_text())['routes']
        if route['legacy'] and route['legacy'] != ['PUBLIC']
    }

    assert checked == {
        '/api/cache/invalidate',
        '/api/calls/prepare',
        '/api/webrtc/rooms',
    }


def test_without_a_list_no_mesh_caller_is_ours():
    enforcement.configure('enforce')
    calls = client(platform_services=())

    assert calls.post('/rooms', headers=called_by(OURS)).status_code == 403
