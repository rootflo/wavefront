"""HermesClient: the execute payload carries the timeout and, when configured, the
flo_actions SDK that hermes hands to processor code."""

import json
from types import SimpleNamespace

import flo_lib.http as http
import pytest

from plugins_module.services import message_processor_service
from plugins_module.services.message_processor_service import HermesClient

ROUTES = [{'method': 'GET', 'path': '^/floware/v1/configurations/[^/]+/[^/]+$'}]
BUNDLE = 'export default class FloActions {}'


@pytest.fixture
def flo_actions_dir(tmp_path):
    (tmp_path / 'bundle').mkdir()
    (tmp_path / 'bundle' / 'flo_actions.js').write_text(BUNDLE)
    (tmp_path / 'routes.json').write_text(json.dumps(ROUTES))
    return str(tmp_path)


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


async def test_payload_carries_the_sdk_when_configured(flo_actions_dir, sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes',
        floware_base_url='http://floware:8001/',
        app_env='dev',
        passthrough_secret='s3cret',
        flo_actions_dir=flo_actions_dir,
    )

    result = await client.execute_code('export default () => 1', 'javascript', {'a': 1})

    assert result == {'ok': True}
    assert sent['url'] == 'http://hermes/flo-hermes/execute'
    assert sent['payload'] == {
        'code': 'export default () => 1',
        'type': 'javascript',
        'input': {'a': 1},
        'timeout_seconds': 10,
        'sdk': {
            'name': 'flo_actions',
            'code': BUNDLE,
            'base_url': 'http://floware:8001',
            'headers': {'X-Passthrough': 's3cret'},
            'routes': ROUTES,
        },
    }


async def test_production_sends_no_passthrough_header(flo_actions_dir, sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes',
        floware_base_url='http://floware:8001',
        app_env='production',
        passthrough_secret='s3cret',
        flo_actions_dir=flo_actions_dir,
    )

    await client.execute_code('export default () => 1', 'javascript', {})

    assert sent['payload']['sdk']['headers'] == {}


async def test_no_sdk_without_flo_actions_dir(sent):
    client = HermesClient(hermes_url='http://hermes/flo-hermes', flo_actions_dir='')

    await client.execute_code('export default () => 1', 'javascript', {})

    assert 'sdk' not in sent['payload']


async def test_configured_timeout_is_sent_and_bounds_the_request(sent):
    client = HermesClient(
        hermes_url='http://hermes/flo-hermes', execution_timeout_seconds='20'
    )

    await client.execute_code('export default () => 1', 'javascript', {})

    assert sent['payload']['timeout_seconds'] == 20
    assert sent['timeout'] == 25


def test_missing_bundle_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        HermesClient(
            hermes_url='http://hermes/flo-hermes',
            floware_base_url='http://floware:8001',
            flo_actions_dir=str(tmp_path),
        )


def test_sdk_needs_a_floware_base_url(flo_actions_dir):
    with pytest.raises(ValueError, match='floware_base_url'):
        HermesClient(
            hermes_url='http://hermes/flo-hermes', flo_actions_dir=flo_actions_dir
        )


def test_timeout_must_be_positive():
    with pytest.raises(ValueError, match='execution_timeout_seconds'):
        HermesClient(hermes_url='http://hermes/flo-hermes', execution_timeout_seconds=0)
