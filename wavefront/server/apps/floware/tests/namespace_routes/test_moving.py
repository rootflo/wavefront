"""Moving things between namespaces, through all of floware.

In ``off`` unless a test says otherwise: that is when things get moved.
"""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import pytest
from agents_module.utils.entity_model import Unread
from common_module.call_processing_cache import CallProcessingCacheInvalidator
from db_repo_module.database.base import Base
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.namespace import Namespace
from db_repo_module.ownership import OWNED, RECORDS
from namespace_seeds import A, B, BUCKET, name_of, namespace_id, stored_path
from namespaces_module import enforcement
from namespaces_module.services.namespace_service import lock_namespace
from route_check import HEADER
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession

V1 = '/floware/v1'
# Where apple's things go. Empty.
C = 'pear'
NAMES = {namespace_id(ns): ns for ns in (A, B, C, 'default')}

# The kinds that move, and what the seeds call one of each.
THINGS = {
    'datasource': 'datasource',
    'knowledge_base': 'kb',
    'image_knowledge_base': 'legacy_image_kb',
    'llm_config': 'llm',
    'voice_agent': 'voice_agent',
    'voice_tool': 'tool',
    'tts_config': 'tts',
    'stt_config': 'stt',
    'telephony_config': 'telephony',
    'function': 'function',
    'api_service': 'api_service',
    'secret': 'secret',
    'email_connection': 'email',
    'oauth_app': 'oauth_app',
    'scheduled_job': 'job',
    'chatbot': 'chatbot',
    'agent': 'agent',
    'workflow': 'workflow',
}
# Everything of apple's that can move.
ALL = [
    *THINGS.items(),
    ('datasource', 'file_datasource'),
    ('knowledge_base', 'image_kb'),
    ('voice_agent', 'other_voice_agent'),
    ('voice_tool', 'spare_tool'),
    ('secret', 'spare_secret'),
]
MODEL = [('llm_config', 'llm')]


@pytest.fixture(autouse=True)
async def off(world, database):
    enforcement.start_enforcement('off')
    async with database.begin() as connection:
        await connection.execute(insert(Namespace).values(id=namespace_id(C), name=C))


@pytest.fixture
def mover(world, floware):
    return floware.container.namespace_mover()


def named(things, ns=A):
    return [(kind, name_of(name, ns)) for kind, name in things]


async def move(
    world, things, target=C, dry_run=False, status=200, headers=None, ns=None
):
    response = await world.client.post(
        f'{V1}/namespaces/{target}/resources',
        json={
            'items': [
                {'kind': kind, 'id': id} | ({'namespace': ns} if ns else {})
                for kind, id in named(things)
            ],
            'dry_run': dry_run,
        },
        headers=headers,
    )
    assert response.status_code == status, response.text
    answer = response.json()
    return answer['data']['data'] if status == 200 else answer['data']


async def tables(database):
    """Every row of every table, as text."""
    async with database.connect() as connection:
        return {
            name: sorted(
                map(repr, await connection.execute(text(f'SELECT * FROM "{name}"')))
            )
            for name in Base.metadata.tables
        }


async def owners(database):
    """The namespace of everything that has one, by id."""
    found = {}
    async with database.connect() as connection:
        for name in OWNED - {'guardrail_policies'}:
            key = 'ikb_id' if name == 'image_knowledge_bases' else 'id'
            rows = await connection.execute(
                text(f'SELECT {key}, namespace FROM "{name}"')
            )
            found |= {str(id): NAMES[namespace] for id, namespace in rows}
    return found


async def execute(database, statement, **values):
    async with database.begin() as connection:
        await connection.execute(text(statement), values)


def ends(findings):
    return {
        (finding['source']['kind'], finding['target']['kind'])
        for finding in findings
        if 'target' in finding
    }


def problems(findings):
    return {finding['problem'] for finding in findings}


def told(world):
    """What call_processing was told to forget."""
    marker = '{"config_type"'
    bodies = [
        json.loads(call[call.index(marker) :])
        for call in world.outside.calls
        if 'https://calls.example/api/cache/invalidate' in call
    ]
    return [(body['config_type'], body['config_id']) for body in bodies]


def reloaded(world):
    """The API services that every pod was told to load again."""
    return [json.loads(message)['service_id'] for _, message in world.cache.published]


# What a thing is held back by when it moves alone.
VOICE_CONFIGS = {'llm_config', 'tts_config', 'stt_config', 'telephony_config'}
HELD_BY = {
    'datasource': {('scheduled_job', 'datasource')},
    'knowledge_base': set(),
    'image_knowledge_base': set(),
    'llm_config': {
        (kind, 'llm_config') for kind in ('chatbot', 'voice_agent', 'agent', 'workflow')
    },
    'voice_agent': {('voice_agent', used) for used in {*VOICE_CONFIGS, 'voice_tool'}},
    'voice_tool': {('voice_agent', 'voice_tool')},
    'tts_config': {('voice_agent', 'tts_config')},
    'stt_config': {('voice_agent', 'stt_config')},
    'telephony_config': {('voice_agent', 'telephony_config')},
    'function': set(),
    'api_service': {('api_service', 'secret')},
    'secret': {('api_service', 'secret')},
    'email_connection': {('email_connection', 'oauth_app')},
    'oauth_app': {('email_connection', 'oauth_app')},
    'scheduled_job': {('scheduled_job', 'datasource')},
    'chatbot': {('chatbot', 'llm_config')},
    'agent': {('agent', 'llm_config')},
    'workflow': {('workflow', 'llm_config')},
}


@pytest.mark.parametrize('kind', THINGS)
async def test_one_alone(world, database, kind):
    thing = [(kind, THINGS[kind])]
    before = await tables(database)

    dry = await move(world, thing, dry_run=True)

    assert ends(dry['blockers']) == HELD_BY[kind]
    assert await tables(database) == before
    assert told(world) == reloaded(world) == []

    if HELD_BY[kind]:
        real = await move(world, thing, status=409)
        assert await tables(database) == before
        assert real['moved'] == []
    else:
        real = await move(world, thing)
        ((_, id),) = named(thing)
        assert [moved['id'] for moved in real['moved']] == [id]
        assert (await owners(database))[id] == C
    assert {**real, 'dry_run': True} == dry


AGENT_WITH_TOOLS = """
agent:
  name: apple-agent
  job: Help
  tools:
    - name: apple-function
    - name: apple-orders_orders
    - name: datasource_execute_query
      prefilled_params: {{datasource_id: {datasource}}}
"""


@pytest.mark.parametrize(
    'user, kind',
    [
        ('agent', 'function'),
        ('agent', 'api_service'),
        ('agent', 'datasource'),
        ('scheduled_job', 'email_connection'),
    ],
)
async def test_what_tools_and_jobs_use(world, database, user, kind):
    world.files[BUCKET, stored_path('agent', A)] = AGENT_WITH_TOOLS.format(
        datasource=name_of('datasource', A)
    ).encode()
    await execute(
        database,
        'UPDATE scheduled_job SET payload = '
        "jsonb_build_object('email_connection_id', CAST(:mail AS text)) "
        'WHERE id = :id',
        mail=name_of('email', A),
        id=uuid.UUID(name_of('job', A)),
    )
    thing = [(kind, THINGS[kind])]

    answer = await move(world, thing, dry_run=True)
    assert (user, kind) in ends(answer['blockers'])

    # What that uses itself is another matter.
    answer = await move(world, [*thing, (user, THINGS[user])], dry_run=True)
    assert (user, kind) not in ends(answer['blockers'])


async def test_together_and_nothing_else(world, database):
    before = await owners(database)

    answer = await move(world, ALL)

    moved = {id for _, id in named(ALL)}
    assert {thing['id'] for thing in answer['moved']} == moved
    assert {thing['namespace'] for thing in answer['moved']} == {A}
    assert await owners(database) == {**before, **dict.fromkeys(moved, C)}

    # Again changes nothing, and is no error. Then everything back.
    again = await move(world, ALL)
    assert (again['moved'], again['blockers']) == ([], [])
    await move(world, ALL, A)
    assert await owners(database) == before


async def test_what_happened_before_stays_where_it_was(world, database):
    async def records():
        everything = await tables(database)
        return {name: everything[name] for name in RECORDS}

    before = await records()
    await move(world, ALL)
    assert await records() == before


@pytest.mark.parametrize('mode', ['report', 'enforce'])
async def test_in_other_modes(world, database, mode):
    enforcement.start_enforcement(mode)
    base = [('knowledge_base', 'kb')]

    await move(world, base)

    assert (await owners(database))[name_of('kb', A)] == C
    # Whoever works in one namespace is not one to move things.
    if mode == 'enforce':
        response = await world.client.post(
            f'{V1}/namespaces/{A}/resources',
            json={'items': [{'kind': 'knowledge_base', 'id': name_of('kb', A)}]},
            headers={HEADER: A},
        )
        assert response.status_code in (403, 404)


async def test_a_run_is_dry_unless_told_otherwise(world, database):
    item = {'kind': 'knowledge_base', 'id': name_of('kb', A)}
    response = await world.client.post(
        f'{V1}/namespaces/{C}/resources', json={'items': [item]}
    )

    assert response.json()['data']['data']['dry_run'] is True
    assert (await owners(database))[item['id']] == A


# --- Caches ------------------------------------------------------------------

# What is cached of each kind here, what call_processing is told, and which API
# services are loaded again.
CACHED = {
    'llm_config': (
        ['llm_inference_config:copies:<llm>', 'llm_inference_configs:list:v2'],
        [('llm_inference_config', '<llm>')],
        [],
    ),
    'tts_config': (
        ['tts_config:copies:<tts>', 'tts_configs:list:v2'],
        [('tts_config', '<tts>')],
        [],
    ),
    'stt_config': (
        ['stt_config:copies:<stt>', 'stt_configs:list:v2'],
        [('stt_config', '<stt>')],
        [],
    ),
    'telephony_config': (
        ['telephony_config:copies:<telephony>', 'telephony_configs:list:v2'],
        [('telephony_config', '<telephony>')],
        [],
    ),
    'voice_agent': (
        [
            'voice_agent:copies:<voice_agent>',
            'voice_agent:<voice_agent>:tools:<namespace_id>',
            'voice_agents:list:v2',
            'inbound_number:copies:<number>',
        ],
        [('voice_agent', '<voice_agent>'), ('inbound_number', '<number>')],
        [],
    ),
    'voice_tool': (
        [
            'tool:copies:<tool>',
            'tools:list:v2',
            'voice_agent:<voice_agent>:tools:<namespace_id>',
        ],
        [('voice_agent', '<voice_agent>')],
        [],
    ),
    'datasource': (['datasources:v2'], [], []),
    'knowledge_base': (['knowledge_bases:v2'], [], []),
    'api_service': ([], [], ['<api_service>']),
    'secret': ([], [], ['<api_service>']),
    'agent': (
        [
            'agent:copies:<agent>',
            'agents_list:v2:all',
            'agents_list:v2:namespace:<namespace_id>',
            'agent_yaml:<namespace_id>:apple-agent:1',
            'agent_yaml:<namespace_id>:apple-agent:2',
            'agent_current_version:<namespace_id>:apple-agent',
        ],
        [],
        [],
    ),
    'workflow': (
        [
            'workflow:copies:<workflow>',
            'workflows_list:v2:all',
            'workflows_list:v2:namespace:<namespace_id>',
            'workflow_yaml:<namespace_id>:apple-workflow:1',
            'workflow_yaml:<namespace_id>:apple-workflow:2',
            'workflow_current_version:<namespace_id>:apple-workflow',
        ],
        [],
        [],
    ),
}
NOT_CACHED = THINGS.keys() - CACHED.keys()


def filled_in(value):
    if isinstance(value, str):
        for name in (*THINGS.values(), 'number', 'namespace_id'):
            value = value.replace(f'<{name}>', name_of(name, A))
        return value
    return type(value)(map(filled_in, value))


@pytest.mark.parametrize('kind', THINGS)
async def test_the_caches_of_each_kind(world, kind):
    """Into the namespace it is in, which moves nothing and clears all the same."""
    keys, copies, services = filled_in(CACHED.get(kind, ([], [], [])))
    old = {key for cached, _, _ in CACHED.values() for key in filled_in(cached)}
    world.cache.values.update(dict.fromkeys(old, 'old'))

    answer = await move(world, [(kind, THINGS[kind])], A)

    assert {key for key in old if world.cache.values.get(key) != 'old'} == set(keys)
    # Told at the same time, so in any order.
    assert sorted(told(world)) == sorted(copies)
    assert reloaded(world) == services
    assert not {'cache_not_cleared', 'call_processing_not_told'} & problems(
        answer['warnings']
    )


def test_what_is_not_cached():
    """A new kind has to be put in ``CACHED`` or here."""
    assert NOT_CACHED == {
        'image_knowledge_base',
        'function',
        'email_connection',
        'oauth_app',
        'scheduled_job',
        'chatbot',
    }


async def test_nobody_reads_the_old_namespace_afterwards(world, floware):
    paths = {
        name: f'{V1}/{path}/{name_of(name, A)}'
        for name, path in (
            ('tts', 'tts-configs'),
            ('stt', 'stt-configs'),
            ('telephony', 'telephony-configs'),
            ('voice_agent', 'voice-agents'),
        )
    }

    async def read():
        answers = {}
        for name, path in paths.items():
            response = await world.client.get(path)
            assert response.status_code == 200
            answers[name] = f'"namespace":"{A}"' in response.text.replace(' ', '')
        return answers

    registry = floware.container.api_services.service_registry()
    assert await read() == dict.fromkeys(paths, True)
    assert registry.namespace_of(name_of('api_service', A)) == namespace_id(A)

    await move(world, ALL)

    assert await read() == dict.fromkeys(paths, False)
    assert registry.namespace_of(name_of('api_service', A)) == namespace_id(C)


@pytest.mark.parametrize(
    'kind, path, key',
    [
        ('llm_config', 'llm-inference-configs', 'configs'),
        ('voice_agent', 'voice-agents', 'voice_agents'),
    ],
)
async def test_a_cached_list_says_the_new_namespace_afterwards(world, kind, path, key):
    name = THINGS[kind]

    async def namespace_in_list():
        response = await world.client.get(f'{V1}/{path}')
        entries = response.json()['data'][key]
        return {each['id']: each['namespace'] for each in entries}[name_of(name, A)]

    # Read twice: the second comes from the cache.
    assert [await namespace_in_list() for _ in range(2)] == [A, A]
    await move(world, ALL)

    assert await namespace_in_list() == C


async def test_call_processing_reloads_only_after_everything_is_cleared(
    world, monkeypatch
):
    """It gets its new copy from floware as soon as it is told."""
    key = f'voice_agent:copies:{name_of("voice_agent", A)}'
    world.cache.values[key] = 'old'
    seen = []

    async def invalidate(self, *copy):
        seen.append(world.cache.values.get(key))
        return True

    monkeypatch.setattr(CallProcessingCacheInvalidator, 'invalidate', invalidate)
    # The tool first: call_processing is told to reload the agent for that too.
    await move(world, sorted(ALL, reverse=True))

    assert seen and set(seen) == {None}


async def test_call_processing_is_down(world, database, monkeypatch):
    monkeypatch.setattr(
        CallProcessingCacheInvalidator, 'invalidate', AsyncMock(return_value=False)
    )
    model = name_of('llm', A)

    answer = await move(world, ALL)

    assert (await owners(database))[model] == C
    (warning,) = [
        w for w in answer['warnings'] if w['problem'] == 'call_processing_not_told'
    ]
    assert f'llm_inference_config {model}' in warning['copies']


async def test_a_cache_that_cannot_be_cleared(world, database, monkeypatch):
    remove = world.cache.remove

    def fails(key):
        if key == 'knowledge_bases:v2':
            raise ConnectionError('no Redis')
        return remove(key)

    monkeypatch.setattr(world.cache, 'remove', fails)
    answer = await move(world, [('knowledge_base', 'kb'), ('function', 'function')])

    # Saved all the same, and said.
    now = await owners(database)
    assert {now[name_of(name, A)] for name in ('kb', 'function')} == {C}
    (warning,) = [w for w in answer['warnings'] if w['problem'] == 'cache_not_cleared']
    assert warning['copies'] == [f"knowledge base '{A}-kb': ConnectionError"]


async def test_an_api_service_that_cannot_be_loaded_again(world, database):
    del world.files[BUCKET, stored_path('api_service', A)]
    world.cache.values.clear()

    answer = await move(world, [('api_service', 'api_service')])

    service = name_of('api_service', A)
    assert (await owners(database))[service] == C
    assert {'not_read', 'cache_not_cleared'} <= problems(answer['warnings'])
    # The other pods are told all the same.
    assert reloaded(world) == [service]


# --- What changes between the check and the move ------------------------------


async def test_two_moves_that_are_fine_alone(world, database, mover):
    """A job goes back to its datasource, while that goes to where the job is."""
    job, datasource = named([('scheduled_job', 'job'), ('datasource', 'datasource')])
    await execute(
        database,
        'UPDATE scheduled_job SET namespace = :pear WHERE id = :id',
        pear=namespace_id(C),
        id=uuid.UUID(job[1]),
    )
    back = await mover.check([job], A)
    after_it = await mover.check([datasource], C)
    assert back.blockers == after_it.blockers == []

    await asyncio.gather(mover.apply(back), mover.apply(after_it))

    refused = [plan for plan in (back, after_it) if plan.blockers]
    assert len(refused) == 1
    assert problems(refused[0].blockers) == {'changed_meanwhile'}
    now = await owners(database)
    assert now[job[1]] == now[datasource[1]]


async def test_two_moves_of_the_same_thing(world, database, mover):
    base = named([('knowledge_base', 'kb')])
    plans = [await mover.check(base, target) for target in (C, B)]

    await asyncio.gather(*map(mover.apply, plans))

    (done,) = [plan for plan in plans if not plan.blockers]
    assert (await owners(database))[base[0][1]] == done.target


async def test_the_target_is_deleted_after_the_check(world, database, mover):
    plan = await mover.check(named([('knowledge_base', 'kb')]), C)
    response = await world.client.delete(f'{V1}/namespaces/{C}')
    assert response.status_code == 200

    await mover.apply(plan)

    assert problems(plan.blockers) == {'no_namespace'}
    assert (await owners(database))[name_of('kb', A)] == A


async def test_the_target_cannot_be_deleted_during_the_move(world, database):
    async with AsyncSession(database) as session:
        await lock_namespace(session, namespace_id(C))
        delete = asyncio.create_task(world.client.delete(f'{V1}/namespaces/{C}'))
        await asyncio.wait([delete], timeout=0.5)
        assert not delete.done()

        await session.execute(
            text('UPDATE knowledge_bases SET namespace = :ns WHERE id = :id'),
            {'ns': namespace_id(C), 'id': uuid.UUID(name_of('kb', A))},
        )
        await session.commit()

    assert (await delete).status_code == 409


async def test_a_name_is_taken_after_the_check(world, database, mover, caplog):
    # Others come before and after it, and have to go back.
    things = named(ALL)
    plan = await mover.check(things, C)
    taken = {
        'namespace': namespace_id(C),
        'name': f'{A} chatbot',
        'system_prompt': '',
        'llm_config_id': uuid.UUID(name_of('llm', A)),
    }
    async with database.begin() as connection:
        await connection.execute(insert(Chatbot).values(taken))

    await mover.apply(plan)

    assert problems(plan.blockers) == {'changed_meanwhile'}
    now = await owners(database)
    assert {now[id] for _, id in things} == {A}
    # Told apart from what trying again does not help with, and without the row.
    (logged,) = [r.message for r in caplog.records if 'SQLSTATE' in r.message]
    assert 'chatbots' in logged and '23505' in logged
    assert f'{A} chatbot' not in caplog.text


async def test_it_is_deleted_after_the_check(world, database, mover):
    plan = await mover.check(named(ALL), C)
    await execute(
        database,
        'UPDATE chatbots SET is_deleted = true WHERE id = :id',
        id=uuid.UUID(name_of('chatbot', A)),
    )

    await mover.apply(plan)

    assert problems(plan.blockers) == {'changed_meanwhile'}


async def refused(world, database, mover, plan, problem, message):
    """Applying ``plan`` is refused for this, and changes nothing."""
    before = await tables(database), dict(world.files)

    await mover.apply(plan)

    (blocker,) = plan.blockers
    assert blocker['problem'] == problem
    assert blocker['message'].startswith(message)
    assert (await tables(database), world.files) == before


NEW_USES = {
    'a model of another namespace': (
        'UPDATE chatbots SET llm_config_id = :zebra_llm WHERE id = :chatbot',
        f"Chatbot '{A} chatbot' changed",
    ),
    'a new user of what moves': (
        'INSERT INTO chatbots (id, namespace, name, system_prompt, llm_config_id, '
        'enabled, is_original, is_deleted, created_at, updated_at) VALUES '
        "(gen_random_uuid(), :apple, 'late chatbot', '', :apple_llm, TRUE, TRUE, "
        'FALSE, now(), now())',
        "Chatbot 'late chatbot' changed",
    ),
    'a new id in a text': (
        'UPDATE voice_agents SET system_prompt = '
        "'Use ' || CAST(:zebra_kb AS text) WHERE id = :voice_agent",
        f"Voice agent '{A} voice' changed",
    ),
}


@pytest.mark.parametrize('change', NEW_USES)
async def test_a_new_use_after_the_check(world, database, mover, change):
    statement, message = NEW_USES[change]
    plan = await mover.check(named(ALL), C)
    assert plan.blockers == []
    values = {
        'apple': namespace_id(A),
        'apple_llm': uuid.UUID(name_of('llm', A)),
        'zebra_llm': uuid.UUID(name_of('llm', B)),
        'zebra_kb': name_of('kb', B),
        'chatbot': uuid.UUID(name_of('chatbot', A)),
        'voice_agent': uuid.UUID(name_of('voice_agent', A)),
    }
    await execute(
        database,
        statement,
        **{k: v for k, v in values.items() if f':{k}' in statement},
    )

    await refused(world, database, mover, plan, 'changed_meanwhile', message)


@pytest.mark.parametrize(
    'kind, things',
    [
        ('function', [('function', 'function')]),
        # With the secret it uses.
        ('api_service', [('api_service', 'api_service'), ('secret', 'secret')]),
    ],
)
async def test_a_file_that_stays_changes_after_the_check(
    world, database, mover, kind, things
):
    # Without agents and workflows, whose files are written.
    plan = await mover.check(named(things), C)
    assert plan.blockers == []
    world.files[BUCKET, stored_path(kind, A)] += b'# saved in between'

    message = f"{kind.replace('_', ' ')} '".capitalize()
    await refused(world, database, mover, plan, 'changed_meanwhile', message)


HARMLESS = {
    'another namespace uses something else of its own': (
        'UPDATE chatbots SET system_prompt = '
        "'Use ' || CAST(:zebra_llm AS text) WHERE id = :zebra_chatbot"
    ),
    'the old namespace is renamed': (
        "UPDATE namespaces SET name = 'grape' WHERE id = :apple"
    ),
    'a tool is detached': (
        'DELETE FROM voice_agent_tool_associations WHERE id = :link'
    ),
}


@pytest.mark.parametrize('change', HARMLESS)
async def test_what_does_not_stop_a_move(world, database, mover, change):
    statement = HARMLESS[change]
    plan = await mover.check(named(ALL), C)
    assert plan.blockers == []
    values = {
        'apple': namespace_id(A),
        'zebra_llm': name_of('llm', B),
        'zebra_chatbot': uuid.UUID(name_of('chatbot', B)),
        'link': uuid.UUID(name_of('tool_association', A)),
    }
    await execute(
        database,
        statement,
        **{k: v for k, v in values.items() if f':{k}' in statement},
    )

    await mover.apply(plan)

    assert plan.blockers == []
    now = await owners(database)
    assert {now[id] for _, id in named(ALL)} == {C}


async def test_rows_that_cannot_be_read_again(world, database, mover, monkeypatch):
    plan = await mover.check(named(ALL), C)
    assert plan.blockers == []
    from floware.namespace_move import mover as module

    load = module.load_row_uses

    async def one_fails(db_client):
        snapshot = await load(db_client)
        snapshot.failed_queries.append(Unread('chatbot text', 'ProgrammingError'))
        return snapshot

    monkeypatch.setattr(module, 'load_row_uses', one_fails)

    message = 'Could not read chatbot text: ProgrammingError.'
    await refused(world, database, mover, plan, 'not_checked', message)


# --- What only a warning or a list shows --------------------------------------


@pytest.mark.parametrize(
    'statement, source',
    [
        (
            'UPDATE voice_agent_tool_associations SET config_overrides = '
            "jsonb_build_object('kb', CAST(:base AS text)) WHERE id = :id",
            ('voice_agent', 'tool_association'),
        ),
        (
            'UPDATE voice_agent_tools SET config = '
            "jsonb_build_object('body', CAST(:base AS text)) WHERE id = :id",
            ('voice_tool', 'tool'),
        ),
    ],
)
async def test_a_knowledge_base_named_in_a_tool(world, database, statement, source):
    kind, name = source
    await execute(
        database, statement, base=name_of('kb', A), id=uuid.UUID(name_of(name, A))
    )

    answer = await move(world, [('knowledge_base', 'kb')], status=409)

    assert ends(answer['blockers']) == {(kind, 'knowledge_base')}


@pytest.mark.parametrize('other', [B, 'default'])
async def test_a_datasource_of_the_same_bucket(world, database, other):
    await execute(
        database,
        "UPDATE datasource SET namespace = :other, config = config || '"
        '{"bucket_name": "apple-files", "aws_secret_access_key": "TOP-SECRET"}'
        "' WHERE id = :id",
        other=namespace_id(other),
        id=uuid.UUID(name_of('file_datasource', B)),
    )

    answer = await move(world, [('datasource', 'file_datasource')], dry_run=True)

    (warning,) = [w for w in answer['warnings'] if w['problem'] == 'same_place']
    assert warning['target']['id'] == name_of('file_datasource', B)
    assert 'TOP-SECRET' not in json.dumps(answer)


async def test_a_knowledge_base_takes_its_documents_along(world):
    answer = await move(world, [('knowledge_base', 'kb')], dry_run=True)

    (warning,) = [w for w in answer['warnings'] if w['problem'] == 'takes_along']
    assert warning['count'] == 1


INDEX_STATUS = (
    'UPDATE knowledge_base_documents SET index_status = :status '
    'WHERE knowledge_base_id = :base'
)


@pytest.mark.parametrize('status', ['QUEUED', 'IN_PROGRESS'])
async def test_documents_that_are_still_being_indexed(world, database, status):
    base = name_of('kb', A)
    await execute(database, INDEX_STATUS, status=status, base=uuid.UUID(base))

    answer = await move(world, [('knowledge_base', 'kb')], status=409)

    (blocker,) = answer['blockers']
    assert (blocker['problem'], blocker['count']) == ('being_indexed', 1)
    assert blocker['source']['id'] == base
    assert (await owners(database))[base] == A


@pytest.mark.parametrize('status', ['COMPLETE', 'FAILED', None])
async def test_documents_that_are_done(world, database, status):
    base = name_of('kb', A)
    await execute(database, INDEX_STATUS, status=status, base=uuid.UUID(base))
    # Those of others do not matter.
    other = uuid.UUID(name_of('kb', B))
    await execute(database, INDEX_STATUS, status='QUEUED', base=other)

    await move(world, [('knowledge_base', 'kb')])

    assert (await owners(database))[base] == C


async def test_a_document_that_is_added_after_the_check(world, database, mover):
    base = name_of('kb', A)
    plan = await mover.check([('knowledge_base', base)], C)
    assert plan.blockers == []
    await execute(database, INDEX_STATUS, status='QUEUED', base=uuid.UUID(base))

    await mover.apply(plan)

    (blocker,) = plan.blockers
    assert blocker['problem'] == 'changed_meanwhile'
    assert blocker['message'].startswith('Knowledge base')
    assert (await owners(database))[base] == A


async def listed(world, ns):
    response = await world.client.get(f'{V1}/namespaces/{ns}/resources')
    assert response.status_code == 200, response.text
    resources = response.json()['data']['data']['resources']
    assert 'apple-db-password' not in response.text
    can = {thing['kind']: (thing['movable'], thing['copyable']) for thing in resources}
    assert {kind: yes for kind, yes in can.items() if yes != (True, True)} == {
        kind: yes
        for kind, yes in {
            'configuration': (False, True),
            'email_connection': (True, False),
            'guardrail_policy': (False, False),
            'image_knowledge_base': (True, False),
            'scheduled_job': (True, False),
            'trigger': (False, False),
        }.items()
        if kind in can
    }
    return {(thing['kind'], thing['id']) for thing in resources}


async def test_what_is_in_a_namespace(world, database):
    everything = {
        *named(ALL),
        ('configuration', name_of('configuration', A)),
    }
    found = await listed(world, A)
    # A configuration is listed by id, which the seeds do not name.
    kinds = {kind for kind, _ in everything} | {'guardrail_policy'}
    assert {kind for kind, _ in found} == kinds
    assert {t for t in everything if t[0] != 'configuration'} <= found
    assert len(found) == len(everything) + 1

    base = [('knowledge_base', 'kb')]
    assert await listed(world, 'default') == set()
    await move(world, base, 'default')
    assert await listed(world, 'default') == set(named(base))

    await execute(
        database,
        'UPDATE chatbots SET is_deleted = true WHERE id = :id',
        id=uuid.UUID(name_of('chatbot', A)),
    )
    assert ('chatbot', name_of('chatbot', A)) not in await listed(world, A)

    response = await world.client.get(f'{V1}/namespaces/nowhere/resources')
    assert response.status_code == 404
