"""Which namespace the voice service names when it calls floware."""

import copy
import uuid

import flo_lib.http as httpx
import pytest

from call_processing.cache.cache_utils import (
    get_tools_config_cache_key,
    get_voice_agent_cache_key,
)
from call_processing.services.common import floware_http_client as http_module
from call_processing.services.common.floware_http_client import FlowareHttpClient
from call_processing.services.common.tools import tool_wrapper_service as tool_module
from call_processing.services.common.tools.namespace_header import (
    with_floware_namespace,
)
from call_processing.services.common.tools.tool_wrapper_service import (
    ToolWrapperFactory,
)
from call_processing.services.common.voice_agent_cache_service import (
    VoiceAgentCacheService,
)

FLOWARE = 'http://floware:8001'
HEADER = 'X-Flo-Namespace'
AGENT_ID = uuid.uuid4()
CONFIG_IDS = {
    'llm_config_id': str(uuid.uuid4()),
    'tts_config_id': str(uuid.uuid4()),
    'stt_config_id': str(uuid.uuid4()),
    'telephony_config_id': str(uuid.uuid4()),
}


def _tool(url, headers=None, association=None, tool_type='api'):
    config = {'url': url, 'method': 'POST'}
    if headers is not None:
        config['headers'] = headers
    return {
        'name': 't',
        'tool_type': tool_type,
        'config': config,
        'association': association or {},
    }


async def _sent(monkeypatch, tool, namespace='acme', base_url=FLOWARE):
    """The headers of the request the tool makes."""
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(tool_module, '_shared_http_client', lambda: client)

    (tool,) = with_floware_namespace([tool], namespace, base_url)
    wrapper = ToolWrapperFactory.create_wrapper(tool)
    ToolWrapperFactory.apply_config_overrides(tool, wrapper)
    await wrapper.execute({})

    (request,) = requests
    return request.headers


@pytest.mark.parametrize(
    'url, base_url',
    [
        ('http://floware:8001/floware/v1/x', FLOWARE),
        ('HTTP://Floware:8001/floware/v1/x', FLOWARE),
        ('http://floware/x', 'http://floware:80'),
        ('https://floware.example.com:443/x', 'https://floware.example.com'),
    ],
)
async def test_a_tool_that_calls_floware_sends_the_header(monkeypatch, url, base_url):
    headers = await _sent(monkeypatch, _tool(url), base_url=base_url)

    assert headers.get_list(HEADER) == ['acme']


@pytest.mark.parametrize(
    'url',
    [
        'https://api.example.com/x',
        'http://floware:8001.example.com/x',
        'http://floware:80010/x',
        'http://floware:8002/x',
        'https://floware:8001/x',
        'http://floware:8001@example.com/x',
        'http://floware:notaport/x',
        '',
        None,
    ],
)
def test_any_other_address_is_not_flowares(url):
    (tool,) = with_floware_namespace([_tool(url)], 'acme', FLOWARE)

    assert tool['floware_namespace'] is None


NAMES = [HEADER, HEADER.lower(), HEADER.upper()]


def _own_header(place, name, url):
    """A tool whose author wrote the header in one of the places they can."""
    headers = {name: 'other', 'X-Tenant': 't1'}
    api_key = {
        'auth_type': 'api_key',
        'auth_credentials': {'key_name': name, 'key_value': 'other'},
    }
    if place == 'headers':
        return _tool(url, headers)
    if place == 'api_key':
        tool = _tool(url, {'X-Tenant': 't1'})
        tool['config'].update(api_key)
        return tool
    overrides = {'headers': headers} if place == 'override headers' else api_key
    return _tool(url, {'X-Tenant': 't1'}, {'config_overrides': overrides})


@pytest.mark.parametrize('name', NAMES)
@pytest.mark.parametrize(
    'place', ['headers', 'api_key', 'override headers', 'override api_key']
)
@pytest.mark.parametrize(
    'url, namespace, expected',
    [
        (f'{FLOWARE}/x', 'acme', ['acme']),
        (f'{FLOWARE}/x', None, []),
        ('https://api.example.com/x', 'acme', []),
    ],
)
async def test_an_authors_own_header_is_never_sent(
    monkeypatch, name, place, url, namespace, expected
):
    headers = await _sent(monkeypatch, _own_header(place, name, url), namespace)

    assert headers.get_list(HEADER) == expected
    assert headers['X-Tenant'] == 't1'


async def test_the_overriding_address_decides(monkeypatch):
    to_floware = {'config_overrides': {'url': f'{FLOWARE}/x'}}
    away = {'config_overrides': {'url': 'https://api.example.com'}}

    headers = await _sent(
        monkeypatch, _tool('https://api.example.com', association=to_floware)
    )
    assert headers.get_list(HEADER) == ['acme']
    headers = await _sent(monkeypatch, _tool(f'{FLOWARE}/x', association=away))
    assert HEADER not in headers


def test_only_api_tools_are_touched_and_never_in_place():
    tools = [
        _tool(f'{FLOWARE}/x', headers={}),
        _tool(f'{FLOWARE}/x', tool_type='python'),
    ]
    before = copy.deepcopy(tools)

    result = with_floware_namespace(tools, 'acme', FLOWARE)

    assert tools == before
    assert result == [{**before[0], 'floware_namespace': 'acme'}, before[1]]


def test_a_tool_cannot_bring_its_own_namespace():
    tool = {**_tool('https://api.example.com'), 'floware_namespace': 'other'}

    (result,) = with_floware_namespace([tool], 'acme', FLOWARE)

    assert result['floware_namespace'] is None


@pytest.fixture
def floware(monkeypatch):
    """A client whose requests are recorded as (path, namespace header)."""
    sent = []

    def handler(request):
        sent.append((request.url.path, request.headers.get(HEADER)))
        if request.url.path.endswith('/tools'):
            tool = _tool(f'{FLOWARE}/floware/v1/x')
            return httpx.Response(200, json={'data': {'tools': [tool]}})
        return httpx.Response(200, json={'data': {'id': 'x'}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        http_module.httpx,
        'AsyncClient',
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    return FlowareHttpClient(FLOWARE, passthrough_secret=''), sent


class FakeCache:
    def __init__(self, values):
        self.values = values

    async def aget_json_field(self, key, field):
        return copy.deepcopy(self.values.get(key, {}).get(field))

    async def aset_json_field(self, key, field, value, expiry=None):
        self.values.setdefault(key, {})[field] = copy.deepcopy(value)
        return True


@pytest.mark.parametrize(
    'stored, header, tool_namespace',
    [
        ({'namespace_id': 'ns-acme', 'namespace': 'acme'}, 'ns-acme', 'ns-acme'),
        ({}, '*', None),
    ],
)
async def test_an_agents_configs_and_tools_use_its_namespace(
    floware, stored, header, tool_namespace
):
    client, sent = floware
    agent = {'id': str(AGENT_ID), **CONFIG_IDS, **stored}
    cache = FakeCache({get_voice_agent_cache_key(AGENT_ID): {'': agent}})
    service = VoiceAgentCacheService(cache, client)

    configs = await service.get_all_agent_configs(AGENT_ID)

    assert len(sent) == 5  # four configs and the tools
    assert {named for _, named in sent} == {header}
    # A tool's address is its author's choice, so it never gets '*'.
    assert configs['tools'][0]['floware_namespace'] == tool_namespace
    tools_key = get_tools_config_cache_key(AGENT_ID)
    cached_tool = cache.values[tools_key][stored.get('namespace_id', '')][0]
    assert 'floware_namespace' not in cached_tool


async def test_looking_up_an_agent_covers_the_whole_deployment(floware):
    client, sent = floware

    await client.fetch_voice_agent(AGENT_ID)
    await client.get_agent_by_inbound_number('+10000000000')

    assert [header for _, header in sent] == ['*', '*']
