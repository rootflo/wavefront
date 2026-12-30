"""Copies stand on their own: everything works with them after the originals are gone,
and nothing that is done to them reaches the originals while those are there.

All of apple's things are copied to pear once, by the route that does it. Each test
starts with that, with or without apple.
"""

import asyncio
import re

import namespace_app
import pytest
from db_repo_module.database.base import Base
from db_repo_module.models.namespace import Namespace
from flo_testing.db import _database_url
from namespace_seeds import (
    A,
    BUCKET,
    documents,
    namespace_id,
    seed,
)
from namespaces_module import enforcement
from route_check import (
    ME,
    Caller,
    ids_and_cases,
    shows,
    works,
)
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_copying import EVERYTHING, columns, copy, execute, of
from test_every_route import CASES
from test_moving import C

# Stays behind, so there is nothing to call these routes with.
NOT_COPIED = {
    'audit_batch',
    'audit_log',
    'audit_request',
    'chat',
    'email',
    'failed_run',
    'job',
    'new_run',
    'notification',
    'number',
    'run',
    'url_of_run_output',
}

# What shows only that.
EMPTY = re.compile(
    r'/(agentic-executions|chat-sessions|datasource-audit-logs|email-connections'
    r'|guardrails/policies|guardrails/policies/{namespace}|notifications'
    r'|scheduled-jobs)$'
)


# Apple's files, without those in the customer's own bucket: both open that.
OUR_FILES = {path: body for path, body in documents(A).items() if path[0] == BUCKET}


async def delete_apple(connection):
    """All rows that say they are apple's, and what is below them."""
    await connection.execute(text('SET LOCAL session_replication_role = replica'))
    for table in Base.metadata.tables:
        if 'namespace' in columns(table):
            await connection.execute(
                text(f'DELETE FROM "{table}" WHERE namespace = :apple'),
                {'apple': namespace_id(A)},
            )
    await connection.execute(
        text(
            'DELETE FROM knowledge_base_embeddings WHERE document_id NOT IN '
            '(SELECT id FROM knowledge_base_documents)'
        )
    )
    await connection.execute(text("DELETE FROM namespaces WHERE name = 'apple'"))


async def fill(floware, url, files, with_apple):
    engine = create_async_engine(url)
    enforcement.start_enforcement('off')
    async with engine.begin() as connection:
        await connection.execute(insert(Namespace).values(id=namespace_id(C), name=C))
    await execute(
        engine, "UPDATE knowledge_base_documents SET index_status = 'COMPLETE'"
    )
    factory = async_sessionmaker(autocommit=False, bind=engine)
    async with namespace_app.running(floware, factory, files) as world:
        await copy(world, EVERYTHING)

    renamed = {}
    for table in ('knowledge_base_documents', 'dynamic_query_yaml'):
        new = {
            row.get('file_name', row['name' if 'name' in row else 'id']): row
            for row in await of(engine, table, C)
        }
        for row in await of(engine, table, A):
            copied = new[row.get('file_name', row.get('name'))]
            renamed[row['file_path']] = copied['file_path']
            if 'id' in row:
                renamed[str(row['id'])] = str(copied['id'])
    if not with_apple:
        async with engine.begin() as connection:
            await delete_apple(connection)
        for path in OUR_FILES:
            del files[path]
    await engine.dispose()
    return renamed


@pytest.fixture(scope='module')
def template(request, floware, make_template, postgres_template):
    """The database and the files, and what is called something else in the copies."""
    name, files = make_template(request.param, seed), documents(A)
    url = _database_url(postgres_template, name)
    renamed = asyncio.run(fill(floware, url, files, request.param == 'with_originals'))
    return name, files, renamed


@pytest.fixture
def seeded_database(template):
    return template[0]


@pytest.fixture
def files(template):
    return dict(template[1])


class PearCaller(Caller):
    """Calls about the copies with what the seeds call the originals."""

    def __init__(self, *args, renamed):
        super().__init__(*args)
        self.renamed = {
            **renamed,
            # Where a name or a path has the namespace in it.
            f'{A}/{A}-': f'{C}/{A}-',
            f'{C}-model': f'{A}-model',
            f'agents/{namespace_id(A)}/': f'agents/{namespace_id(C)}/',
        }

    def filled(self, value, whose):
        def rename(value):
            if isinstance(value, str):
                for old, new in self.renamed.items():
                    value = value.replace(old, new)
                return value
            if isinstance(value, dict):
                return {rename(key): rename(each) for key, each in value.items()}
            if isinstance(value, (list, tuple)):
                return type(value)(map(rename, value))
            return value

        filled = super().filled(value, whose)
        return rename(filled)


def modes_and_cases():
    for each in ids_and_cases(CASES):
        route, case = each.values
        if case.exempt or not NOT_COPIED.isdisjoint(case.things()):
            continue
        for mode in ('off', 'report', 'enforce'):
            yield pytest.param(mode, route, case, id=f'{mode}: {each.id}')


async def call_with_copies(world, database, template, route, case):
    call = PearCaller(world, route, case, database, renamed=template[2])
    return call, await call.call(C, {'': A, ME: C, 'namespace': C, 'namespace_id': C})


@pytest.mark.parametrize('template', ['copies'], indirect=True)
@pytest.mark.parametrize('mode, route, case', modes_and_cases())
async def test_every_route(world, database, template, route, case):
    call, answer = await call_with_copies(world, database, template, route, case)

    assert works(case, answer), f'{answer.status_code} {answer.text[:1000]}'
    if call.method == 'GET' and not case.says_nothing and not EMPTY.search(route):
        assert shows(answer.text, A), f'Nothing of its own: {answer.text[:1000]}'


async def rows_of(database, ns):
    """All that is in a namespace, and the embeddings of its documents."""
    found = {
        table: sorted(map(repr, await of(database, table, ns)))
        for table in Base.metadata.tables
        if 'namespace' in columns(table)
    }
    async with database.connect() as connection:
        embeddings = await connection.execute(
            text(
                'SELECT * FROM knowledge_base_embeddings WHERE document_id IN '
                '(SELECT id FROM knowledge_base_documents WHERE namespace = :ns)'
            ),
            {'ns': namespace_id(ns)},
        )
        return {**found, 'embeddings': sorted(map(repr, embeddings))}


# Sends what is there already, deletes a policy that is not copied, and changes rows
# in the customer's database.
LEAVES_NO_TRACE = re.compile(
    r'^PATCH .*/chatbots/|^DELETE .*/guardrails/policies/|^PATCH .*/resources/update$'
)


def changes():
    for each in modes_and_cases():
        mode, route, _ = each.values
        if mode == 'enforce' and not route.startswith('GET '):
            yield each


@pytest.mark.parametrize('template', ['with_originals'], indirect=True)
@pytest.mark.parametrize('mode, route, case', changes())
async def test_the_originals_stay_as_they_are(world, database, template, route, case):
    apples = await rows_of(database, A)
    pears, files = await rows_of(database, C), dict(world.files)

    call, answer = await call_with_copies(world, database, template, route, case)

    assert works(case, answer), f'{answer.status_code} {answer.text[:1000]}'
    assert await rows_of(database, A) == apples
    assert {path: world.files.get(path) for path in OUR_FILES} == OUR_FILES
    if call.method != 'POST' and not LEAVES_NO_TRACE.search(route):
        assert (await rows_of(database, C), world.files) != (pears, files)
