"""One id in two namespaces: ``ns-b`` has the original, ``ns-a`` a copy of it.

What ``ns-a`` reads, changes and deletes is its copy, also after a call for
``ns-b`` has filled the caches.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from fnmatch import fnmatch
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module import enforcement
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from common_module.errors import ResourceNotFound
from common_module.response_formatter import ResponseFormatter
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.stt_config import SttConfig
from db_repo_module.models.telephony_config import TelephonyConfig
from db_repo_module.models.tts_config import TtsConfig
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.voice_agent_tool import VoiceAgentTool
from db_repo_module.models.voice_agent_tool_association import (
    VoiceAgentToolAssociation,
)
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from voice_agents_module.controllers.voice_agent_controller import (
    _room_agent_choices,
    initiate_call,
)
from voice_agents_module.models.tool_schemas import (
    AttachToolToAgentPayload,
    CreateToolPayload,
    UpdateToolPayload,
)
from voice_agents_module.models.voice_agent_schemas import InitiateCallPayload
from voice_agents_module.services import twilio_service
from voice_agents_module.services.stt_config_service import SttConfigService
from voice_agents_module.services.telephony_config_service import (
    TelephonyConfigService,
)
from voice_agents_module.services.tool_service import ToolService
from voice_agents_module.services.tts_config_service import TtsConfigService
from voice_agents_module.services.voice_agent_service import VoiceAgentService

A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
NUMBER = '+15550000002'
OTHER_NUMBER = '+15550000003'
CONFIGS = [
    (TtsConfig, TtsConfigService, 'tts_config'),
    (SttConfig, SttConfigService, 'stt_config'),
    (TelephonyConfig, TelephonyConfigService, 'telephony_config'),
]


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


class FakeCache:
    def __init__(self):
        self.values = {}

    def get_str(self, key, default=None):
        return self.values.get(key, default)

    def add(self, key, value, expiry=None, nx=False):
        self.values[key] = value
        return True

    def remove(self, key):
        return self.values.pop(key, None) is not None

    def invalidate_query(self, pattern):
        for key in [key for key in self.values if fnmatch(key, pattern)]:
            del self.values[key]

    async def read_through(self, key, load, ttl=None):
        if key not in self.values:
            value = await load()
            if value is None:
                return None
            self.values[key] = value
        return self.values[key]

    @asynccontextmanager
    async def invalidating(self, *keys):
        for key in keys:
            self.remove(key)
        yield


@pytest.fixture
async def ids(test_session):
    """The same ids in both namespaces, with other content."""
    ids = SimpleNamespace(
        tts=uuid.uuid4(),
        stt=uuid.uuid4(),
        telephony=uuid.uuid4(),
        agent=uuid.uuid4(),
        tool=uuid.uuid4(),
    )
    async with test_session() as session:
        for name in 'ab':
            session.add(Namespace(id=f'ns-{name}', name=name))
        await session.flush()
        for name, original in (('b', True), ('a', False)):
            kind = 'original' if original else 'copy'

            async def add(model, **values):
                await insert_minimal_row(
                    session,
                    model.__table__,
                    namespace=f'ns-{name}',
                    is_original=original,
                    **values,
                )

            for model, id in (
                (TtsConfig, ids.tts),
                (SttConfig, ids.stt),
                (TelephonyConfig, ids.telephony),
            ):
                await add(model, id=id, display_name=kind)
            await add(
                VoiceAgent,
                id=ids.agent,
                name=kind,
                status='active',
                inbound_numbers=[] if original else [NUMBER],
            )
            await add(
                VoiceAgentTool,
                id=ids.tool,
                name=f'tool_{kind}',
                tool_type='api',
                config={'of': kind},
            )
            await insert_minimal_row(
                session,
                VoiceAgentToolAssociation.__table__,
                id=uuid.uuid4(),
                namespace=f'ns-{name}',
                voice_agent_id=ids.agent,
                tool_id=ids.tool,
                config_overrides={'of': kind},
            )
        await session.commit()
    return ids


@pytest.fixture
def services(db_client):
    cache = FakeCache()
    invalidator = AsyncMock()
    cipher = SecretCipher(enabled=False)
    storage = Mock(generate_presigned_url=lambda bucket_name, key, **_: f'signed:{key}')

    def repository(model):
        return SQLAlchemyRepository(model, db_client)

    configs = {
        kind: service(repository(model), cache, invalidator, cipher)
        for model, service, kind in CONFIGS
    }
    return SimpleNamespace(
        cache=cache,
        invalidator=invalidator,
        repository=repository,
        configs=configs,
        voice=VoiceAgentService(
            voice_agent_repository=repository(VoiceAgent),
            telephony_config_service=configs['telephony_config'],
            tts_config_service=configs['tts_config'],
            stt_config_service=configs['stt_config'],
            llm_config_repository=repository(LlmInferenceConfig),
            cache_manager=cache,
            tts_generator_service=Mock(),
            cloud_storage_manager=storage,
            voice_agent_bucket='bucket',
            cache_invalidator=invalidator,
        ),
        tools=ToolService(
            repository(VoiceAgentTool),
            repository(VoiceAgentToolAssociation),
            cache,
            invalidator,
            repository(VoiceAgent),
        ),
    )


async def rows(services, model, id):
    """The row of each namespace, as the database has it."""
    found = await services.repository(model).find_copies(id)
    return {row.namespace_id: row for row in found}


@pytest.mark.parametrize('model, _, kind', CONFIGS)
async def test_a_config_is_read_changed_and_deleted_in_its_namespace(
    model, _, kind, services, ids
):
    id = getattr(ids, kind.removesuffix('_config'))
    service = services.configs[kind]
    with use_scope(B):
        assert (await service.get_config(id))['display_name'] == 'original'
    with use_scope(A):
        assert (await service.get_config(id))['display_name'] == 'copy'

        await service.update_config(id, display_name='changed')
        assert (await service.get_config(id))['display_name'] == 'changed'
        services.invalidator.invalidate.assert_awaited_with(
            kind, id, 'update', namespace_id='ns-a'
        )

        assert await service.delete_config(id) is True
        assert await service.delete_config(id) is False
        # A deleted copy does not lead to the original.
        assert await service.get_config(id) is None

    found = await rows(services, model, id)
    assert found['ns-b'].display_name == 'original'
    assert found['ns-b'].is_deleted is False
    with use_scope(B):
        assert (await service.get_config(id))['display_name'] == 'original'


async def test_a_voice_agent_is_read_changed_and_deleted_in_its_namespace(
    services, ids
):
    with use_scope(B):
        assert (await services.voice.get_agent(ids.agent))['name'] == 'original'
    with use_scope(A):
        assert (await services.voice.get_agent(ids.agent))['name'] == 'copy'

        await services.voice.update_agent(ids.agent, system_prompt='changed')
        services.invalidator.invalidate.assert_any_await(
            'voice_agent', ids.agent, 'update', namespace_id='ns-a'
        )

        assert await services.voice.delete_agent(ids.agent) is True
        assert await services.voice.delete_agent(ids.agent) is False
        assert await services.voice.get_agent(ids.agent) is None

    original = (await rows(services, VoiceAgent, ids.agent))['ns-b']
    assert original.is_deleted is False
    assert original.system_prompt != 'changed'


async def test_the_list_says_which_copy_is_which(services, ids):
    with use_scope(whole_deployment()):
        agents = await services.voice.list_agents()

    assert {a['namespace_id']: a['is_original'] for a in agents} == {
        'ns-a': False,
        'ns-b': True,
    }


async def test_a_number_reaches_the_copy_that_has_it(services, ids):
    with use_scope(B):
        await services.voice.get_agent(ids.agent)
    for _ in range(2):
        with use_scope(whole_deployment()):
            found = await services.voice.get_agent_by_inbound_number(NUMBER)
        assert (found['name'], found['namespace_id']) == ('copy', 'ns-a')


async def test_the_original_cannot_take_the_number_of_its_copy(services, ids):
    with use_scope(B), pytest.raises(ValueError, match='already assigned'):
        await services.voice.update_agent(ids.agent, inbound_numbers=[NUMBER])


@pytest.fixture
async def crowded(ids, test_session):
    """An agent with OTHER_NUMBER, newer than more than 100 others."""
    agent = uuid.uuid4()
    async with test_session() as session:

        async def add(id, namespace, created_at, **values):
            await insert_minimal_row(
                session,
                VoiceAgent.__table__,
                id=id,
                namespace=namespace,
                is_original=True,
                status='active',
                created_at=created_at,
                **values,
            )

        for _ in range(101):
            await add(uuid.uuid4(), 'ns-b', datetime(2020, 1, 1))
        await add(agent, 'ns-a', datetime(2021, 1, 1), inbound_numbers=[OTHER_NUMBER])
        await session.commit()
    return agent


async def test_a_number_is_found_past_the_first_hundred_agents(services, crowded):
    with use_scope(whole_deployment()):
        found = await services.voice.get_agent_by_inbound_number(OTHER_NUMBER)
    assert found['id'] == str(crowded)


async def test_a_number_is_taken_past_the_first_hundred_agents(services, ids, crowded):
    with use_scope(B), pytest.raises(ValueError, match='already assigned'):
        await services.voice.update_agent(ids.agent, inbound_numbers=[OTHER_NUMBER])


async def test_a_deleted_agent_does_not_keep_its_number(services, ids):
    with use_scope(A):
        await services.voice.delete_agent(ids.agent)
    with use_scope(whole_deployment()):
        assert await services.voice.get_agent_by_inbound_number(NUMBER) is None


async def test_part_of_a_number_does_not_match(services, ids):
    with use_scope(whole_deployment()):
        assert await services.voice.get_agent_by_inbound_number(NUMBER[:-1]) is None


async def test_each_copy_has_a_welcome_message_file_of_its_own(services, ids):
    path = f'voice_agents/{ids.agent}.mp3'
    with use_scope(B):
        url = await services.voice.get_welcome_message_audio_url(ids.agent)
    assert url == f'signed:{path}'
    with use_scope(A):
        url = await services.voice.get_welcome_message_audio_url(ids.agent)
    assert url == f'signed:namespaces/ns-a/{path}'


async def test_the_welcome_message_of_an_agent_that_is_not_there(services):
    missing = uuid.uuid4()
    for mode in ('off', 'report'):
        enforcement.configure(mode)
        with use_scope(A):
            url = await services.voice.get_welcome_message_audio_url(missing)
        assert url == f'signed:voice_agents/{missing}.mp3'

    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(ResourceNotFound):
        await services.voice.get_welcome_message_audio_url(missing)


async def test_an_agent_has_the_tools_and_links_of_its_namespace(services, ids):
    for scope, kind in ((B, 'original'), (A, 'copy'), (B, 'original')):
        with use_scope(scope):
            tool = await services.tools.get_tool(ids.tool)
            assert tool.name == f'tool_{kind}'
            (attached,) = await services.tools.get_agent_tools(ids.agent)
        assert attached['config'] == {'of': kind}
        assert attached['association']['config_overrides'] == {'of': kind}
        assert 'namespace_id' not in attached


async def test_detaching_and_attaching_stay_in_the_namespace(services, ids):
    with use_scope(B):
        assert await services.tools.get_agent_tools(ids.agent)
    with use_scope(A):
        await services.tools.detach_tool_from_agent(ids.agent, ids.tool)
        with pytest.raises(ResourceNotFound):
            await services.tools.detach_tool_from_agent(ids.agent, ids.tool)
        assert await services.tools.get_agent_tools(ids.agent) == []

        link = await services.tools.attach_tool_to_agent(
            ids.agent, AttachToolToAgentPayload(tool_id=ids.tool)
        )
        assert link.namespace_id == 'ns-a'
    with use_scope(B):
        assert len(await services.tools.get_agent_tools(ids.agent)) == 1


async def test_changing_and_deleting_a_copy_of_a_tool(services, ids):
    with use_scope(B):
        assert await services.tools.get_agent_tools(ids.agent)
    with use_scope(A):
        await services.tools.update_tool(
            ids.tool, UpdateToolPayload(display_name='changed')
        )
        services.invalidator.invalidate.assert_awaited_with(
            'voice_agent', ids.agent, 'update', namespace_id='ns-a'
        )

        assert await services.tools.delete_tool(ids.tool) is True
        with pytest.raises(ResourceNotFound):
            await services.tools.delete_tool(ids.tool)
        assert await services.tools.get_tool(ids.tool) is None
        assert await services.tools.get_agent_tools(ids.agent) == []

    original = (await rows(services, VoiceAgentTool, ids.tool))['ns-b']
    assert original.is_deleted is False
    assert original.display_name != 'changed'
    with use_scope(B):
        assert len(await services.tools.get_agent_tools(ids.agent)) == 1


async def test_a_tool_name_is_taken_only_within_its_namespace(
    services, ids, test_session
):
    async with test_session() as session:
        await insert_minimal_row(
            session,
            VoiceAgentTool.__table__,
            id=uuid.uuid4(),
            namespace='ns-a',
            is_original=True,
            name='second',
            tool_type='api',
            config={},
        )
        await session.commit()

    with use_scope(A):
        with pytest.raises(ValueError, match='already exists'):
            await services.tools.update_tool(ids.tool, UpdateToolPayload(name='second'))
        # Only ns-b has this name.
        renamed = await services.tools.update_tool(
            ids.tool, UpdateToolPayload(name='tool_original')
        )
    assert renamed.namespace_id == 'ns-a'

    payload = CreateToolPayload(
        name='tool_original',
        display_name='d',
        description='d',
        tool_type='api',
        config={'url': 'https://example.com', 'method': 'GET'},
    )
    # With enforcement off a new tool goes to `default`, which has no such name yet.
    assert await services.tools.create_tool(payload)
    with pytest.raises(ValueError, match='already exists'):
        await services.tools.create_tool(payload)


async def test_a_copy_made_while_the_id_is_cached_is_seen(services, ids, test_session):
    id = uuid.uuid4()
    service = services.configs['tts_config']

    async def add(namespace, name, is_original):
        async with test_session() as session:
            await insert_minimal_row(
                session,
                TtsConfig.__table__,
                id=id,
                namespace=namespace,
                is_original=is_original,
                display_name=name,
            )
            await session.commit()

    await add('ns-b', 'original', True)
    with use_scope(A):
        assert (await service.get_config(id))['display_name'] == 'original'
    await add('ns-a', 'copy', False)
    # What whoever makes a copy does.
    await service.clear_cache(id)
    with use_scope(A):
        assert (await service.get_config(id))['display_name'] == 'copy'


@pytest.mark.parametrize('is_original, sent', [(False, 'ns-a'), (True, None)])
async def test_exotel_is_told_the_namespace_only_of_a_copy(is_original, sent):
    agent = {
        'id': str(uuid.uuid4()),
        'status': 'active',
        'outbound_numbers': [NUMBER],
        'telephony_config_id': str(uuid.uuid4()),
        'namespace_id': 'ns-a',
        'is_original': is_original,
    }
    credentials = dict.fromkeys(
        ('api_key', 'api_token', 'account_sid', 'subdomain'), 'x'
    )
    service = Mock(get_agent=AsyncMock(return_value=agent))
    service.telephony_config_service.get_runtime_config = AsyncMock(
        return_value={'provider': 'exotel', 'credentials': credentials}
    )
    call = {
        'call_sid': 'sid',
        'status': 'queued',
        'to_number': NUMBER,
        'from_number': NUMBER,
    }
    exotel = Mock(initiate_call=AsyncMock(return_value=call))
    prepare = Mock(prepare=AsyncMock(return_value=True))

    response = await initiate_call(
        agent_id=uuid.UUID(agent['id']),
        payload=InitiateCallPayload(to_number=NUMBER),
        response_formatter=ResponseFormatter(),
        voice_agent_service=service,
        twilio_service=Mock(),
        exotel_service=exotel,
        smartflo_service=Mock(),
        call_prepare_client=prepare,
    )

    assert response.status_code == 201
    assert exotel.initiate_call.await_args.kwargs.get('namespace_id') == sent
    # Our own call_processing is told either way.
    assert prepare.prepare.await_args.kwargs['namespace_id'] == 'ns-a'


def test_twilio_is_given_the_namespace_in_the_url(monkeypatch):
    client = Mock()
    client.calls.create.return_value = Mock(sid='CA1', status='queued')
    monkeypatch.setattr(twilio_service, 'TwilioClient', lambda *_: client)

    twilio_service.TwilioService('https://calls.example.com').initiate_call(
        to_number=NUMBER,
        from_number=NUMBER,
        voice_agent_id='agent',
        account_sid='sid',
        auth_token='token',
        namespace_id='ns-a',
    )

    url = client.calls.create.call_args.kwargs['url']
    assert url.endswith('?voice_agent_id=agent&namespace_id=ns-a')


def test_a_room_offers_the_copy_next_to_its_first_agent():
    def agent(id, namespace, is_original, name):
        return {
            'id': id,
            'namespace_id': namespace,
            'is_original': is_original,
            'name': name,
            'status': 'active',
        }

    others = [
        agent('other', 'ns-b', True, 'original'),
        agent('other', 'ns-a', False, 'copy'),
    ]
    for first_namespace, meant in (('ns-a', 'copy'), ('ns-c', 'original')):
        first = agent('first', first_namespace, True, 'first')
        for agents in (others, others[::-1]):
            _, offered = _room_agent_choices(first, agents, None)
            assert offered == {'id': 'other', 'name': meant}
