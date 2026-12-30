"""Moving agents and workflows, whose namespace is also in the paths of their files
and in the YAML of every workflow that names them. Through all of floware, in
``off`` unless a test says otherwise.
"""

import asyncio
import threading
import uuid

import pytest
from authz_module.scope import system_scope
from common_module.blocking_io import BlockingPoolBusyError
from db_repo_module.cache.cache_manager import CacheUnavailableError
from db_repo_module.models.agentic_trigger import AgenticTrigger
from floware.namespace_move.files import DefinitionFiles
from namespace_seeds import A, B, BUCKET, name_of, namespace_id
from namespaces_module import enforcement
from route_check import HEADER
from sqlalchemy import insert, text
from test_copying import copy
from test_moving import (  # noqa: F401 (off and mover are fixtures)
    C,
    MODEL,
    NAMES,
    V1,
    ends,
    execute,
    move,
    mover,
    named,
    off,
    owners,
    problems,
    tables,
)

AGENT, WORKFLOW = [('agent', 'agent')], [('workflow', 'workflow')]
AGENTS = f'{V1}/agent-management/agents'
WORKFLOWS = f'{V1}/workflow-management/workflows'
ASK = {'inputs': [{'role': 'user', 'content': 'Hello'}], 'output_json_enabled': False}

HELPER = """
agent:
  name: helper
  job: {job}
  model: {{provider: rootflo, model_id: {llm}, base_url: 'https://llm.example'}}
"""
# The workflow is called like the agent in one place, where it means the agent.
FLOW = """
# Asks apple/apple-agent first
arium:
  agents:
    - name: 'apple/apple-agent'   # pinned nowhere
    - name: checker
      job: {job}
      model: {{provider: rootflo, model_id: {llm}, base_url: 'https://llm.example'}}
  workflow:
    start: apple/apple-agent
    edges:
      - from: apple/apple-agent
        to: [checker]
    end: [checker]
"""
OUTER = """
arium:
  agents:
    - name: checker
      job: Check
      model: {{provider: rootflo, model_id: {llm}, base_url: 'https://llm.example'}}
  ariums:
    - name: apple/apple-workflow
  workflow:
    start: checker
    edges:
      - from: checker
        to: [apple-workflow]
    end: [apple-workflow]
"""


def written(yaml, job='Help'):
    return yaml.format(job=job, llm=name_of('llm', A))


def moved(yaml, name):
    """With this one's new name. A comment is not a name."""
    comment = '# Asks apple/apple-agent first'
    parts = yaml.split(comment)
    return comment.join(p.replace(f'apple/{name}', f'{C}/{name}') for p in parts)


def file(kind, ns, version=1):
    return BUCKET, f'{kind}s/{namespace_id(ns)}/apple-{kind}/{version}.yaml'


@pytest.fixture(autouse=True)
async def in_use(world, off):  # noqa: F811
    """apple's workflow calls apple's agent, and pear has a copy of their model."""
    await copy(world, MODEL)
    world.files[file('agent', A)] = written(HELPER).encode()
    world.files[file('agent', A, 2)] = written(HELPER, 'Help more').encode()
    world.files[file('workflow', A)] = written(FLOW).encode()
    world.cache.values.clear()


async def workflow_to_pear(world, database):
    """Without its agent, which only `off` and `report` let it be."""
    await execute(
        database,
        'UPDATE workflows SET namespace = :pear WHERE id = :id',
        pear=namespace_id(C),
        id=uuid.UUID(name_of('workflow', A)),
    )
    world.files[file('workflow', C)] = world.files.pop(file('workflow', A))


@pytest.fixture
async def apart(world, database, in_use):
    await workflow_to_pear(world, database)


def texts(world, kind='workflow'):
    """By namespace and version."""
    return {
        (NAMES[path.split('/')[1]], int(path.split('/')[3].removesuffix('.yaml'))): body
        for (_, path), body in world.files.items()
        if path.startswith(f'{kind}s/') and f'/apple-{kind}/' in path
        for body in [body.decode()]
    }


async def run(world, kind, status=201):
    response = await world.client.post(
        f'/floware/v2/{kind}s/{name_of(kind, A)}/inference', json=ASK
    )
    assert response.status_code == status, response.text
    return response


async def save(world, kind, yaml, **params):
    path = {'agent': AGENTS, 'workflow': WORKFLOWS}[kind]
    return await world.client.put(
        f'{path}/{name_of(kind, A)}', content=yaml, params=params
    )


async def test_alone_it_would_break(world, database):
    before = await tables(database), dict(world.files)

    for thing in (AGENT, WORKFLOW):
        answer = await move(world, thing, status=409)
        assert ends(answer['blockers']) == {('workflow', 'agent')}
        assert answer['rewritten'] == answer['moved'] == []

    assert (await tables(database), world.files) == before


async def test_both(world, database):
    await run(world, 'agent')
    await run(world, 'workflow')
    before = dict(world.files)

    dry = await move(world, AGENT + WORKFLOW, dry_run=True)
    assert world.files == before
    answer = await move(world, AGENT + WORKFLOW)

    assert dry == {**answer, 'dry_run': True}
    ((_, flow),) = named(WORKFLOW)
    assert [(r['id'], r['versions']) for r in answer['rewritten']] == [(flow, [1])]
    assert {'called_by_name', 'other_guardrails'} <= problems(answer['warnings'])
    now = await owners(database)
    assert {now[id] for _, id in named(AGENT + WORKFLOW)} == {C}

    # Every version is at its new path. The old files stay as they were.
    agent = [written(HELPER), written(HELPER, 'Help more')]
    assert texts(world, 'agent') == {
        (ns, number): body for ns in (A, C) for number, body in enumerate(agent, 1)
    }
    flow = written(FLOW)
    assert texts(world) == {(A, 1): flow, (C, 1): moved(flow, 'apple-agent')}
    assert {key: world.files[key] for key in before} == before

    # Whoever calls them by id notices nothing, although all was cached.
    await run(world, 'agent')
    await run(world, 'workflow')
    asked = {'inputs': ASK['inputs']}
    for ns, status in ((C, 201), (A, 404)):
        response = await world.client.post(
            f'{V1}/workflows/{ns}/apple-workflow/inference', json=asked
        )
        assert response.status_code == status, response.text

    # And back, which leaves everything as it was.
    await move(world, AGENT + WORKFLOW, A)
    assert {key: world.files[key] for key in before} == before
    await run(world, 'workflow')


@pytest.mark.parametrize(
    'called', ['plum', A, namespace_id(A)], ids=['new name', 'old name', 'id']
)
async def test_after_both_namespaces_were_renamed(world, called):
    for ns, name in ((A, 'plum'), (C, 'fig')):
        response = await world.client.patch(
            f'{V1}/namespaces/{ns}', json={'name': name}
        )
        assert response.status_code == 200, response.text
    flow = moved(written(FLOW), 'apple-agent')
    world.files[file('workflow', A)] = flow.replace(f'{C}/', f'{called}/').encode()
    world.cache.values.clear()
    await run(world, 'workflow')

    # Asked for by the target's old name, and written with its new one.
    answer = await move(world, AGENT + WORKFLOW)

    assert [r['name'] for r in answer['rewritten']] == ['apple-workflow']
    assert texts(world)[C, 1] == flow.replace(f'{C}/', 'fig/')
    await run(world, 'workflow')


async def test_an_agent_alone_changes_the_workflows_that_use_it(world, database, apart):
    world.files[file('workflow', C, 2)] = written(FLOW, 'Two').encode()
    await run(world, 'workflow')

    answer = await move(world, AGENT)

    ((_, flow),) = named(WORKFLOW)
    assert [(r['id'], r['versions']) for r in answer['rewritten']] == [(flow, [1, 2])]
    assert (await owners(database))[flow] == C
    assert texts(world) == {
        (C, 1): moved(written(FLOW), 'apple-agent'),
        (C, 2): moved(written(FLOW, 'Two'), 'apple-agent'),
    }
    await run(world, 'workflow')
    response = await world.client.get(f'{WORKFLOWS}/{flow}')
    assert 'pear/apple-agent' in response.text


async def test_a_workflow_in_a_workflow(world, database):
    outer = await world.client.post(
        f'{WORKFLOWS}/outer', params={'namespace': C}, content=written(OUTER)
    )
    assert outer.status_code == 201, outer.text

    # The agent is used two levels down, but named only by the inner one.
    answer = await move(world, AGENT + WORKFLOW)

    assert {r['name'] for r in answer['rewritten']} == {'apple-workflow', 'outer'}
    path = f'workflows/{namespace_id(C)}/outer/1.yaml'
    assert world.files[BUCKET, path].decode() == written(OUTER).replace(
        'apple/apple-workflow', 'pear/apple-workflow'
    )


async def test_triggers_go_along(world, database):
    ((_, agent),) = named(AGENT)
    async with database.begin() as connection:
        for name, status in (('live', 'active'), ('gone', 'deleted')):
            await connection.execute(
                insert(AgenticTrigger).values(
                    id=uuid.uuid5(uuid.NAMESPACE_OID, name),
                    name=name,
                    provider='gmail',
                    entity_type='agent',
                    entity_id=uuid.UUID(agent),
                    namespace=namespace_id(A),
                    status=status,
                    connection_id=uuid.UUID(name_of('email', A)),
                )
            )

    # The mailbox stays, so the trigger could not read it any more.
    answer = await move(world, AGENT + WORKFLOW, status=409)
    assert ends(answer['blockers']) == {('trigger', 'email_connection')}

    mail = [('email_connection', 'email'), ('oauth_app', 'oauth_app')]
    await move(world, AGENT + WORKFLOW + mail)
    now = await owners(database)
    for name in ('live', 'gone'):
        assert now[str(uuid.uuid5(uuid.NAMESPACE_OID, name))] == C


async def test_runs(world, database):
    answer = await move(world, AGENT + WORKFLOW, dry_run=True)
    # The seeds have one that waits. Those that are done do not count.
    (queued,) = [w for w in answer['warnings'] if w['problem'] == 'unfinished_runs']
    assert (queued['source']['kind'], queued['count']) == ('agent', 1)

    await execute(database, 'UPDATE async_agentic_executions SET namespace = NULL')
    answer = await move(world, AGENT + WORKFLOW, status=409)
    (unfiled,) = answer['blockers']
    assert (unfiled['problem'], unfiled['count']) == ('runs_without_namespace', 3)


async def test_a_name_that_cannot_be_changed(world):
    flow = written(FLOW).replace("'apple/apple-agent'", r'"apple\/apple-agent"')
    world.files[file('workflow', A)] = flow.encode()

    answer = await move(world, AGENT + WORKFLOW, status=409)

    assert problems(answer['blockers']) == {'cannot_rewrite'}
    assert texts(world) == {(A, 1): flow}


@pytest.mark.parametrize('together', [True, False])
async def test_a_file_that_cannot_be_read(
    world, database, monkeypatch, floware, together
):
    if not together:
        await workflow_to_pear(world, database)
    storage = floware.container.common.cloud_storage_manager()
    read = storage.read_file

    def broken(bucket, path):
        if path == file('workflow', A if together else C, 2)[1]:
            raise ConnectionError('no storage')
        return read(bucket, path)

    # This version may name the agent, for all anyone knows.
    monkeypatch.setattr(storage, 'read_file', broken)
    things = AGENT + WORKFLOW if together else AGENT
    answer = await move(world, things, status=409)
    assert problems(answer['blockers']) == {'not_checked'}


# --- When it breaks off --------------------------------------------------------


def fail_after(monkeypatch, storage, writes, error=ConnectionError('no storage')):
    """Only so many files can be written, and then one more only halfway."""
    save_file, left = storage.save_small_file, [writes]

    def save_small_file(*args, **kwargs):
        left[0] -= 1
        if left[0] == -1:
            raise error
        return save_file(*args, **kwargs)

    monkeypatch.setattr(storage, 'save_small_file', save_small_file)


@pytest.mark.parametrize('writes', range(4))
async def test_a_file_that_cannot_be_written(
    world, database, floware, monkeypatch, apart, writes
):
    """Two versions of the agent, then two of the workflow that is only changed."""
    world.files[file('workflow', C, 2)] = written(FLOW, 'Two').encode()
    before = await tables(database), dict(world.files)
    storage = floware.container.common.cloud_storage_manager()

    with monkeypatch.context() as patched:
        fail_after(patched, storage, writes)
        response = await world.client.post(
            f'{V1}/namespaces/{C}/resources',
            json={
                'items': [{'kind': 'agent', 'id': name_of('agent', A)}],
                'dry_run': False,
            },
        )
        assert response.status_code == 500

    assert (await tables(database), world.files) == before
    await run(world, 'workflow')

    await move(world, AGENT)
    assert all('pear/apple-agent' in body for body in texts(world).values())
    await run(world, 'workflow')


async def test_storage_is_too_busy(world, database, monkeypatch):
    before = await tables(database), dict(world.files)

    async def busy(*_):
        raise BlockingPoolBusyError('storage', 10.0)

    monkeypatch.setattr(DefinitionFiles, '_write', busy)
    await move_fails(world, 503)
    assert (await tables(database), world.files) == before


async def test_redis_is_down(world, database, monkeypatch):
    before = await tables(database), dict(world.files)

    def down(*_):
        raise CacheUnavailableError('no Redis')

    monkeypatch.setattr(world.cache, 'invalidating', down)
    await move_fails(world, 503)
    assert (await tables(database), world.files) == before


async def move_fails(world, status):
    items = [{'kind': kind, 'id': id} for kind, id in named(AGENT + WORKFLOW)]
    response = await world.client.post(
        f'{V1}/namespaces/{C}/resources', json={'items': items, 'dry_run': False}
    )
    assert response.status_code == status, response.text


async def test_the_commit_fails(world, database, mover, monkeypatch):  # noqa: F811
    before = await tables(database), dict(world.files)
    plan = await mover.check(named(AGENT + WORKFLOW), C)
    fail_the_commit(monkeypatch, before_it=True)

    with pytest.raises(ConnectionError):
        await mover.apply(plan)

    assert (await tables(database), world.files) == before


async def test_only_the_answer_to_the_commit_is_lost(
    world,
    database,
    mover,  # noqa: F811
    monkeypatch,
):
    plan = await mover.check(named(AGENT + WORKFLOW), C)
    fail_the_commit(monkeypatch, before_it=False)

    await mover.apply(plan)

    assert (await owners(database))[name_of('agent', A)] == C
    await run(world, 'workflow')


def fail_the_commit(monkeypatch, before_it):
    from sqlalchemy.ext.asyncio import AsyncSession

    commit = AsyncSession.commit

    async def fails(self):
        if not before_it:
            await commit(self)
        raise ConnectionError('no database')

    monkeypatch.setattr(AsyncSession, 'commit', fails)


async def test_floware_dies_before_the_commit(
    world,
    database,
    mover,  # noqa: F811
    apart,
):
    """The files are written, and no row has changed. The same move finishes it."""
    world.files[file('workflow', C, 2)] = written(FLOW, 'Two').encode()
    plan = await mover.check(named(AGENT), C)
    # One of the two workflow versions, too.
    await mover._files.write(plan.writes[:-1])

    answer = await move(world, AGENT)

    assert 'broken_already' not in problems(answer['warnings'])
    assert all('pear/apple-agent' in body for body in texts(world).values())
    await run(world, 'workflow')
    # Again, which only clears the caches.
    cached = f'workflow_yaml:{namespace_id(C)}:apple-workflow:1'
    world.cache.values[cached] = 'old'
    answer = await move(world, AGENT)
    assert (answer['moved'], answer['rewritten']) == ([], [])
    assert cached not in world.cache.values


async def test_moving_back_after_the_new_files_were_lost(world):
    """The move was saved, but its files were taken back as if it was not."""
    before = dict(world.files)
    await move(world, AGENT + WORKFLOW)
    world.files.clear()
    world.files.update(before)

    await move(world, AGENT + WORKFLOW, A)

    assert world.files == before
    await run(world, 'agent')
    await run(world, 'workflow')


async def test_the_caller_goes_away(world, database, monkeypatch):
    write, writing, go_on = DefinitionFiles.write, asyncio.Event(), asyncio.Event()

    async def slow(self, writes):
        writing.set()
        await go_on.wait()
        await write(self, writes)

    monkeypatch.setattr(DefinitionFiles, 'write', slow)
    request = asyncio.create_task(move(world, AGENT + WORKFLOW))
    await writing.wait()
    request.cancel()
    await asyncio.wait([request])
    go_on.set()

    async with asyncio.timeout(10):
        while (await owners(database))[name_of('agent', A)] != C:
            await asyncio.sleep(0.05)
    await run(world, 'workflow')


# --- Saves in between ----------------------------------------------------------


@pytest.mark.parametrize('change', ['file', 'new_version', 'deleted_version'])
async def test_it_changed_after_the_check(
    world,
    database,
    mover,  # noqa: F811
    apart,
    change,
):
    plan = await mover.check(named(AGENT), C)
    if change == 'deleted_version':
        response = await world.client.delete(
            f'{AGENTS}/{name_of("agent", A)}/versions/2'
        )
    else:
        # Of the workflow, which only has a name changed.
        params = {'create_new_version': True} if change == 'new_version' else {}
        response = await save(world, 'workflow', written(FLOW, 'Saved'), **params)
    assert response.status_code == 200, response.text
    before = await tables(database), dict(world.files)

    await mover.apply(plan)

    assert problems(plan.blockers) == {'changed_meanwhile'}
    assert (await tables(database), world.files) == before


async def versions_of(database, kind):
    """Every version's row, but for whose it is: that follows the move."""
    rows = text(f"SELECT to_jsonb(v) - 'namespace' FROM {kind}_versions v ORDER BY id")
    async with database.connect() as connection:
        return (await connection.scalars(rows)).all()


async def waits(database, task):
    """Until the task waits for a row that the move holds."""
    waiting = text(
        'SELECT count(*) FROM pg_stat_activity '
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(10):
        while not task.done():
            async with database.connect() as connection:
                if await connection.scalar(waiting):
                    return
            await asyncio.sleep(0.01)


# Where the move stands still while something is saved.
STEPS = ('changed', 'write', 'commit')


@pytest.mark.parametrize('new_version', [False, True])
@pytest.mark.parametrize('kind', ['agent', 'workflow'])
@pytest.mark.parametrize('step', STEPS)
async def test_a_save_during_the_move(
    world,
    database,
    mover,  # noqa: F811
    monkeypatch,
    apart,
    step,
    kind,
    new_version,
):
    """The agent moves, and the workflow only gets its new name."""
    plan = await mover.check(named(AGENT), C)
    before = await versions_of(database, kind)
    reached, go_on = asyncio.Event(), asyncio.Event()

    def stop(owner, name):
        original = getattr(owner, name)

        async def stops(*args):
            if asyncio.current_task() is moving:
                reached.set()
                await go_on.wait()
            return await original(*args)

        monkeypatch.setattr(owner, name, stops)

    if step == 'commit':
        from sqlalchemy.ext.asyncio import AsyncSession

        stop(AsyncSession, step)
    else:
        stop(DefinitionFiles, step)
    moving = asyncio.create_task(mover.apply(plan))
    await reached.wait()
    yaml = written({'agent': HELPER, 'workflow': FLOW}[kind], 'Saved')
    params = {'create_new_version': True} if new_version else {}
    saving = asyncio.create_task(save(world, kind, yaml, **params))
    await waits(database, saving)
    # Nobody may write now.
    assert not saving.done()
    go_on.set()
    await moving
    response = await saving

    assert plan.blockers == []
    assert response.status_code == 409, response.text
    assert 'was moved' in response.text
    # Refused as a whole: nothing of it is left, and the move is.
    assert not any(b'Saved' in body for body in world.files.values())
    assert await versions_of(database, kind) == before
    assert all('pear/apple-agent' in body for body in texts(world).values())
    await run(world, 'workflow')

    # After loading it again it can be saved.
    yaml = yaml.replace("'apple/", "'pear/").replace(' apple/', ' pear/')
    response = await save(world, kind, yaml, **params)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize('action', ['save', 'delete'])
@pytest.mark.parametrize('kind', ['agent', 'workflow'])
async def test_what_moves_away_from_the_caller(
    world,
    database,
    mover,  # noqa: F811
    monkeypatch,
    kind,
    action,
):
    """In `enforce`, someone in apple does not see it any more once it has moved."""
    before = await versions_of(database, kind)
    enforcement.start_enforcement('enforce')
    with system_scope('test'):
        plan = await mover.check(named(AGENT + WORKFLOW), C)
    assert plan.blockers == []
    reached, go_on = asyncio.Event(), asyncio.Event()
    write = DefinitionFiles.write

    async def stops(*args):
        reached.set()
        await go_on.wait()
        return await write(*args)

    monkeypatch.setattr(DefinitionFiles, 'write', stops)
    with system_scope('test'):
        moving = asyncio.create_task(mover.apply(plan))
    await reached.wait()
    path = f"{ {'agent': AGENTS, 'workflow': WORKFLOWS}[kind]}/{name_of(kind, A)}"
    headers = {HEADER: A}
    if action == 'save':
        yaml = written({'agent': HELPER, 'workflow': FLOW}[kind], 'Saved')
        request = world.client.put(
            path, content=yaml, params={'create_new_version': True}, headers=headers
        )
    else:
        request = world.client.delete(path, headers=headers)
    acting = asyncio.create_task(request)
    await waits(database, acting)
    assert not acting.done()
    go_on.set()
    await moving
    response = await acting

    assert plan.blockers == []
    assert response.status_code == (409 if action == 'save' else 404), response.text
    # Every version is still there, with its file, and there is no other.
    enforcement.start_enforcement('off')
    assert await versions_of(database, kind) == before
    live = {1, 2} if kind == 'agent' else {1}
    assert {v for ns, v in texts(world, kind) if ns == C} == live


@pytest.mark.parametrize('kind', ['agent', 'workflow'])
@pytest.mark.parametrize('new_version', [False, True])
async def test_a_move_during_a_save(
    world,
    database,
    floware,
    mover,  # noqa: F811
    monkeypatch,
    apart,
    kind,
    new_version,
):
    """The save has begun to write: it is kept, and the move has to look again."""
    plan = await mover.check(named(AGENT), C)
    storage = floware.container.common.cloud_storage_manager()
    save_file = storage.save_small_file
    reached, go_on = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        reached.set()
        assert go_on.wait(10)
        return save_file(*args, **kwargs)

    monkeypatch.setattr(storage, 'save_small_file', slow)
    yaml = written({'agent': HELPER, 'workflow': FLOW}[kind], 'Saved')
    params = {'create_new_version': True} if new_version else {}
    saving = asyncio.create_task(save(world, kind, yaml, **params))
    await asyncio.to_thread(reached.wait, 10)
    moving = asyncio.create_task(mover.apply(plan))
    await asyncio.wait([moving], timeout=0.5)
    assert not moving.done()
    go_on.set()
    response = await saving
    await moving

    assert response.status_code == 200, response.text
    assert problems(plan.blockers) == {'changed_meanwhile'}
    version = 3 if new_version else 1
    assert texts(world, kind)[A if kind == 'agent' else C, version] == yaml

    # Again: what was saved moves too.
    monkeypatch.setattr(storage, 'save_small_file', save_file)
    await move(world, AGENT)
    expected = {'agent': yaml, 'workflow': moved(yaml, 'apple-agent')}
    assert texts(world, kind)[C, version] == expected[kind]


async def test_what_a_workflow_uses_is_deleted_during_the_save(
    world, database, monkeypatch
):
    from agents_module.services import workflow_crud_service as module

    held_in_place = module.held_in_place

    def after_a_delete(*args):
        class Deleted:
            async def __aenter__(self):
                await execute(
                    database,
                    'DELETE FROM agent_versions WHERE agent_id = :id',
                    id=uuid.UUID(name_of('agent', A)),
                )
                await execute(
                    database,
                    'DELETE FROM agents WHERE id = :id',
                    id=uuid.UUID(name_of('agent', A)),
                )
                self.held = held_in_place(*args)
                return await self.held.__aenter__()

            async def __aexit__(self, *error):
                return await self.held.__aexit__(*error)

        return Deleted()

    monkeypatch.setattr(module, 'held_in_place', after_a_delete)
    before = dict(world.files)

    response = await save(world, 'workflow', written(FLOW, 'Saved'))

    assert response.status_code == 409, response.text
    assert world.files == before


async def test_two_saves_do_not_wait_for_each_other(world, database):
    ids = [uuid.UUID(name_of(kind, A)) for kind in ('agent', 'workflow')]
    async with database.connect() as held:
        for table, id in zip(('agents', 'workflows'), ids):
            await held.execute(
                text(f'SELECT id FROM {table} WHERE id = :id FOR SHARE'), {'id': id}
            )
        async with asyncio.timeout(5):
            for kind, yaml in (('agent', HELPER), ('workflow', FLOW)):
                for params in ({}, {'create_new_version': True}):
                    response = await save(world, kind, written(yaml), **params)
                    assert response.status_code == 200, response.text


async def test_saving_one_of_another_namespace_says_no_more_than_before(world):
    """The lock looks everywhere, but only once the usual checks have passed."""
    enforcement.start_enforcement('enforce')
    response = await world.client.put(
        f'{WORKFLOWS}/{name_of("workflow", B)}',
        content=written(FLOW),
        headers={HEADER: A},
    )
    assert response.status_code == 404
