"""HermesClient sends hermes the code, its type, the input and where this floware
is, so hermes (shared by many flowares) can route the surfboard calls back."""

import json
from types import SimpleNamespace

import flo_lib.http as http
import pytest
from authz_module.scope import run_scope

from plugins_module.services import message_processor_service
from plugins_module.services.message_processor_service import (
    HERMES_TIMEOUT_SECONDS,
    HermesClient,
)


@pytest.fixture
def sent(monkeypatch):
    """Captures the request HermesClient sends and the client timeout it used."""
    seen = {}

    def handler(request):
        seen['url'] = str(request.url)
        seen['payload'] = json.loads(request.content)
        return http.Response(200, json={'ok': True})

    def async_client(**kwargs):
        seen['timeout'] = kwargs.pop('timeout')
        return http.AsyncClient(transport=http.MockTransport(handler), **kwargs)

    monkeypatch.setattr(
        message_processor_service, 'http', SimpleNamespace(AsyncClient=async_client)
    )
    return seen


async def test_payload_carries_this_floware_for_surfboard(sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes',
        floware_base_url='http://floware:8001/',
        app_env='dev',
        passthrough_secret='s3cret',
    )

    result = await client.execute_code('export default () => 1', 'javascript', {'a': 1})

    assert result == {'ok': True}
    assert sent['url'] == 'http://hermes/flo-hermes/execute'
    assert sent['payload'] == {
        'code': 'export default () => 1',
        'type': 'javascript',
        'input': {'a': 1},
        'surfboard': {
            'base_url': 'http://floware:8001',
            'headers': {'X-Passthrough': 's3cret'},
        },
    }
    assert sent['timeout'] == HERMES_TIMEOUT_SECONDS


async def test_production_sends_no_passthrough_header(sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes',
        floware_base_url='http://floware:8001',
        app_env='production',
        passthrough_secret='s3cret',
    )

    await client.execute_code('export default () => 1', 'javascript', {})

    assert sent['payload']['surfboard']['headers'] == {}


async def test_no_surfboard_without_a_floware_base_url(sent):
    client = HermesClient(hermes_url='http://hermes/flo-hermes')

    await client.execute_code('export default () => 1', 'javascript', {})

    assert 'surfboard' not in sent['payload']


async def test_each_call_carries_its_own_namespace(sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes',
        floware_base_url='http://floware:8001',
        app_env='dev',
        passthrough_secret='s3cret',
    )

    for namespace in ('one', 'two'):
        with run_scope(namespace):
            await client.execute_code('export default () => 1', 'javascript', {})
        assert sent['payload']['surfboard']['headers'] == {
            'X-Passthrough': 's3cret',
            'X-Flo-Namespace': namespace,
        }

    # The client is shared, so nothing of a call may stay on it.
    assert client.surfboard['headers'] == {'X-Passthrough': 's3cret'}
