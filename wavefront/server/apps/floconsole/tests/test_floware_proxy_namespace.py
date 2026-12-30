"""floware always gets one namespace: the one picked in the browser, or all."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import flo_lib.http as httpx
import pytest
from starlette.requests import Request

from floconsole.services import floware_proxy_service as module
from floconsole.services.floware_proxy_service import FlowareProxyService


@pytest.fixture
def floware(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        module.httpx,
        'AsyncClient',
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    return requests


def _service():
    app = SimpleNamespace(private_url='http://floware:8001')
    return FlowareProxyService(
        token_service=MagicMock(),
        app_service=MagicMock(get_app_by_id=AsyncMock(return_value=app)),
        user_service=MagicMock(check_user_has_app_access=AsyncMock(return_value=True)),
        service_issuer='floconsole',
        app_env='dev',
        token_prefix='fc_',
        temporary_token_expiry=60,
    )


def _request(headers):
    request = Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': '/',
            'query_string': b'',
            # The server gives the names in lower case, however they were sent.
            'headers': [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            'state': {},
        }
    )
    request.state.principal = SimpleNamespace(id=str(uuid.uuid4()))
    return request


@pytest.mark.parametrize('accept', ['application/json', 'text/event-stream'])
@pytest.mark.parametrize(
    'sent, expected',
    [
        ({}, '*'),
        ({'x-flo-namespace': ''}, '*'),
        ({'x-flo-namespace': '*'}, '*'),
        ({'x-flo-namespace': 'acme'}, 'acme'),
        ({'X-Flo-Namespace': 'acme'}, 'acme'),
        ({'X-FLO-NAMESPACE': 'acme'}, 'acme'),
    ],
)
async def test_floware_gets_exactly_one_namespace(floware, accept, sent, expected):
    await _service().proxy_request(
        'GET', str(uuid.uuid4()), 'v1/agents', _request({'accept': accept, **sent})
    )

    (request,) = floware
    assert request.headers.get_list('x-flo-namespace') == [expected]
