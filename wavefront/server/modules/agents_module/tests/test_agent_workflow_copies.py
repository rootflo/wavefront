"""One agent or workflow id in two namespaces, with different content.

``ns-a`` has the original and ``ns-b`` a copy. What runs for ``ns-b`` reads and
changes the copy, and never the original.
"""

import contextlib
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.agent_inference_service import _seen_from
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
)
from agents_module.services.workflow_crud_service import WorkflowCrudService
from agents_module.utils import cache_utils
from agents_module.utils.agent_utils import get_agent_yaml_key
from agents_module.utils.entity_model import WORKFLOW
from agents_module.utils.save_lock import held_in_place
from agents_module.utils.workflow_utils import get_workflow_yaml_key
from agents_module.utils.workflow_reference_utils import (
    extract_inline_agent_definitions,
    extract_rootflo_router_models,
    inline_subworkflow_references,
)
from authz_module.scope import narrowed_to, seen_from, use_scope, working_namespace
from common_module.errors import ResourceNotFound
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_ai.tool.base_tool import Tool
from flo_testing.db import insert_minimal_row
from namespaces_module.services.namespace_service import NamespaceService
from sqlalchemy import select

ID = uuid.uuid4()
A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
ORIGINAL, COPY = 'agent: original\n', 'agent: copy\n'

KINDS = {
    'agent': (Agent, AgentVersion, get_agent_yaml_key),
    'workflow': (Workflow, WorkflowVersion, get_workflow_yaml_key),
}


class FakeCache:
    def __init__(self):
        self.data = {}

    async def read_through(self, key, loader, *, ttl):
        if key not in self.data:
            value = await loader()
            if value is None:
                return None
            self.data[key] = value
        return self.data[key]

    @contextlib.asynccontextmanager
    async def invalidating(self, *keys):
        for key in keys:
            self.data.pop(key, None)
        yield
        for key in keys:
            self.data.pop(key, None)


class FakeStorage:
    def __init__(self):
        self.files = {}
        self.broken = False

    def read_file(self, bucket, key):
        return self.files[key]

    def save_small_file(self, *, file_content, bucket_name, key, **_):
        if self.broken:
            raise RuntimeError('storage down')
        self.files[key] = file_content

    def delete_file(self, bucket, key):
        self.files.pop(key, None)


@pytest.fixture
async def insert(test_session):
    async with test_session() as session:
        session.add_all([Namespace(id=f'ns-{n}', name=n) for n in ('a', 'b')])
        await session.commit()

    async def insert(model, **values):
        async with test_session() as session:
            await insert_minimal_row(session, model.__table__, **values)
            await session.commit()

    return insert


class Thing:
    """One agent or workflow id, with its service, rows and files."""

    def __init__(self, kind, insert, db_client, session):
        self.kind, self.insert, self.session = kind, insert, session
        self.model, self.version_model, self.key = KINDS[kind]
        self.parent = getattr(self.version_model, f'{kind}_id')
        self.cache, self.storage = FakeCache(), FakeStorage()
        repositories = {
            f'{kind}_repository': SQLAlchemyRepository(self.model, db_client),
            f'{kind}_version_repository': SQLAlchemyRepository(
                self.version_model, db_client
            ),
            'namespace_service': NamespaceService(
                SQLAlchemyRepository(Namespace, db_client)
            ),
            'cloud_storage_manager': self.storage,
            'cache_manager': self.cache,
            'bucket_name': 'bucket',
        }
        if kind == 'agent':
            self.service = AgentCrudService(
                message_processor_repository=Mock(),
                message_processor_bucket_name='processors',
                **repositories,
            )
        else:
            self.service = WorkflowCrudService(
                agent_crud_service=Mock(), tool_loader=Mock(), **repositories
            )
        self.service._validate_yaml_content = AsyncMock()

    async def add(self, namespace, content, is_original=False):
        await self.insert(
            self.model,
            id=ID,
            name='x',
            namespace=namespace,
            is_original=is_original,
            current_version=1,
        )
        for version in (1, 2):
            await self.insert(
                self.version_model,
                **{f'{self.kind}_id': ID},
                namespace=namespace,
                version=version,
                is_deleted=False,
            )
            self.storage.files[self.key(namespace, 'x', version)] = (
                f'{content}v: {version}\n'.encode()
            )

    async def state(self, namespace):
        """Everything that one of the two has: row, versions and files."""
        async with self.session() as session:
            row = await session.scalar(
                select(self.model).filter_by(id=ID, namespace_id=namespace)
            )
            versions = await session.scalars(
                select(self.version_model)
                .where(self.parent == ID)
                .where(self.version_model.namespace_id == namespace)
            )
            return (
                row and row.current_version,
                sorted((v.version, v.is_deleted) for v in versions),
                sorted(
                    (key, value)
                    for key, value in self.storage.files.items()
                    if f'{namespace}' in key
                ),
            )

    def call(self, name, *args, **kwargs):
        name = name.replace('X', self.kind)
        return getattr(self.service, name)(ID, *args, **kwargs)

    async def update(self, content, **kwargs):
        args = ([],) if self.kind == 'agent' else ()
        return await self.call('update_X', content, *args, **kwargs)


@pytest.fixture(params=['agent', 'workflow'])
async def thing(request, insert, db_client, test_session):
    thing = Thing(request.param, insert, db_client, test_session)
    await thing.add('ns-a', ORIGINAL, is_original=True)
    return thing


async def read(thing, scope, **kwargs):
    with use_scope(scope):
        return (await thing.call('get_X', **kwargs))['yaml_content']


async def test_each_namespace_reads_its_own_also_from_a_warm_cache(thing):
    await thing.add('ns-b', COPY)

    assert await read(thing, A) == f'{ORIGINAL}v: 1\n'
    assert await read(thing, B) == f'{COPY}v: 1\n'
    assert await read(thing, B, version=2) == f'{COPY}v: 2\n'
    assert await read(thing, A) == f'{ORIGINAL}v: 1\n'


async def test_a_copy_made_while_the_id_is_cached_is_seen_once_cleared(thing):
    assert await read(thing, B) == f'{ORIGINAL}v: 1\n'
    await thing.add('ns-b', COPY)
    key = getattr(cache_utils, f'get_{thing.kind}_by_id_cache_key')(ID)
    async with thing.cache.invalidating(key):
        pass

    assert await read(thing, B) == f'{COPY}v: 1\n'


async def test_changing_a_copy_leaves_the_original(thing):
    await thing.add('ns-b', COPY)
    original = await thing.state('ns-a')

    with use_scope(B):
        await thing.update('new: 1\n', create_new_version=True)
        await thing.call('promote_X_version', 3)
        await thing.update('new: 2\n', version=2)
        await thing.call('delete_X_version', 1)
        listed = await thing.call('list_X_versions')

    assert [v['version'] for v in listed] == [2, 3]
    assert await thing.state('ns-a') == original
    current, versions, files = await thing.state('ns-b')
    assert current == 3
    assert versions == [(1, True), (2, False), (3, False)]
    assert dict(files)[thing.key('ns-b', 'x', 3)] == b'new: 1\n'


async def test_a_failed_upload_removes_only_the_new_version_of_the_copy(thing):
    await thing.add('ns-b', COPY)
    before = [await thing.state('ns-a'), await thing.state('ns-b')]
    thing.storage.broken = True

    with use_scope(B), pytest.raises(RuntimeError):
        await thing.update('new: 1\n', create_new_version=True)

    assert [await thing.state('ns-a'), await thing.state('ns-b')] == before


async def test_deleting_a_copy_twice_leaves_the_original(thing):
    await thing.add('ns-b', COPY)
    original = await thing.state('ns-a')

    with use_scope(B):
        assert await thing.call('delete_X')
        with pytest.raises(ResourceNotFound):
            await thing.call('delete_X')

    assert await thing.state('ns-a') == original
    assert await thing.state('ns-b') == (None, [], [])


async def test_a_save_that_names_the_original_holds_the_copy(insert, test_session):
    for namespace, is_original in (('ns-a', True), ('ns-b', False)):
        await insert(
            Workflow,
            id=ID,
            name='x',
            namespace=namespace,
            is_original=is_original,
            current_version=1,
        )
    names_the_original = 'arium: {ariums: [{name: a/x}]}\n'

    async with held_in_place(test_session, WORKFLOW, ID, 'ns-b', names_the_original):
        pass


@pytest.mark.parametrize('entity_type', ['agent', None])
async def test_the_runs_of_an_id_are_those_of_the_one_meant(
    entity_type, insert, db_client
):
    for namespace, is_original in (('ns-a', True), ('ns-b', False)):
        await insert(
            Agent,
            id=ID,
            name='x',
            namespace=namespace,
            is_original=is_original,
            current_version=1,
        )
    runs = {}
    for namespace in ('ns-a', 'ns-b', 'ns-c', None):
        runs[namespace] = uuid.uuid4()
        await insert(
            AsyncAgenticExecution,
            id=runs[namespace],
            entity_type='agent',
            entity_id=ID,
            namespace=namespace,
            status='completed',
        )
    service = AsyncAgenticExecutionService(
        async_agentic_execution_repository=SQLAlchemyRepository(
            AsyncAgenticExecution, db_client
        ),
        cloud_storage_manager=Mock(),
        cache_manager=Mock(),
        executions_bucket='bucket',
        celery_client=Mock(),
    )

    async def listed(scope):
        with use_scope(scope):
            results, total = await service.list_executions(
                entity_id=ID, entity_type=entity_type
            )
        assert total == len(results)
        return {result.id for result in results}

    assert await listed(B) == {runs['ns-b']}
    assert await listed(A) == {runs['ns-a'], runs['ns-c'], runs[None]}


async def test_a_tool_follows_links_from_its_agents_namespace():
    async def function():
        return working_namespace()

    tool = Tool(name='t', description='d', function=function, parameters={})
    own = _seen_from(tool, 'ns-b')

    with use_scope(A):
        assert await own.function() == 'ns-b'
        with seen_from('ns-a'):
            assert await own.function() == 'ns-b'
        assert await tool.function() == 'ns-a'


async def test_a_subworkflows_definitions_keep_their_namespace():
    inner = """
arium:
  agents:
    - {name: theirs, job: x}
  routers:
    - {name: r, model: {provider: rootflo, model_id: m}}
  workflow: {start: theirs, edges: [{from: theirs, to: [end]}], end: [theirs]}
"""
    arium = {
        'agents': [{'name': 'ours', 'job': 'x'}],
        'ariums': [{'name': 'b/sub'}],
        'workflow': {'start': 'ours', 'edges': [], 'end': ['ours']},
    }
    origins = {}

    inlined = await inline_subworkflow_references(
        arium, AsyncMock(return_value=inner), origins=origins
    )

    # By what the builder is handed, which has to be the very same objects.
    definitions = dict(extract_inline_agent_definitions(inlined))
    (router_model,) = extract_rootflo_router_models(inlined)
    assert origins[id(definitions['theirs'])] == 'b'
    assert origins[id(router_model)] == 'b'
    assert id(definitions['ours']) not in origins
