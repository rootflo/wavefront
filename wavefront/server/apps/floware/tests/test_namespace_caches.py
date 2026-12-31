"""A cache is filled for everyone, so every read from it is checked.

``a`` and ``b`` each own one of everything, and are called ``ns-a`` and ``ns-b`` by
everything that is stored. Someone who sees the whole deployment
reads it all first, which is what fills the caches.
"""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
)
from agents_module.services.workflow_crud_service import WorkflowCrudService
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from common_module.errors import ResourceNotFound
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.agentic_configuration import AgenticConfiguration
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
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
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)
from namespaces_module.enforcement import start_enforcement
from namespaces_module.services.namespace_service import NamespaceService
from plugins_module.services.configuration_service import ConfigurationService
from sqlalchemy import event
from voice_agents_module.services.stt_config_service import SttConfigService
from voice_agents_module.services.telephony_config_service import (
    TelephonyConfigService,
)
from voice_agents_module.services.tool_service import ToolService
from voice_agents_module.services.tts_config_service import TtsConfigService
from voice_agents_module.services.voice_agent_service import VoiceAgentService

A = narrowed_to('ns-a')
WHOLE = whole_deployment()
MODES = ['off', 'report', 'enforce']


class FakeCache:
    """Keeps what is put in it, like Redis does."""

    def __init__(self):
        self.values = {}

    def get_str(self, key, default=None):
        return self.values.get(key, default)

    def add(self, key, value, expiry=None, nx=False):
        if not (nx and key in self.values):
            self.values[key] = value
        return True

    def remove(self, key):
        return self.values.pop(key, None) is not None

    async def aremove(self, key):
        return self.remove(key)

    async def read_through(self, key, load, ttl=None):
        if key not in self.values:
            value = await load()
            if value is None:
                return None
            self.values[key] = value
        return self.values[key]

    @asynccontextmanager
    async def invalidating(self, *keys):
        yield


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    start_enforcement('off')


@pytest.fixture
async def ids(test_session):
    """The id of each thing, by table and namespace."""
    ids = {}
    async with test_session() as session:
        for name in 'ab':
            session.add(Namespace(id=f'ns-{name}', name=name))
        await session.flush()
        for name in ('a', 'b'):

            async def add(model, **values):
                id = uuid.uuid4()
                await insert_minimal_row(
                    session, model.__table__, id=id, namespace=f'ns-{name}', **values
                )
                ids[model, name] = id
                return id

            for model in (LlmInferenceConfig, TtsConfig, SttConfig, TelephonyConfig):
                await add(model, display_name=name)
            agent = await add(Agent, name='x', current_version=1)
            workflow = await add(Workflow, name='x', current_version=1)
            version = {'version': 1, 'namespace_id': f'ns-{name}', 'is_deleted': False}
            session.add(AgentVersion(agent_id=agent, **version))
            session.add(WorkflowVersion(workflow_id=workflow, **version))
            await add(AgenticConfiguration, key='k', value={'of': name})
            await add(AsyncAgenticExecution, status='completed', entity_type='agent')
            number = '+1555000000' + ('1' if name == 'a' else '2')
            voice = await add(VoiceAgent, name=name, inbound_numbers=[number])
            tool = await add(
                VoiceAgentTool, name=f'tool_{name}', tool_type='api', config={}
            )
            await insert_minimal_row(
                session,
                VoiceAgentToolAssociation.__table__,
                id=uuid.uuid4(),
                voice_agent_id=voice,
                tool_id=tool,
                namespace=f'ns-{name}',
            )
        await session.commit()
    return ids


@pytest.fixture
def services(db_client):
    cache = FakeCache()
    invalidator = AsyncMock()
    cipher = Mock()
    storage = Mock(
        read_file=lambda bucket, key: key.encode(),
        generate_presigned_url=lambda bucket_name, key, **_: f'signed:{key}',
    )

    def repository(model):
        return SQLAlchemyRepository(model, db_client)

    namespaces = NamespaceService(repository(Namespace))
    tts = TtsConfigService(repository(TtsConfig), cache, invalidator, cipher)
    stt = SttConfigService(repository(SttConfig), cache, invalidator, cipher)
    telephony = TelephonyConfigService(
        repository(TelephonyConfig), cache, invalidator, cipher
    )
    agents = AgentCrudService(
        agent_repository=repository(Agent),
        agent_version_repository=repository(AgentVersion),
        namespace_service=namespaces,
        cloud_storage_manager=storage,
        cache_manager=cache,
        bucket_name='bucket',
        message_processor_repository=Mock(),
        message_processor_bucket_name='bucket',
    )
    return SimpleNamespace(
        cache=cache,
        tts=tts,
        stt=stt,
        telephony=telephony,
        llm=LlmInferenceConfigService(
            repository(LlmInferenceConfig), cache, invalidator, cipher
        ),
        voice=VoiceAgentService(
            voice_agent_repository=repository(VoiceAgent),
            telephony_config_service=telephony,
            tts_config_service=tts,
            stt_config_service=stt,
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
        agents=agents,
        workflows=WorkflowCrudService(
            workflow_repository=repository(Workflow),
            workflow_version_repository=repository(WorkflowVersion),
            namespace_service=namespaces,
            cloud_storage_manager=storage,
            cache_manager=cache,
            bucket_name='bucket',
            agent_crud_service=agents,
            tool_loader=Mock(),
        ),
        configurations=ConfigurationService(
            repository(AgenticConfiguration), namespaces, cache
        ),
        runs=AsyncAgenticExecutionService(
            async_agentic_execution_repository=repository(AsyncAgenticExecution),
            cloud_storage_manager=storage,
            cache_manager=cache,
            executions_bucket='bucket',
            celery_client=Mock(),
        ),
    )


# How each kind is read, given the services, the ids and whose.
READERS = {
    'tts config': lambda s, ids, ns: s.tts.get_config(ids[TtsConfig, ns]),
    'stt config': lambda s, ids, ns: s.stt.get_config(ids[SttConfig, ns]),
    'telephony config': lambda s, ids, ns: s.telephony.get_config(
        ids[TelephonyConfig, ns]
    ),
    'llm config': lambda s, ids, ns: s.llm.get_config(ids[LlmInferenceConfig, ns]),
    'voice agent': lambda s, ids, ns: s.voice.get_agent(ids[VoiceAgent, ns]),
    'voice agent by number': lambda s, ids, ns: s.voice.get_agent_by_inbound_number(
        '+15550000001' if ns == 'a' else '+15550000002'
    ),
    'welcome audio': lambda s, ids, ns: s.voice.get_welcome_message_audio_url(
        ids[VoiceAgent, ns]
    ),
    'voice tool': lambda s, ids, ns: s.tools.get_tool(ids[VoiceAgentTool, ns]),
    'tools of a voice agent': lambda s, ids, ns: s.tools.get_agent_tools(
        ids[VoiceAgent, ns]
    ),
    'agent': lambda s, ids, ns: s.agents.get_agent(ids[Agent, ns]),
    'agent yaml by name': lambda s, ids, ns: s.agents.get_agent_yaml_from_bucket(
        'x', ns
    ),
    'workflow': lambda s, ids, ns: s.workflows.get_workflow(ids[Workflow, ns]),
    'workflow yaml by name': lambda s, ids, ns: (
        s.workflows.get_workflow_yaml_from_bucket('x', ns)
    ),
    'configuration': lambda s, ids, ns: s.configurations.get_value(ns, 'k'),
    'run status': lambda s, ids, ns: s.runs.get_execution_status(
        ids[AsyncAgenticExecution, ns]
    ),
}


async def answer(read):
    try:
        return await read
    except ResourceNotFound:
        return None
    except ValueError as error:
        assert 'not found' in str(error).lower()
        return None


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('kind', READERS)
@pytest.mark.parametrize('filled_by', ['everyone', 'nobody'])
async def test_a_reads_its_own_and_not_bs(kind, mode, filled_by, services, ids):
    start_enforcement(mode)
    read = READERS[kind]
    if filled_by == 'everyone':
        with use_scope(WHOLE):
            assert await answer(read(services, ids, 'a'))
            assert await answer(read(services, ids, 'b'))

    with use_scope(A):
        assert await answer(read(services, ids, 'a'))
        # Twice: the first read must not leave something the second finds.
        for _ in range(2):
            found = await answer(read(services, ids, 'b'))
            assert bool(found) == (mode != 'enforce')

    with use_scope(WHOLE):
        assert await answer(read(services, ids, 'b'))


LISTS = {
    'tts configs': lambda s: s.tts.list_configs(),
    'stt configs': lambda s: s.stt.list_configs(),
    'telephony configs': lambda s: s.telephony.list_configs(),
    'llm configs': lambda s: s.llm.list_configs(),
    'voice agents': lambda s: s.voice.list_agents(),
    'voice tools': lambda s: s.tools.list_tools(),
    'agents': lambda s: s.agents.list_agents(),
    'workflows': lambda s: s.workflows.list_workflows(),
}


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('kind', LISTS)
async def test_lists(kind, mode, services, ids):
    start_enforcement(mode)
    with use_scope(WHOLE):
        assert len(await LISTS[kind](services)) == 2
    with use_scope(A):
        assert len(await LISTS[kind](services)) == (1 if mode == 'enforce' else 2)
    # A's shorter list was not kept for everyone.
    with use_scope(WHOLE):
        assert len(await LISTS[kind](services)) == 2


@pytest.mark.parametrize('kind', READERS)
async def test_no_extra_queries_when_off(kind, services, ids, test_engine):
    """A copy in the cache answers alone, as before."""
    with use_scope(A):
        # Twice: the first call by number only keeps which agent it is.
        for _ in range(2):
            await answer(READERS[kind](services, ids, 'b'))
        queries = []
        event.listen(
            test_engine.sync_engine,
            'before_cursor_execute',
            lambda *args: queries.append(args[2]),
        )
        await answer(READERS[kind](services, ids, 'b'))

    # A finished run's row still asks which run retried it, and what is read by the
    # name of its namespace asks for the id.
    expected = ('retry_of_execution_id', 'namespace_old_names')
    assert not [q for q in queries if not any(each in q for each in expected)]


async def test_a_voice_agent_never_gets_a_tool_of_another_namespace(
    services, ids, test_session
):
    """Even one that was attached before namespaces were checked."""
    async with test_session() as session:
        await insert_minimal_row(
            session,
            VoiceAgentToolAssociation.__table__,
            id=uuid.uuid4(),
            voice_agent_id=ids[VoiceAgent, 'a'],
            tool_id=ids[VoiceAgentTool, 'b'],
            namespace='ns-a',
        )
        await session.commit()

    start_enforcement('enforce')
    with use_scope(WHOLE):
        tools = await services.tools.get_agent_tools(ids[VoiceAgent, 'a'])

    assert [tool['name'] for tool in tools] == ['tool_a']
