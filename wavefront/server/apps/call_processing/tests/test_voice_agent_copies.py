"""Copies of a voice agent and its configs share their ids across namespaces.

``ns-b`` has the original, ``ns-a`` a copy with other content.
"""

import copy
import json
import uuid

import pytest
from redis import Redis

from call_processing.cache.cache_manager import CacheManager
from call_processing.cache.cache_utils import (
    get_inbound_number_cache_key,
    get_tts_config_cache_key,
    get_voice_agent_cache_key,
)
from call_processing.controllers.cache_controller import (
    InvalidateCacheRequest,
    invalidate_cache,
)
from call_processing.controllers.webhook_controller import _stream_twiml
from call_processing.services.common.voice_agent_cache_service import (
    VoiceAgentCacheService,
)
from call_processing.services.telephony.session_service import _stream_params
from call_processing.services.webrtc.room_service import WebRTCRoomService

AGENT_ID, LLM_ID, TTS_ID, STT_ID = (uuid.uuid4() for _ in range(4))
NUMBER = '+15550000002'


class FakeCache:
    def __init__(self):
        self.values = {}

    async def aget_json_field(self, key, field):
        return copy.deepcopy(self.values.get(key, {}).get(field))

    async def aset_json_field(self, key, field, value, expiry=None):
        self.values.setdefault(key, {})[field] = copy.deepcopy(value)
        return True

    async def aget_str(self, key):
        return self.values.get(key)

    def add(self, key, value, expiry=None):
        self.values[key] = value
        return True

    def get_json(self, key):
        return copy.deepcopy(self.values.get(key))

    def set_json(self, key, value, expiry=None):
        self.values[key] = copy.deepcopy(value)
        return True

    def remove(self, key):
        return self.values.pop(key, None) is not None


class FakeFloware:
    """Answers for the namespace that is named, the original's when none is."""

    base_url = 'http://floware:8001'

    def __init__(self):
        self.suffix = ''

    async def fetch_voice_agent(self, agent_id, namespace=None):
        return {
            'id': str(AGENT_ID),
            'namespace_id': namespace or 'ns-b',
            'llm_config_id': str(LLM_ID),
            'tts_config_id': str(TTS_ID),
            'stt_config_id': str(STT_ID),
        }

    async def fetch_config(self, config_type, config_id, namespace=None):
        return {
            'id': str(config_id),
            # Copies keep the original's, so it cannot tell them apart.
            'updated_at': '2026-11-01T10:00:00',
            'voice': f'{namespace}{self.suffix}',
            'api_key': f'sk-{namespace}{self.suffix}',
        }

    async def get_agent_tools(self, agent_id, namespace=None):
        return []

    async def get_agent_by_inbound_number(self, phone_number):
        return await self.fetch_voice_agent(AGENT_ID, 'ns-a')


@pytest.fixture
def cache():
    return FakeCache()


@pytest.fixture
def floware():
    return FakeFloware()


@pytest.fixture
def service(cache, floware):
    return VoiceAgentCacheService(cache, floware)


async def load(service, namespace_id):
    return await service.get_all_agent_configs(
        AGENT_ID, require_telephony=False, namespace_id=namespace_id
    )


async def test_each_namespace_gets_its_configs_and_secrets(service):
    for namespace in ('ns-b', 'ns-a', 'ns-b', 'ns-a'):
        configs = await load(service, namespace)
        assert configs['agent']['namespace_id'] == namespace
        assert configs['tts_config']['voice'] == namespace
        assert configs['tts_config']['api_key'] == f'sk-{namespace}'


async def test_without_a_namespace_the_agent_says_it(service):
    configs = await load(service, None)

    assert configs['agent']['namespace_id'] == 'ns-b'
    assert configs['tts_config']['voice'] == 'ns-b'


async def test_forgetting_an_id_forgets_it_in_every_namespace(service, cache, floware):
    await load(service, 'ns-b')
    await load(service, 'ns-a')
    floware.suffix = '-new'

    await invalidate_cache(
        InvalidateCacheRequest(
            config_type='tts_config', config_id=str(TTS_ID), namespace_id='ns-a'
        ),
        voice_agent_cache_service=service,
    )

    assert list(cache.values[get_tts_config_cache_key(TTS_ID)]) == ['ns-a']
    assert (await load(service, 'ns-b'))['tts_config']['api_key'] == 'sk-ns-b-new'
    assert (await load(service, 'ns-a'))['tts_config']['api_key'] == 'sk-ns-a-new'


async def test_a_number_keeps_the_namespace_of_its_agent(service, cache):
    await load(service, 'ns-b')

    for _ in range(2):
        agent = await service.get_agent_by_inbound_number(NUMBER)
        assert agent['namespace_id'] == 'ns-a'

    owner = json.loads(cache.values[get_inbound_number_cache_key(NUMBER)])
    assert owner == {'agent_id': str(AGENT_ID), 'namespace_id': 'ns-a'}
    agents = cache.values[get_voice_agent_cache_key(AGENT_ID)]
    assert agents['ns-a']['namespace_id'] == 'ns-a'


def test_the_media_stream_carries_the_namespace():
    twiml = _stream_twiml(
        'https://calls.example.com',
        voice_agent_id=str(AGENT_ID),
        customer_number='+1',
        agent_number='+2',
        call_direction='outbound',
        namespace_id='ns-a',
    ).body.decode()

    assert 'name="namespace_id" value="ns-a"' in twiml


@pytest.mark.parametrize(
    'provider, call_data',
    [
        ('twilio', {'body': {'voice_agent_id': 'x', 'namespace_id': 'ns-a'}}),
        (
            'exotel',
            {
                'custom_parameters': {
                    json.dumps({'voice_agent_id': 'x', 'namespace_id': 'ns-a'}): ''
                }
            },
        ),
        ('smartflo', {'body': {'voice_agent_id': 'x', 'namespace_id': 'ns-a'}}),
    ],
)
def test_the_namespace_is_read_from_the_stream(provider, call_data):
    assert _stream_params(provider, call_data).namespace_id == 'ns-a'


def test_a_room_keeps_the_namespace_of_its_agent(cache):
    rooms = WebRTCRoomService(cache, room_ttl_secs=60, max_session_secs=60)

    named = rooms.create_room(str(AGENT_ID), namespace_id='ns-a')
    unnamed = rooms.create_room(str(AGENT_ID))

    assert rooms.get_namespace_id(named.room_id) == 'ns-a'
    assert rooms.get_namespace_id(unnamed.room_id) is None


@pytest.fixture
def redis_cache():
    try:
        Redis(socket_connect_timeout=1).ping()
    except Exception:
        pytest.skip('Redis is not reachable')
    manager = CacheManager(namespace=f'test-copies-{uuid.uuid4().hex}')
    yield manager
    manager.remove('by-id')
    manager.close()


def test_the_fields_of_an_id_expire_and_are_forgotten_together(redis_cache):
    assert redis_cache.set_json_field('by-id', 'ns-a', {'of': 'a'}, expiry=100)
    assert redis_cache.set_json_field('by-id', 'ns-b', {'of': 'b'}, expiry=1000)

    assert redis_cache.get_json_field('by-id', 'ns-a') == {'of': 'a'}
    assert redis_cache.get_json_field('by-id', '') is None
    # A later field does not keep the earlier ones for longer.
    assert 0 < redis_cache.redis.ttl(f'{redis_cache.namespace}/by-id') <= 100

    redis_cache.remove('by-id')
    assert redis_cache.get_json_field('by-id', 'ns-b') is None
