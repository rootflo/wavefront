"""Copying things to another namespace, through all of floware.

In ``off`` unless a test says otherwise: that is when things get copied.
"""

import asyncio
import uuid

import pytest
from common_module.call_processing_cache import CallProcessingCacheInvalidator
from db_repo_module.cache.cache_manager import CacheUnavailableError
from db_repo_module.database.base import Base
from db_repo_module.ownership import COPYABLE, KEYED_CHILDREN
from floware.namespace_move.copy_check import COPYABLE_KINDS
from floware.namespace_move.files import DefinitionFiles
from namespace_seeds import A, B, BUCKET, USER_ID, name_of, namespace_id, stored_path
from namespaces_module import enforcement
from route_check import HEADER
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from test_moving import (  # noqa: F401 (off is a fixture)
    ALL,
    C,
    MODEL,
    THINGS,
    V1,
    execute,
    move,
    named,
    off,
    problems,
    reloaded,
    tables,
    told,
)

# What the seeds call one of each kind that can be copied.
ONE_OF_EACH = {
    kind: name for kind, name in THINGS.items() if kind in COPYABLE_KINDS
} | {'configuration': 'configuration'}
# The table of each, and everything of apple's that can be copied.
TABLES = {
    'datasource': 'datasource',
    'knowledge_base': 'knowledge_bases',
    'llm_config': 'llm_inference_config',
    'voice_agent': 'voice_agents',
    'voice_tool': 'voice_agent_tools',
    'tts_config': 'tts_configs',
    'stt_config': 'stt_configs',
    'telephony_config': 'telephony_configs',
    'function': 'message_processors',
    'api_service': 'api_services',
    'secret': 'secrets',
    'oauth_app': 'oauth_apps',
    'chatbot': 'chatbots',
    'agent': 'agents',
    'workflow': 'workflows',
    'configuration': 'agentic_configurations',
}
EVERYTHING = [
    *((kind, name) for kind, name in ALL if kind in COPYABLE_KINDS),
    ('configuration', 'configuration'),
]
CHILDREN = {*KEYED_CHILDREN, 'knowledge_base_embeddings'} - {'chat_sessions'}
# What a copy has of its own.
OWN = {'namespace', 'is_original', 'created_at', 'updated_at'}


def the_id(kind, name):
    # A configuration's id is not its key, which the seeds call it by.
    return (
        name_of('bare_configuration', A)
        if kind == 'configuration'
        else name_of(name, A)
    )


def items(things, ns=A):
    return [
        {'kind': kind, 'id': str(uuid.UUID(id)) if kind == 'configuration' else id}
        | ({'namespace': ns} if ns else {})
        for kind, id in ((kind, the_id(kind, name)) for kind, name in things)
    ]


async def copy(
    world,
    things,
    target=C,
    dry_run=False,
    with_uses=False,
    status=200,
    headers=None,
    ns=A,
):
    response = await world.client.post(
        f'{V1}/namespaces/{target}/copy',
        json={
            'items': items(things, ns),
            'with_uses': with_uses,
            'dry_run': dry_run,
        },
        headers=headers,
    )
    assert response.status_code == status, response.text
    answer = response.json()
    return answer['data']['data'] if status == 200 else answer['data']


async def found(database, table, where='TRUE', **values):
    async with database.connect() as connection:
        rows = await connection.execute(
            text(f'SELECT * FROM "{table}" WHERE {where}'), values
        )
        return [dict(row) for row in rows.mappings()]


async def of(database, table, ns):
    return await found(database, table, 'namespace = :ns', ns=namespace_id(ns))


def without(row, *names):
    return {key: value for key, value in row.items() if key not in (*OWN, *names)}


def kept(before, after):
    """Whether every row that there was is there as it was."""
    return all({*before[table]} <= {*after[table]} for table in before)


# --- What a copy is -----------------------------------------------------------


async def test_everything_at_once(world, database):
    before, files = await tables(database), dict(world.files)

    answer = await copy(world, EVERYTHING)

    assert {(thing['kind'], thing['id']) for thing in answer['copied']} == {
        (item['kind'], item['id']) for item in items(EVERYTHING)
    }
    after = await tables(database)
    assert kept(before, after)
    assert files.items() <= world.files.items()
    changed = {table for table in before if before[table] != after[table]}
    assert changed == {*COPYABLE} | CHILDREN - {'workflow_pipeline'}

    folder = f'namespaces/{namespace_id(C)}/'
    for table in COPYABLE:
        old, new = await of(database, table, A), await of(database, table, C)
        assert len(old) == len(new) > 0
        differs = {
            'voice_agents': ['inbound_numbers'],
            'message_processors': ['source'],
            'api_services': ['service_def_path'],
        }.get(table, ())
        # The same, and where it was NULL it is not a JSON null now.
        by_id = {row['id']: without(row, *differs) for row in old}
        assert {row['id']: without(row, *differs) for row in new} == by_id
        assert all(row['is_original'] for row in old)
        assert not any(row['is_original'] for row in new)
    assert {
        tuple(row['inbound_numbers']) for row in await of(database, 'voice_agents', C)
    } == {()}
    (service,) = await of(database, 'api_services', C)
    assert service['service_def_path'] == folder + stored_path('api_service', A)

    # Every file is there twice, but for what no copy has.
    paths = {path for _, path in world.files.keys() - files.keys()}
    (function,) = await of(database, 'message_processors', C)
    documents = await of(database, 'knowledge_base_documents', C)
    assert paths == {
        f'agents/{namespace_id(C)}/apple-agent/1.yaml',
        f'workflows/{namespace_id(C)}/apple-workflow/1.yaml',
        f'message_processors/v1/{function["source"]}',
        *(
            folder + stored_path(kind, A)
            for kind in ('api_service', 'query', 'welcome')
        ),
        *(row['file_path'] for row in documents),
    }
    for row in documents:
        assert row['file_path'].startswith(
            f'{folder}kb_{row["knowledge_base_id"]}/{row["id"]}/apple.'
        )


# What a thing needs that is apple's.
CONFIGS = {'llm_config', 'tts_config', 'stt_config', 'telephony_config'}
NEEDS = {
    'voice_agent': {*CONFIGS, 'voice_tool'},
    'api_service': {'secret'},
    'chatbot': {'llm_config'},
    'agent': {'llm_config'},
    'workflow': {'llm_config'},
}


@pytest.mark.parametrize('kind', ONE_OF_EACH)
async def test_one_alone(world, database, kind):
    thing, needs = [(kind, ONE_OF_EACH[kind])], NEEDS.get(kind, set())
    before, files = await tables(database), dict(world.files)

    dry = await copy(world, thing, dry_run=True)

    assert {
        (finding['problem'], finding['target']['kind']) for finding in dry['blockers']
    } == {('would_break', need) for need in needs}
    assert dry['copied'] == ([] if needs else [{**dry['copied'][0], 'kind': kind}])

    if needs:
        real = await copy(world, thing, status=409)
        assert {**real, 'dry_run': True} == dry
    with_uses = await copy(world, thing, dry_run=True, with_uses=True)
    assert with_uses['blockers'] == []
    assert {each['kind'] for each in with_uses['copied']} == {kind, *needs}
    assert await tables(database) == before
    assert world.files == files
    assert told(world) == reloaded(world) == []

    real = await copy(world, thing, with_uses=True)
    assert {**real, 'dry_run': True} == with_uses
    for each in (kind, *needs):
        (new,) = await of(database, TABLES[each], C)
        assert not new['is_original']
    assert kept(before, await tables(database))

    # Again is no error only if there is something left to ask for.
    again = await copy(world, thing, status=409)
    assert problems(again['blockers']) == {'id_taken'}


def test_every_kind_is_tried():
    assert ONE_OF_EACH.keys() == TABLES.keys() == COPYABLE_KINDS
    assert {*TABLES.values()} == COPYABLE


async def test_a_run_is_dry_and_alone_unless_told_otherwise(world, database):
    before = await tables(database)
    response = await world.client.post(
        f'{V1}/namespaces/{C}/copy', json={'items': items([('secret', 'secret')], None)}
    )

    answer = response.json()['data']
    assert answer['message'] == 'Nothing copied: this was a dry run'
    assert answer['data']['dry_run'] is True
    # The original, when no namespace is named.
    assert [each['namespace'] for each in answer['data']['copied']] == [A]
    assert await tables(database) == before


@pytest.mark.parametrize('mode', ['report', 'enforce'])
async def test_in_other_modes(world, database, mode):
    enforcement.start_enforcement(mode)
    await copy(world, [('knowledge_base', 'kb')])
    assert len(await of(database, 'knowledge_bases', C)) == 1

    # Whoever works in one namespace is not one to copy things.
    if mode == 'enforce':
        for ns in (A, C):
            response = await world.client.post(
                f'{V1}/namespaces/{C}/copy',
                json={'items': items(MODEL), 'dry_run': False},
                headers={HEADER: ns},
            )
            assert response.status_code in (403, 404)
        assert await of(database, 'llm_inference_config', C) == []


async def test_a_copy_of_a_copy(world, database):
    """And of one whose files are where they were before there were folders."""
    old = stored_path('query', A).replace('v2', 'v1')
    world.files[BUCKET, old] = world.files.pop((BUCKET, stored_path('query', A)))
    await execute(
        database,
        "UPDATE dynamic_query_yaml SET file_path = :path WHERE name = 'apple-sales'",
        path=old,
    )
    things = [
        ('datasource', 'datasource'),
        ('knowledge_base', 'kb'),
        ('function', 'function'),
        ('secret', 'secret'),
        ('api_service', 'api_service'),
    ]
    await copy(world, things)
    before, files = await tables(database), dict(world.files)

    await copy(world, things, B, ns=C)

    assert kept(before, await tables(database))
    assert files.items() <= world.files.items()
    (query,) = [
        q for q in await of(database, 'dynamic_query_yaml', B) if q['name'][0] == 'a'
    ]
    path = stored_path('query', A)
    assert query['file_path'] == f'namespaces/{namespace_id(B)}/{path}'
    new = {path for _, path in world.files.keys() - files.keys()}
    assert query['file_path'] in new
    # Its row, its file and the paths of the documents are nobody else's.
    everywhere = await found(database, 'knowledge_base_documents')
    for column in ('id', 'file_path'):
        assert len({row[column] for row in everywhere}) == len(everywhere)
    sources = [row['source'] for row in await found(database, 'message_processors')]
    assert len({*sources}) == len(sources)
    assert {path for _, path in world.files if path.endswith('/apple.txt')} == {
        name_of('file', A),
        *(row['file_path'] for row in everywhere if row['file_name'] == 'apple.txt'),
    }


async def test_only_documents_that_are_indexed(world, database):
    kb = uuid.UUID(name_of('kb', A))
    async with database.begin() as connection:
        for number, status in enumerate(['COMPLETE', 'QUEUED', 'IN_PROGRESS', None]):
            await connection.execute(
                text(
                    'INSERT INTO knowledge_base_documents SELECT (d2).* FROM (SELECT '
                    'jsonb_populate_record(d, jsonb_build_object('
                    "'id', gen_random_uuid(), 'file_name', CAST(:name AS text), "
                    "'index_status', CAST(:status AS text), 'file_path', "
                    'CAST(:name AS text))) AS d2 FROM knowledge_base_documents d '
                    'WHERE d.knowledge_base_id = :kb AND d.file_name = :first) x'
                ),
                {
                    'name': f'{number}.txt',
                    'status': status,
                    'kb': kb,
                    'first': 'apple.txt',
                },
            )

    answer = await copy(world, [('knowledge_base', 'kb')])

    (documents,) = [w for w in answer['warnings'] if w['problem'] == 'documents']
    assert documents['count'] == 3
    assert 'Left out, because they are still being indexed: 2.' in documents['message']
    copies = {
        row['file_name']: row['index_status']
        for row in await of(database, 'knowledge_base_documents', C)
    }
    assert copies == {'apple.txt': 'FAILED', '0.txt': 'COMPLETE', '3.txt': None}
    # Those that were put in here have no file, which is no reason to stop.
    (missing,) = [w for w in answer['warnings'] if w['problem'] == 'files_missing']
    assert missing['count'] == 2


async def test_documents_of_a_copy_that_are_still_being_indexed(world, database):
    """They keep only that one where it is, not the original with the same id."""
    base = [('knowledge_base', 'kb')]
    await copy(world, base)
    await execute(
        database,
        "UPDATE knowledge_base_documents SET index_status = 'QUEUED' "
        'WHERE namespace = :ns',
        ns=namespace_id(C),
    )

    answer = await move(world, base, B, ns=C, status=409)
    assert problems(answer['blockers']) == {'being_indexed'}

    await move(world, base, B, ns=A)
    assert len(await of(database, 'knowledge_bases', C)) == 1


@pytest.mark.parametrize('enabled', [True, False])
async def test_a_target_without_guardrails(world, database, enabled):
    await execute(
        database,
        'UPDATE guardrail_policies SET is_enabled = :enabled',
        enabled=enabled,
    )
    agent = [('agent', 'agent')]

    # Zebra has a policy of its own, whatever is in it.
    for target, expected in ((C, enabled), (B, False)):
        answer = await copy(world, agent, target, dry_run=True, with_uses=True)
        assert ('no_guardrails' in problems(answer['warnings'])) == expected
    model = await copy(world, MODEL, dry_run=True)
    assert model['warnings'] == []


# --- One that was deleted -----------------------------------------------------

DELETED = {
    'llm_config': f'{V1}/llm-inference-configs',
    'tts_config': f'{V1}/tts-configs',
    'stt_config': f'{V1}/stt-configs',
    'telephony_config': f'{V1}/telephony-configs',
    'voice_agent': f'{V1}/voice-agents',
    'voice_tool': f'{V1}/tools',
    'oauth_app': f'{V1}/oauth-apps',
    'chatbot': f'{V1}/chatbots',
}
# The row alone, so that what uses it does not matter.
MARK = 'UPDATE "{}" SET is_deleted = TRUE WHERE id = :id AND namespace = :ns'


async def mark_deleted(database, kind, ns):
    id = uuid.UUID(name_of(ONE_OF_EACH[kind], A))
    await execute(database, MARK.format(TABLES[kind]), id=id, ns=namespace_id(ns))


async def add_chat(database, ns):
    await execute(
        database,
        'INSERT INTO chat_sessions (id, chatbot_id, namespace, user_id, title, '
        "system_prompt_snapshot, is_deleted) VALUES (:id, :bot, :ns, :user, 'Mine', "
        "'x', FALSE)",
        id=uuid.uuid4(),
        bot=uuid.UUID(name_of('chatbot', A)),
        ns=namespace_id(ns),
        user=uuid.UUID(USER_ID),
    )


def deletable():
    return {kind for kind, table in TABLES.items() if 'is_deleted' in columns(table)}


def columns(table):
    return Base.metadata.tables[table].columns


@pytest.mark.parametrize('kind', DELETED)
async def test_it_is_written_over(world, database, kind):
    thing = [(kind, ONE_OF_EACH[kind])]
    await copy(world, thing, with_uses=True)
    if kind == 'chatbot':
        await add_chat(database, C)
    await mark_deleted(database, kind, C)
    path = f'{DELETED[kind]}/{name_of(ONE_OF_EACH[kind], A)}'
    # So that it is cached that there is none.
    assert (await world.client.get(path, headers={HEADER: C})).status_code == 404

    await copy(world, thing, with_uses=True)

    answer = await world.client.get(path, headers={HEADER: C})
    assert answer.status_code == 200, answer.text
    (new,) = await of(database, TABLES[kind], C)
    assert (new['is_deleted'], new['is_original']) == (False, False)
    if kind == 'voice_agent':
        links = await of(database, 'voice_agent_tool_associations', C)
        assert len(links) == 1
    if kind == 'chatbot':
        assert [c['title'] for c in await of(database, 'chat_sessions', C)] == ['Mine']


@pytest.mark.parametrize('kind', DELETED)
async def test_an_original_that_was_deleted_comes_back(world, database, kind):
    """It is the original again, or its files would not be found."""
    thing = [(kind, ONE_OF_EACH[kind])]
    await copy(world, thing, with_uses=True)
    await mark_deleted(database, kind, A)
    if kind == 'voice_agent':
        del world.files[BUCKET, stored_path('welcome', A)]

    await copy(world, thing, A, with_uses=True, ns=C)

    rows = await of(database, TABLES[kind], A)
    (back,) = [r for r in rows if r['id'] == uuid.UUID(name_of(thing[0][1], A))]
    assert (back['is_deleted'], back['is_original']) == (False, True)
    if kind == 'voice_agent':
        assert world.files[BUCKET, stored_path('welcome', A)] == b'Welcome to apple'


async def leave_only(database, kind):
    """What uses it would have to move too, which is not what this is about."""
    if kind not in ('voice_agent', 'chatbot'):
        await execute(database, 'DELETE FROM email_connections')
        await execute(database, 'DELETE FROM chat_sessions')
        await execute(database, 'DELETE FROM chatbots')
        await execute(database, 'DELETE FROM voice_agents')
        await execute(database, 'DELETE FROM agents')
        await execute(database, 'DELETE FROM workflows')


@pytest.mark.parametrize('kind', DELETED)
async def test_a_copy_that_moves_onto_the_original_that_was_deleted(
    world, database, kind
):
    """It is the original from then on, or without a namespace nothing would be found."""
    thing = [(kind, ONE_OF_EACH[kind])]
    await copy(world, thing, with_uses=True)
    await mark_deleted(database, kind, A)
    await leave_only(database, kind)
    id = name_of(ONE_OF_EACH[kind], A)
    welcome = f'namespaces/{namespace_id(C)}/{stored_path("welcome", A)}'
    if kind == 'voice_agent':
        world.files[BUCKET, welcome] = b'Welcome from the copy'

    await move(world, thing, A, ns=C)

    rows = await of(database, TABLES[kind], A)
    (moved,) = [row for row in rows if row['id'] == uuid.UUID(id)]
    assert (moved['is_deleted'], moved['is_original']) == (False, True)
    answer = await world.client.get(f'{DELETED[kind]}/{id}')
    assert answer.status_code == 200, answer.text
    if kind == 'voice_agent':
        # Where that of an original is looked for.
        played = world.files[BUCKET, stored_path('welcome', A)]
        assert played == b'Welcome from the copy'


async def test_a_copy_that_moves_onto_a_copy_that_was_deleted(world, database):
    """The original is still where it was."""
    thing = [('voice_agent', 'voice_agent')]
    await copy(world, thing, with_uses=True)
    await copy(world, thing, B, with_uses=True)
    await mark_deleted(database, 'voice_agent', B)

    # Zebra has all that it uses.
    await move(world, thing, B, ns=C)

    id = uuid.UUID(name_of('voice_agent', A))
    everywhere = await found(database, 'voice_agents', 'id = :id', id=id)
    assert {row['namespace']: row['is_original'] for row in everywhere} == {
        namespace_id(A): True,
        namespace_id(B): False,
    }


@pytest.mark.parametrize('kind', DELETED)
async def test_a_move_onto_one_that_was_deleted(world, database, kind):
    """Nobody sees it, so nobody could make room for the one that moves."""
    thing = [(kind, ONE_OF_EACH[kind])]
    await copy(world, thing, with_uses=True)
    if kind == 'chatbot':
        await add_chat(database, C)
    await mark_deleted(database, kind, C)
    # What it uses is in the target. What uses it is not what this is about.
    await execute(
        database,
        'UPDATE voice_agents SET is_deleted = TRUE WHERE id <> :id',
        id=uuid.UUID(name_of('voice_agent', A)),
    )
    if kind not in ('voice_agent', 'chatbot', 'oauth_app'):
        await execute(database, 'DELETE FROM chat_sessions')
        await execute(database, 'DELETE FROM chatbots')
        await execute(database, 'DELETE FROM voice_agents')
        await execute(database, 'DELETE FROM agents')
        await execute(database, 'DELETE FROM workflows')
    if kind == 'oauth_app':
        await execute(database, 'DELETE FROM email_connections')

    await move(world, thing)

    (moved,) = await of(database, TABLES[kind], C)
    assert (moved['is_deleted'], moved['is_original']) == (False, True)
    if kind == 'chatbot':
        titles = {chat['title'] for chat in await of(database, 'chat_sessions', C)}
        assert titles == {'Mine', 'Chat about apple'}


def test_every_kind_that_is_only_marked_as_deleted_is_tried():
    assert DELETED.keys() == deletable()


# --- When it goes wrong -------------------------------------------------------

LARGE = [
    ('workflow', 'workflow'),
    ('datasource', 'datasource'),
    ('knowledge_base', 'kb'),
]
LARGE += [('api_service', 'api_service'), ('function', 'function')]


async def fails_and_leaves_nothing(world, database, error):
    before, files = await tables(database), dict(world.files)
    response = await world.client.post(
        f'{V1}/namespaces/{C}/copy',
        json={'items': items(LARGE), 'with_uses': True, 'dry_run': False},
    )
    assert response.status_code == error, response.text
    assert await tables(database) == before
    assert world.files == files
    assert told(world) == reloaded(world) == []


@pytest.mark.parametrize('call', range(5))
async def test_storage_that_fails(world, database, monkeypatch, floware, call):
    """At whichever file. They are written a few at a time."""
    bucket = floware.container.common.cloud_storage_manager()
    save, calls = bucket.save_small_file, []

    def fail(*args, **kwargs):
        calls.append(args)
        if len(calls) == call + 1:
            raise OSError('storage is down')
        save(*args, **kwargs)

    monkeypatch.setattr(bucket, 'save_small_file', fail)
    await fails_and_leaves_nothing(world, database, 500)
    if call == 4:
        assert len(calls) == 5, 'Try each of them'


@pytest.mark.parametrize('saved', [False, True, None])
async def test_a_database_that_fails_at_the_end(world, database, monkeypatch, saved):
    """Before or after it saved, and when that can't be found out."""
    commit, get = AsyncSession.commit, AsyncSession.scalar
    before, files = await tables(database), dict(world.files)

    async def fail(session):
        if saved is not False:
            await commit(session)
        if saved is None:
            monkeypatch.setattr(AsyncSession, 'scalar', fail_too)
        raise ConnectionError('the database is gone')

    async def fail_too(*args, **kwargs):
        raise ConnectionError('still gone')

    monkeypatch.setattr(AsyncSession, 'commit', fail)
    if saved is False:
        await fails_and_leaves_nothing(world, database, 500)
        return
    response = await world.client.post(
        f'{V1}/namespaces/{C}/copy',
        json={'items': items(LARGE), 'with_uses': True, 'dry_run': False},
    )
    monkeypatch.setattr(AsyncSession, 'scalar', get)
    assert response.status_code == (200 if saved else 500), response.text
    assert await tables(database) != before
    # Those rows need their files, so they have to stay.
    assert files.items() < world.files.items()


async def test_redis_that_is_down(world, database, monkeypatch):
    def fail(*_, **__):
        raise CacheUnavailableError('no redis')

    monkeypatch.setattr(world.cache, 'ainvalidate', fail, raising=False)
    monkeypatch.setattr(world.cache, 'invalidating', fail)
    await fails_and_leaves_nothing(world, database, 503)


AFTER_THE_CHECK = {
    'its name is taken': (
        'INSERT INTO message_processors (id, namespace, name, source, created_at, '
        "updated_at) VALUES (gen_random_uuid(), :pear, 'apple-function', 'x.yaml', "
        'now(), now())'
    ),
    'a new version': (
        'INSERT INTO workflow_versions (id, workflow_id, namespace, version, '
        'is_deleted, created_at, updated_at) SELECT gen_random_uuid(), id, namespace, '
        "3, FALSE, now(), now() FROM workflows WHERE name = 'apple-workflow'"
    ),
    'what it uses is gone': (
        'UPDATE llm_inference_config SET is_deleted = TRUE WHERE namespace = :apple'
    ),
    'someone else copied it': (
        'INSERT INTO secrets (id, namespace, name, value, is_original, created_at, '
        'updated_at) SELECT id, :pear, name, value, FALSE, now(), now() '
        "FROM secrets WHERE name = 'APPLE_SECRET'"
    ),
    'the target is gone': 'DELETE FROM namespaces WHERE id = :pear',
}


async def copy_while(floware, change, world, things, **how):
    """With ``change`` after the check, before anything is locked."""
    copier = floware.container.namespace_copier()
    check = copier.check

    async def then_changed(*args):
        plan = await check(*args)
        await change()
        return plan

    copier.check = then_changed
    try:
        return await copy(world, things, with_uses=True, **how)
    finally:
        del copier.check


@pytest.mark.parametrize('change', AFTER_THE_CHECK)
async def test_what_changed_since_the_check(world, database, floware, change):
    after = []

    async def make_it():
        statement = AFTER_THE_CHECK[change]
        values = {'pear': namespace_id(C), 'apple': namespace_id(A)}
        await execute(
            database,
            statement,
            **{k: v for k, v in values.items() if f':{k}' in statement},
        )
        after.append(await tables(database))

    files = dict(world.files)
    answer = await copy_while(floware, make_it, world, LARGE, status=409)

    expected = 'no_namespace' if 'target' in change else 'changed_meanwhile'
    assert problems(answer['blockers']) == {expected}
    assert answer['copied'] == []
    assert [await tables(database)] == after
    assert world.files == files


NEW_MODEL = '99999999-0000-4000-8000-000000000000'
SERVICE = """
service:
  id: apple-orders
  base_url: https://new.example
  auth: {id: login, type: bearer, token: '${secrets.APPLE_SECRET}'}
  apis: [{id: orders, path: /orders, backend_path: /orders, method: GET}]
"""
# What is copied, and a request that changes what that uses or how it runs.
USES_SOMETHING_ELSE = {
    'chatbot': (
        'chatbot',
        'PATCH',
        'chatbots/{}',
        {'json': {'llm_config_id': NEW_MODEL}},
    ),
    'voice agent': (
        'voice_agent',
        'PATCH',
        'voice-agents/{}',
        {'json': {'llm_config_id': NEW_MODEL}},
    ),
    'one more tool': (
        'voice_agent',
        'POST',
        'voice-agents/{}/tools',
        {'json': {'tool_id': name_of('spare_tool', A)}},
    ),
    'settings of a tool': (
        'voice_agent',
        'PATCH',
        f'voice-agents/{{}}/tools/{name_of("tool", A)}',
        {'json': {'config_overrides': {'url': 'https://new.example'}}},
    ),
    'voice tool': (
        'voice_tool',
        'PATCH',
        'tools/{}',
        {'json': {'config': {'url': 'https://new.example', 'method': 'GET'}}},
    ),
    'agent': (
        'agent',
        'PATCH',
        'agent-management/agents/{}/current-version?version=2',
        {},
    ),
    'workflow': (
        'workflow',
        'PATCH',
        'workflow-management/workflows/{}/current-version?version=2',
        {},
    ),
    'api service': ('api_service', 'PUT', 'api-services/{}', {'content': SERVICE}),
}


async def with_a_new_model(database):
    await execute(
        database,
        'INSERT INTO llm_inference_config (id, namespace, llm_model, display_name, '
        'api_key, type, is_original, is_deleted, created_at, updated_at) SELECT '
        ":id, namespace, llm_model, 'new', api_key, type, TRUE, FALSE, now(), now() "
        'FROM llm_inference_config WHERE namespace = :apple',
        id=NEW_MODEL,
        apple=namespace_id(A),
    )


@pytest.mark.parametrize('case', USES_SOMETHING_ELSE)
async def test_one_that_uses_something_else_since_the_check(
    world, database, floware, case
):
    kind, method, path, request = USES_SOMETHING_ELSE[case]
    await with_a_new_model(database)
    path = f'{V1}/{path.format(the_id(kind, THINGS[kind]))}'
    after = []

    async def make_it():
        response = await world.client.request(method, path, **request)
        assert response.status_code < 300, response.text
        after.append((await tables(database), dict(world.files)))

    things = [(kind, THINGS[kind])]
    answer = await copy_while(floware, make_it, world, things, status=409)

    assert problems(answer['blockers']) == {'changed_meanwhile'}
    assert [(await tables(database), world.files)] == after

    # And with that it can be copied.
    await copy(world, things, with_uses=True)


NEVER_COPIED = [kind for kind in THINGS if kind not in COPYABLE_KINDS]


@pytest.mark.parametrize('kind', NEVER_COPIED)
async def test_one_that_uses_what_is_never_copied(world, database, kind):
    """That is locked too, though nothing of it is copied."""
    id = name_of(THINGS[kind], A)
    await execute(
        database,
        "UPDATE chatbots SET system_prompt = 'Look at ' || :id WHERE namespace = :ns",
        id=id,
        ns=namespace_id(A),
    )
    answer = await copy(world, [('chatbot', 'chatbot')], with_uses=True)

    (warning,) = [w for w in answer['warnings'] if w['problem'] == 'not_copied']
    assert warning['target'] | {'kind': kind, 'id': id} == warning['target']
    assert len(await of(database, 'chatbots', C)) == 1


async def test_one_that_is_used_since_the_check(world, database, floware):
    """A chat changes nothing about the chatbot."""

    async def chat():
        path = f'{V1}/chatbots/{name_of("chatbot", A)}/sessions'
        response = await world.client.post(path, json={'title': 'New chat'})
        assert response.status_code < 300, response.text

    await copy_while(floware, chat, world, [('chatbot', 'chatbot')])
    assert len(await of(database, 'chatbots', C)) == 1


async def test_a_tool_that_is_added_while_copying(world, database, monkeypatch):
    """The locks do not keep anybody from that. The check did not see it."""
    execute_first, added = AsyncSession.execute, []

    async def then_added(session, statement, *args, **kwargs):
        rows = await execute_first(session, statement, *args, **kwargs)
        # Any lock is written like this here, also a shared one.
        reads_links = 'FROM voice_agent_tool_associations' in str(statement)
        if reads_links and 'FOR UPDATE' in str(statement) and not added:
            added.append(name_of('spare_tool', A))
            path = f'{V1}/voice-agents/{name_of("voice_agent", A)}/tools'
            response = await world.client.post(path, json={'tool_id': added[0]})
            assert response.status_code < 300, response.text
        return rows

    monkeypatch.setattr(AsyncSession, 'execute', then_added)
    await copy(world, [('voice_agent', 'voice_agent')], with_uses=True)
    monkeypatch.setattr(AsyncSession, 'execute', execute_first)

    table = 'voice_agent_tool_associations'
    links = [await of(database, table, ns) for ns in (A, C)]
    assert [len(rows) for rows in links] == [2, 1]
    assert str(links[1][0]['tool_id']) == name_of('tool', A)


async def test_an_api_service_is_copied_as_it_was_checked(world, monkeypatch):
    """Whoever saves one writes the file first, and does not wait for a lock."""
    old, changed = (BUCKET, stored_path('api_service', A)), DefinitionFiles.changed
    checked = world.files[old]

    async def then_saved(self, writes):
        found = await changed(self, writes)
        world.files[old] = SERVICE.encode()
        return found

    monkeypatch.setattr(DefinitionFiles, 'changed', then_saved)
    await copy(world, [('api_service', 'api_service')], with_uses=True)

    path = f'namespaces/{namespace_id(C)}/{stored_path("api_service", A)}'
    assert world.files[BUCKET, path] == checked


@pytest.mark.parametrize('body', [None, b'function: ['])
async def test_a_file_that_can_not_be_read(world, database, body):
    path = (BUCKET, stored_path('function', A))
    del world.files[path]
    if body is not None:
        world.files[path] = body
    before, files = await tables(database), dict(world.files)

    answer = await copy(world, [('function', 'function')], status=409)

    (blocker,) = answer['blockers']
    assert blocker['problem'] == 'not_checked'
    assert blocker['source']['name'] == 'apple-function'
    assert (await tables(database), world.files) == (before, files)


async def test_a_file_that_goes_missing(world, database, floware, monkeypatch):
    read = DefinitionFiles.copy

    async def gone(self, paths):
        del world.files[BUCKET, stored_path('query', A)]
        return await read(self, paths)

    monkeypatch.setattr(DefinitionFiles, 'copy', gone)
    before, files = await tables(database), dict(world.files)

    answer = await copy(world, LARGE, with_uses=True, status=409)

    assert problems(answer['blockers']) == {'changed_meanwhile'}
    assert await tables(database) == before
    del files[BUCKET, stored_path('query', A)]
    assert world.files == files


async def test_one_that_appears_after_the_locks(world, database, floware):
    """A deleted one is written over, but not one that somebody just made."""
    copier = floware.container.namespace_copier()
    lock_rows = copier._lock_rows

    async def then_made(*args):
        changed = await lock_rows(*args)
        await execute(
            database,
            'INSERT INTO llm_inference_config (id, namespace, llm_model, '
            'display_name, api_key, type, is_original, is_deleted, created_at, '
            "updated_at) SELECT id, :pear, 'theirs', display_name, api_key, type, "
            'FALSE, FALSE, now(), now() FROM llm_inference_config '
            'WHERE namespace = :apple',
            pear=namespace_id(C),
            apple=namespace_id(A),
        )
        return changed

    copier._lock_rows = then_made
    try:
        answer = await copy(world, MODEL, status=409)
    finally:
        del copier._lock_rows
    assert problems(answer['blockers']) == {'changed_meanwhile'}
    (model,) = await of(database, 'llm_inference_config', C)
    assert model['llm_model'] == 'theirs'


async def test_two_at_the_same_time(world, database):
    """One is told that the other was first, and takes none of its files away."""

    async def ask():
        response = await world.client.post(
            f'{V1}/namespaces/{C}/copy',
            json={'items': items(LARGE), 'with_uses': True, 'dry_run': False},
        )
        return response.status_code

    assert sorted(await asyncio.gather(ask(), ask())) == [200, 409]
    new = {path for _, path in world.files if namespace_id(C) in path}
    (service,) = await of(database, 'api_services', C)
    assert service['service_def_path'] in new
    assert f'workflows/{namespace_id(C)}/apple-workflow/1.yaml' in new


async def test_a_save_in_between_does_not_wait_forever(world, database):
    """Two that lock the same things in their own order."""
    save = world.client.put(
        f'{V1}/agent-management/agents/{name_of("agent", A)}',
        content=world.files[BUCKET, stored_path('agent', A)],
    )
    both = asyncio.gather(copy(world, [('agent', 'agent')], with_uses=True), save)
    _, saved = await asyncio.wait_for(both, 20)
    assert saved.is_success, saved.text


# --- Caches -------------------------------------------------------------------


async def test_what_is_cached_is_cleared(world, database):
    """Whoever asked for it in the target before it was there finds it now."""
    paths = {
        kind: path.format(name_of(ONE_OF_EACH[kind], A))
        for kind, path in {
            **{kind: f'{path}/{{}}' for kind, path in DELETED.items()},
            'agent': f'{V1}/agent-management/agents/{{}}',
            'workflow': f'{V1}/workflow-management/workflows/{{}}',
            'api_service': f'{V1}/api-services/{{}}',
            'datasource': f'{V1}/datasources/{{}}',
        }.items()
    }
    enforcement.start_enforcement('enforce')

    async def ask():
        return {
            kind: (await world.client.get(path, headers={HEADER: C})).status_code
            for kind, path in paths.items()
        }

    assert {*(await ask()).values()} == {404}
    # As left behind by an earlier one there.
    definition = f'namespaces/{namespace_id(C)}/{stored_path("api_service", A)}'
    world.cache.values[definition] = 'old'
    answer = await copy(world, EVERYTHING)
    assert world.cache.values.get(definition) != 'old'
    assert not {'cache_not_cleared', 'call_processing_not_told'} & problems(
        answer['warnings']
    )
    assert {*(await ask()).values()} == {200}
    assert {kind for kind, _ in told(world)} == {
        'voice_agent',
        'inbound_number',
        'llm_inference_config',
        'tts_config',
        'stt_config',
        'telephony_config',
    }
    assert reloaded(world) == [name_of('api_service', A)]


async def test_caches_that_cannot_be_cleared(world, database, monkeypatch, floware):
    async def nobody(self, *_):
        return False

    async def down(_id):
        raise ConnectionError('no redis')

    monkeypatch.setattr(CallProcessingCacheInvalidator, 'invalidate', nobody)
    monkeypatch.setattr(
        floware.container.api_services.initialized_proxy(), 'reload_everywhere', down
    )

    answer = await copy(world, [('api_service', 'api_service'), *MODEL], with_uses=True)

    warnings = {warning['problem']: warning for warning in answer['warnings']}
    assert warnings.keys() == {'cache_not_cleared', 'call_processing_not_told'}
    for warning in warnings.values():
        assert warning['message'].startswith('Copied, but')
        assert f"Move the copies to '{C}', where they are already" in warning['message']

    # What it says to do then.
    monkeypatch.undo()
    response = await world.client.post(
        f'{V1}/namespaces/{C}/resources',
        json={
            'items': [
                {'kind': each['kind'], 'id': each['id'], 'namespace': C}
                for each in answer['copied']
            ],
            'dry_run': False,
        },
    )
    again = response.json()['data']['data']
    assert response.status_code == 200, response.text
    assert again['moved'] == []
    assert told(world) == [('llm_inference_config', name_of('llm', A))]
    assert {*reloaded(world)} == {name_of('api_service', A)}


async def test_a_service_there_gets_the_secret(world, database):
    """It was in the target already, without the secret that it needs."""
    await copy(world, [('api_service', 'api_service')], with_uses=True)
    await execute(
        database, 'DELETE FROM secrets WHERE namespace = :ns', ns=namespace_id(C)
    )
    world.cache.published.clear()

    await copy(world, [('secret', 'secret')])

    assert reloaded(world) == [name_of('api_service', A)]
