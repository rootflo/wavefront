"""Every tool that calls floware says which namespace the run is for."""

from types import MethodType

import flo_lib.http as httpx
import pytest
from authz_module.scope import run_scope

from tools_module.floware_api import FlowareApiClient
from tools_module.registry.function_registry import build_function_registry

PROCESSOR = {'message_processor_id': 'p1'}
API_SERVICE = {'api_service_id': 's1', 'api_id': 'a1'}
TABLE = {'datasource_id': 'd1', 'table_name': 't'}

# A new tool that calls floware needs a line here.
ARGUMENTS = {
    'datasource_insert_rows': {**TABLE, 'data': [{'a': 1}]},
    'datasource_update_rows': {**TABLE, 'filter': "id eq '1'", 'data': {'a': 1}},
    'datasource_insert_multi': {
        'datasource_id': 'd1',
        'inserts': [{'table_name': 't', 'data': [{'a': 1}]}],
    },
    'datasource_execute_query': {'datasource_id': 'd1', 'query_id': 'q1'},
    'datasource_download_file': {'datasource_id': 'd1', 'path': 'a.txt'},
    'send_email': {
        'connection_id': 'c1',
        'email_id': 'a@example.com',
        'email_subject': 's',
        'email_body': 'b',
    },
    'fetch_configuration': {'namespace': 'acme', 'key': 'k'},
    'floware_list_users': {},
    'message_processor': PROCESSOR,
    'trigger_message_processor': PROCESSOR,
    'rf_api_service': API_SERVICE,
    'trigger_api_service': API_SERVICE,
}

REGISTRY = build_function_registry(
    FlowareApiClient('http://floware:8001', passthrough_secret='s3cret')
)
FLOWARE_TOOLS = sorted(
    name for name, tool in REGISTRY.items() if isinstance(tool, MethodType)
)


@pytest.fixture
def requests(monkeypatch):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={'data': {}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        'AsyncClient',
        lambda **kw: real_client(**{**kw, 'transport': httpx.MockTransport(handler)}),
    )
    return sent


@pytest.mark.parametrize('name', FLOWARE_TOOLS)
async def test_a_tool_sends_the_namespace_and_the_credential(requests, name):
    with run_scope('acme'):
        try:
            await REGISTRY[name](**ARGUMENTS[name])
        except Exception:
            # Only the request matters here, not what the tool makes of `{}`.
            assert requests, f'{name} failed before it called floware'

    assert requests
    for request in requests:
        assert request.headers['X-Flo-Namespace'] == 'acme'
        assert request.headers['X-Passthrough'] == 's3cret'
