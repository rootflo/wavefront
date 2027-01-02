"""Who owns a thing, found by the way documents and storage paths name it."""

import uuid

import pytest
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.knowledge_bases import KnowledgeBase
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.models.namespace import Namespace, NamespaceOldName
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.namespace_owners import _BY_ID, find_file_owner, find_owners
from flo_testing.db import insert_minimal_row


@pytest.fixture
def save(test_session):
    async def save(model, **values):
        values.setdefault('id', uuid.uuid4())
        if model is not MessageProcessors:
            values.pop('source', None)
        if model is KnowledgeBase:
            values['type'] = 'text'
        async with test_session() as session:
            await insert_minimal_row(session, model.__table__, **values)
            await session.commit()
        return str(values['id'])

    return save


@pytest.mark.parametrize('kind', sorted(set(_BY_ID) - {'api_service'}))
async def test_every_kind_is_found_by_id(kind, save, test_session):
    mine = (kind, await save(_BY_ID[kind], namespace='a'))

    found = await find_owners(test_session, [mine, (kind, str(uuid.uuid4()))])

    assert found == {mine: {'a'}}


async def test_what_is_deleted_or_not_an_id_does_not_exist(save, test_session):
    deleted = await save(LlmInferenceConfig, namespace='a', is_deleted=True)

    assert not await find_owners(
        test_session, [('llm_config', deleted), ('llm_config', 'not-a-uuid')]
    )


async def test_two_spellings_of_one_id(save, test_session):
    id = await save(Datasource, namespace='a')
    references = [('datasource', id), ('datasource', id.upper())]

    owners = await find_owners(test_session, references)

    assert owners == dict.fromkeys(references, {'a'})


async def test_what_is_named_by_namespace_and_name(test_session):
    async with test_session() as session:
        session.add(Namespace(id='ns-b', name='b'))
        await session.flush()
        session.add(NamespaceOldName(name='was-b', namespace_id='ns-b'))
        await session.commit()
    references = [
        ('workflow', 'b/y'),
        ('agent', 'was-b/x'),
        ('agent', 'ns-b/x'),
        ('configuration', 'unknown/k'),
    ]

    owners = await find_owners(test_session, references)

    assert list(owners.values()) == [{'ns-b'}, {'ns-b'}, {'ns-b'}, {'unknown'}]


async def test_a_tool_is_a_function_or_a_service(save, test_session):
    """Also both: which one an agent gets depends on the namespace it is in."""
    await save(MessageProcessors, name='crm_lookup', source='1', namespace='a')
    await save(MessageProcessors, name='crm_lookup', source='2', namespace='c')
    await save(ApiServices, id='crm', namespace='b')

    owners = await find_owners(
        test_session,
        [
            ('tool', 'crm_lookup'),
            ('tool', 'crm_other'),
            ('tool', 'crm'),
            ('tool', 'nope_x'),
        ],
    )

    assert owners == {
        ('tool', 'crm_lookup'): {'a', 'b', 'c'},
        ('tool', 'crm_other'): {'b'},
    }


async def test_files_in_the_application_bucket(save, test_session):
    datasource = await save(Datasource, namespace='a')
    run = await save(AsyncAgenticExecution, namespace='a')
    kb = await save(KnowledgeBase, namespace='b')
    function = await save(MessageProcessors, namespace='b', source='f.yaml')
    # A copy of it, with a file of its own.
    await save(
        MessageProcessors,
        id=function,
        namespace='a',
        source='g.yaml',
        is_original=False,
    )
    voice = await save(VoiceAgent, namespace='a')
    await save(ApiServices, id='crm', namespace='b')
    expected = {
        'agents/a/x/1.yaml': 'a',
        'workflows/b/x/2.yaml': 'b',
        f'executions/agents/{uuid.uuid4()}/{run}/output.json': 'a',
        f'executions/agents/{uuid.uuid4()}/{run}/inputs/0_x.pdf': 'a',
        f'kb_{kb}/doc/file.pdf': 'b',
        'message_processors/v1/f.yaml': 'b',
        'message_processors/v1/g.yaml': 'a',
        'message_processors/v1/h.yaml': None,
        f'voice_agents/{voice}.mp3': 'a',
        'api_services/crm.yaml': 'b',
        f'dynamic_query/v2/{datasource}/q.yaml': 'a',
        f'dynamic_query_exports/{datasource}/x.csv': 'a',
    }

    found = {path: await find_file_owner(test_session, path) for path in expected}

    assert found == expected


COPIED = {
    'knowledge_base': (KnowledgeBase, 'kb_{}/doc/file.pdf'),
    'voice_agent': (VoiceAgent, 'voice_agents/{}.mp3'),
    'api_service': (ApiServices, 'api_services/{}.yaml'),
    'datasource': (Datasource, 'dynamic_query/v2/{}/q.yaml'),
}


@pytest.mark.parametrize('kind', COPIED)
async def test_the_files_of_a_copy_are_in_its_own_folder(kind, save, test_session):
    model, path = COPIED[kind]
    id = 'crm' if kind == 'api_service' else uuid.uuid4()
    path = path.format(id)
    await save(model, id=id, namespace='a')
    await save(model, id=id, namespace='b', is_original=False)

    async def owner(path):
        return await find_file_owner(test_session, path)

    assert await find_owners(test_session, [(kind, str(id))]) == {
        (kind, str(id)): {'a', 'b'}
    }
    assert await owner(path) == 'a'
    assert await owner(f'namespaces/b/{path}') == 'b'
    # The original has none there, and neither has a namespace without a copy.
    assert await owner(f'namespaces/a/{path}') is None
    assert await owner(f'namespaces/c/{path}') is None
    assert await owner(f'namespaces/b/namespaces/b/{path}') is None


async def test_an_old_query_file_belongs_to_the_datasource_that_records_it(
    test_session,
):
    async with test_session() as session:
        for path, namespaces in (('x', ['a']), ('y', ['a', 'a']), ('z', ['a', 'b'])):
            for namespace in namespaces:
                id = uuid.uuid4()
                await insert_minimal_row(
                    session, Datasource.__table__, id=id, namespace=namespace
                )
                await insert_minimal_row(
                    session,
                    DynamicQueryYaml.__table__,
                    name=path,
                    datasource_id=id,
                    namespace=namespace,
                    file_path=f'dynamic_query/v1/{path}.yaml',
                )
        await session.commit()

    async def owner(name):
        return await find_file_owner(test_session, f'dynamic_query/v1/{name}.yaml')

    assert await owner('x') == 'a'
    assert await owner('y') == 'a'
    assert await owner('z') is None
    assert await owner('unknown') is None


@pytest.mark.parametrize(
    'path',
    [
        '',
        '/agents/a/x/1.yaml',
        'agents/a/../b/x/1.yaml',
        'agents//a/x/1.yaml',
        'agents/a/./x/1.yaml',
        'agents/a',
        # Of `old/ns`, or of `old` with an agent called `ns/x`
        'agents/old/ns/x/1.yaml',
        'executions/agents',
        'scheduled_query_reports/1/x.xlsx',
        'something/else',
        'kb_',
    ],
)
async def test_paths_that_belong_to_nobody(path, test_session):
    assert await find_file_owner(test_session, path) is None
