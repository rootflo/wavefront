"""What is saved may only point at its own namespace.

``a``, ``b`` and ``default`` each own one of everything that can be pointed at.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.workflow_crud_service import WorkflowCrudService
from agents_module.services.workflow_inference_service import WorkflowInferenceService
from agents_module.utils import entity_model as kinds
from authz_module import AccessDenied
from authz_module.scope import narrowed_to, run_scope, use_scope, whole_deployment
from chatbots_module.services.chatbot_service import ChatbotService
from common_module.errors import ResourceNotFound
from db_repo_module import namespace_owners
from db_repo_module.models.agent import Agent
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.email_connection import EmailConnection
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.scheduled_job import ScheduledJob
from db_repo_module.models.stt_config import SttConfig
from db_repo_module.models.telephony_config import TelephonyConfig
from db_repo_module.models.tts_config import TtsConfig
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.voice_agent_tool import VoiceAgentTool
from db_repo_module.models.workflow import Workflow
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from floware.services.scheduled_job_service import ScheduledJobService
from flo_testing.db import insert_minimal_row
from namespaces_module.enforcement import start_enforcement
from namespaces_module.services.namespace_service import NamespaceService
from voice_agents_module.services.tool_service import ToolService
from voice_agents_module.services.voice_agent_service import VoiceAgentService

# The id of each, by its name.
NAMESPACES = {'a': 'ns-a', 'b': 'ns-b', 'default': 'default'}
A = narrowed_to(NAMESPACES['a'])
WHOLE = whole_deployment()


class Saved(Exception):
    """The step after the check was reached."""


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    start_enforcement('off')


@pytest.fixture
async def ids(test_session):
    ids = {}
    async with test_session() as session:
        for name in 'ab':
            session.add(Namespace(id=f'ns-{name}', name=name))
        await session.flush()
        for name, namespace_id in NAMESPACES.items():
            extra = {
                LlmInferenceConfig: {'display_name': name},
                TtsConfig: {'display_name': name},
                SttConfig: {'display_name': name},
                TelephonyConfig: {'display_name': name},
                Datasource: {},
                EmailConnection: {'mailbox_email': f'{name}@x.test'},
                MessageProcessors: {'name': f'function_{name}', 'source': name},
                VoiceAgentTool: {'name': f'tool_{name}'},
                VoiceAgent: {'name': name},
                Agent: {'name': 'x'},
                Workflow: {'name': 'x'},
                Chatbot: {'name': 'x'},
                ScheduledJob: {'job_type': 'scheduled_query'},
            }
            for model, values in extra.items():
                ids[model, name] = uuid.uuid4()
                await insert_minimal_row(
                    session,
                    model.__table__,
                    id=ids[model, name],
                    namespace=namespace_id,
                    **values,
                )
            await insert_minimal_row(
                session,
                ApiServices.__table__,
                id=f'api{name}',
                namespace=namespace_id,
            )
        await session.commit()
    return ids


@pytest.fixture
def repository(db_client):
    return lambda model: SQLAlchemyRepository(model, db_client)


@pytest.fixture
def namespaces(repository):
    return NamespaceService(repository(Namespace))


def test_every_kind_a_document_can_name_is_looked_up():
    looked_up = {
        *namespace_owners._BY_ID,
        *namespace_owners._BY_QUALIFIED_NAME,
        namespace_owners._TOOL,
    }
    named = {
        kinds.AGENT,
        kinds.WORKFLOW,
        kinds.CONFIGURATION,
        kinds.TOOL,
        kinds.DATASOURCE,
        kinds.FUNCTION,
        kinds.EMAIL_CONNECTION,
        kinds.API_SERVICE,
        kinds.LLM_CONFIG,
    }
    assert named <= looked_up


def model(ids, namespace):
    return {
        'provider': 'rootflo',
        'model_id': str(ids[LlmInferenceConfig, namespace]),
    }


def agent_yaml(ids, namespace):
    """An agent that uses everything of one namespace, in every way it can."""
    return yaml.safe_dump(
        {
            'agent': {
                'name': 'x',
                'model': model(ids, namespace),
                'tools': [
                    f'function_{namespace}',
                    f'api{namespace}_get',
                    {
                        'name': 'datasource_execute_query',
                        'prefilled_params': {
                            'datasource_id': str(ids[Datasource, namespace])
                        },
                    },
                    {
                        'name': 'fetch_configuration',
                        'prefilled_params': {'namespace': namespace, 'key': 'k'},
                    },
                ],
            }
        }
    )


def workflow_yaml(ids, namespace):
    return yaml.safe_dump(
        {
            'arium': {
                'agents': [
                    {'name': f'{namespace}/x@1'},
                    {'name': 'inline', 'model': model(ids, namespace)},
                    {'name': 'embedded', 'yaml_config': agent_yaml(ids, namespace)},
                ],
                'ariums': [{'name': f'{namespace}/x'}],
                'routers': [{'name': 'r', 'model': model(ids, namespace)}],
            }
        }
    )


def crud(service_class, namespaces, **repositories):
    service = object.__new__(service_class)
    # What comes after the check, so that a build is never reached before it
    service._validate_yaml_content = AsyncMock(side_effect=Saved)
    service.namespace_service = namespaces
    for name, value in repositories.items():
        setattr(service, name, value)
    return service


@pytest.fixture
def save(repository, ids, namespaces):
    """Create or update an agent or workflow of ``owner`` that uses ``uses``."""

    async def save(kind, action, owner, uses):
        if kind == 'agent':
            service = crud(
                AgentCrudService, namespaces, agent_repository=repository(Agent)
            )
            content = agent_yaml(ids, uses)
            if action == 'create':
                await service.create_agent('new', owner, content, [])
            await service.update_agent(ids[Agent, owner], content, [])
        service = crud(
            WorkflowCrudService, namespaces, workflow_repository=repository(Workflow)
        )
        content = workflow_yaml(ids, uses)
        if action == 'create':
            await service.create_workflow('new', owner, content)
        await service.update_workflow(ids[Workflow, owner], content)

    return save


ACTIONS = [
    (kind, action) for kind in ('agent', 'workflow') for action in ('create', 'update')
]


@pytest.mark.parametrize('kind, action', ACTIONS)
@pytest.mark.parametrize('owner, uses', [('a', 'a'), ('default', 'default')])
async def test_what_may_be_saved(kind, action, owner, uses, save):
    start_enforcement('enforce')
    with use_scope(WHOLE), pytest.raises(Saved):
        await save(kind, action, owner, uses)


@pytest.mark.parametrize('kind, action', ACTIONS)
@pytest.mark.parametrize(
    'owner, uses', [('a', 'b'), ('a', 'default'), ('default', 'a')]
)
async def test_what_may_not_be_saved(kind, action, owner, uses, save, caplog):
    """Asked by someone who sees everything, as the console does."""
    start_enforcement('enforce')
    with use_scope(WHOLE), pytest.raises(AccessDenied) as refused:
        await save(kind, action, owner, uses)

    assert refused.value.decision.status_code == 400
    # Every one of them, not only the first
    listed = str(refused.value).split(': ', 1)[1].split(', ')
    assert len(listed) == (5 if kind == 'agent' else 9)

    start_enforcement('report')
    with use_scope(WHOLE), pytest.raises(Saved):
        await save(kind, action, owner, uses)
    assert 'namespace_would_refuse mode=report' in caplog.text


@pytest.mark.parametrize('kind', ['agent', 'workflow'])
@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_one_in_default_is_not_edited_from_a(kind, mode, save):
    """Such an edit writes only the file, which no database check sees. Whoever
    names a namespace means what is in it, in every mode."""
    start_enforcement(mode)
    with use_scope(A), pytest.raises(ResourceNotFound):
        await save(kind, 'update', 'default', 'default')


async def test_unreadable_yaml_is_left_to_validation(repository, ids, namespaces):
    start_enforcement('enforce')
    service = crud(AgentCrudService, namespaces, agent_repository=repository(Agent))
    with use_scope(A), pytest.raises(Saved):
        await service.create_agent('new', 'a', 'agent: [', [])


@pytest.mark.parametrize(
    'uses, allowed', [('a', True), ('default', False), ('b', False)]
)
async def test_a_routers_model_is_checked_before_it_is_loaded(
    uses, allowed, repository, ids, namespaces
):
    """Whoever runs it."""
    start_enforcement('enforce')
    service = WorkflowInferenceService(
        cloud_storage_manager=Mock(),
        cache_manager=Mock(),
        bucket_name='bucket',
        workflow_repository=repository(Workflow),
        tool_loader=Mock(),
        agent_inference_service=Mock(
            get_rootflo_llm_config=AsyncMock(side_effect=Saved)
        ),
        namespace_service=namespaces,
    )
    content = yaml.safe_dump({'arium': {'routers': [{'model': model(ids, uses)}]}})

    with use_scope(WHOLE), run_scope('ns-a'):
        with pytest.raises(Saved if allowed else AccessDenied):
            await service.create_workflow_from_yaml(content, 'w', namespace='ns-a')


@pytest.mark.parametrize(
    'owner, uses, allowed',
    [
        ('a', 'a', True),
        ('a', 'default', False),
        ('a', 'b', False),
        ('default', 'a', False),
    ],
)
async def test_chatbots_and_their_model(
    owner, uses, allowed, repository, ids, namespaces
):
    start_enforcement('enforce')
    service = ChatbotService(
        repository(Chatbot),
        Mock(
            id_of=namespaces.id_of,
            get_or_create_namespace=AsyncMock(side_effect=Saved),
        ),
        Mock(get_config=AsyncMock(return_value={'id': 'x'})),
    )
    llm = ids[LlmInferenceConfig, uses]
    with use_scope(WHOLE):
        with pytest.raises(Saved if allowed else AccessDenied):
            await service.create_chatbot('new', owner, 'prompt', llm)
        update = service.update_chatbot(ids[Chatbot, owner], llm_config_id=llm)
        if allowed:
            assert (await update)['llm_config_id'] == str(llm)
        else:
            with pytest.raises(AccessDenied):
                await update


@pytest.mark.parametrize(
    'owner, uses, bad', [('a', 'a', 0), ('a', 'default', 4), ('a', 'b', 4)]
)
async def test_voice_agents_and_their_configs(owner, uses, bad, repository, ids):
    start_enforcement('enforce')
    found = Mock(get_config=AsyncMock(return_value={'id': 'x'}))
    service = VoiceAgentService(
        voice_agent_repository=repository(VoiceAgent),
        telephony_config_service=found,
        tts_config_service=found,
        stt_config_service=found,
        llm_config_repository=repository(LlmInferenceConfig),
        cache_manager=Mock(),
        tts_generator_service=Mock(),
        cloud_storage_manager=Mock(),
        voice_agent_bucket='bucket',
        cache_invalidator=AsyncMock(),
    )
    used = {
        'llm_config_id': ids[LlmInferenceConfig, uses],
        'tts_config_id': ids[TtsConfig, uses],
        'stt_config_id': ids[SttConfig, uses],
        'telephony_config_id': ids[TelephonyConfig, uses],
    }
    with use_scope(WHOLE):
        if not bad:
            assert await service._validate_foreign_keys(
                **used, namespace=NAMESPACES[owner]
            ) == (True, None)
            return
        with pytest.raises(AccessDenied) as refused:
            await service.update_agent(ids[VoiceAgent, owner], **used)
    assert str(refused.value).count('_config_id') == bad


async def test_a_new_voice_agent_is_held_to_where_it_will_go(repository, ids):
    start_enforcement('enforce')
    service = object.__new__(VoiceAgentService)
    service._validate_foreign_keys = AsyncMock(side_effect=Saved)
    config = uuid.uuid4()
    # Without a namespace it goes nowhere, so nothing is looked up or stored.
    for scope, outcome, checks in ((A, Saved, 1), (WHOLE, AccessDenied, 0)):
        service._validate_foreign_keys.reset_mock()
        with use_scope(scope), pytest.raises(outcome):
            await service.create_agent(
                name='new',
                description=None,
                llm_config_id=config,
                tts_config_id=config,
                stt_config_id=config,
                telephony_config_id=config,
                system_prompt='x',
                conversation_config=None,
                welcome_message='x',
                tts_voice_ids={},
            )
        assert service._validate_foreign_keys.await_count == checks
        if checks:
            assert service._validate_foreign_keys.await_args.args[-1] == 'ns-a'


@pytest.mark.parametrize(
    'owner, uses, allowed',
    [
        ('a', 'a', True),
        ('a', 'default', False),
        ('a', 'b', False),
        ('default', 'a', False),
    ],
)
async def test_a_tool_and_the_voice_agent_it_is_attached_to(
    owner, uses, allowed, repository, ids
):
    start_enforcement('enforce')
    associations = MagicMock(
        find_one=AsyncMock(return_value=None), create=AsyncMock(side_effect=Saved)
    )
    service = ToolService(
        repository(VoiceAgentTool),
        associations,
        Mock(get_str=Mock(return_value=None)),
        AsyncMock(),
        repository(VoiceAgent),
    )
    payload = SimpleNamespace(
        tool_id=ids[VoiceAgentTool, uses],
        is_enabled=True,
        config_overrides=None,
        priority=1,
    )
    with use_scope(WHOLE), pytest.raises(Saved if allowed else AccessDenied):
        await service.attach_tool_to_agent(ids[VoiceAgent, owner], payload)


@pytest.fixture
def jobs(db_client, repository):
    service = object.__new__(ScheduledJobService)
    service.db_client = db_client
    service.scheduled_job_repository = repository(ScheduledJob)
    service._validate_email_connection = AsyncMock()
    return service


@pytest.mark.parametrize('uses, bad', [('a', 0), ('default', 3), ('b', 3)])
async def test_scheduled_jobs(uses, bad, jobs, ids):
    start_enforcement('enforce')
    datasource = str(ids[Datasource, uses])
    payload = {
        'datasource_id': datasource,
        'email_connection_id': str(ids[EmailConnection, uses]),
        'queries': [{'query_id': 'q'}, {'query_id': 'r', 'datasource_id': datasource}],
    }

    async def create():
        await jobs.create_job('email_dynamic_query', '0 0 * * *', 'UTC', payload, 1)

    async def update():
        # Compared with the job's namespace, not with where a new one would go
        with use_scope(WHOLE):
            await jobs.update_job(str(ids[ScheduledJob, 'a']), payload=payload)

    for save in (create, update):
        with use_scope(A):
            if not bad:
                await save()
                continue
            with pytest.raises(AccessDenied) as refused:
                await save()
        assert str(refused.value).count(' (') == bad


async def test_a_job_in_default_may_not_use_a_datasource_of_a(jobs, ids):
    start_enforcement('enforce')
    payload = {
        'datasource_id': str(ids[Datasource, 'a']),
        'queries': [{'query_id': 'q'}],
    }
    with use_scope(narrowed_to('default')), pytest.raises(
        AccessDenied, match='queries'
    ):
        await jobs.create_job('scheduled_query', '0 0 * * *', 'UTC', payload, 1)
