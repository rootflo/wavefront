"""Renaming a namespace: everything in it stays, and whatever called it by its old
name keeps working. Through all of floware.
"""

import pytest
from namespace_seeds import A, B, name_of, namespace_id
from namespaces_module import enforcement
from route_check import HEADER, shows
from sqlalchemy import text
from test_indirect_paths import AGENT, LISTS, TOOL, WORKFLOW, listed, run, store
from test_moving import tables

V1 = '/floware/v1'
# What apple is called afterwards.
C = 'pear'
ASK = {'inputs': [{'role': 'user', 'content': 'Hello'}]}

however_called = pytest.mark.parametrize(
    'called', [C, A, namespace_id(A)], ids=['new name', 'old name', 'id']
)


async def rename(world):
    response = await world.client.patch(f'{V1}/namespaces/{A}', json={'name': C})
    assert response.status_code == 200, response.text


def names_in(answer):
    """What an answer calls namespaces, wherever it does."""
    if isinstance(answer, dict):
        if isinstance(answer.get('namespace'), str):
            yield answer['namespace']
        answer = list(answer.values())
    if isinstance(answer, list):
        for each in answer:
            yield from names_in(each)


async def test_only_the_name_changes(world, database):
    before, files = await tables(database), dict(world.files)

    await rename(world)

    after = await tables(database)
    assert {table for table in after if after[table] != before[table]} == {
        'namespaces',
        'namespace_old_names',
    }
    assert world.files == files


@however_called
async def test_it_is_found_by_every_name(world, called):
    paths = {
        'agent': f'{V1}/agent-management/agents/{name_of("agent", A)}',
        'policy': f'{V1}/guardrails/policies/{{}}',
        **{path: f'{V1}/{path}' for path in LISTS},
    }
    # Their answers do not say whose they are.
    without_a_name = [
        f'{V1}/configurations/{{}}/{name_of("configuration", A)}',
        f'{V1}/agentic-executions/{name_of("run", A)}',
        f'{V1}/storage/signed-url?resource_url={name_of("url_of_agent", A)}',
    ]
    # So that some of it is cached.
    for path in (*paths.values(), *without_a_name):
        response = await world.client.get(path.format(A), headers={HEADER: A})
        assert response.is_success, response.text

    await rename(world)

    for kind, path in paths.items():
        response = await world.client.get(path.format(called), headers={HEADER: called})
        assert response.is_success, response.text
        assert not shows(response.text)
        assert set(names_in(response.json())) == {C}, response.text
        if kind in LISTS:
            assert listed(response.json(), name_of(LISTS[kind], A)), response.text

    agents = f'{V1}/agent-management/agents'
    response = await world.client.get(
        agents, params={'namespace': called}, headers={HEADER: '*'}
    )
    assert listed(response.json(), name_of('agent', A)), response.text
    assert not shows(response.text)

    for path in without_a_name:
        response = await world.client.get(path.format(called), headers={HEADER: called})
        assert response.is_success, response.text


@however_called
async def test_runs_by_every_name(world, called):
    store(world, 'agent', AGENT, llm=name_of('llm', A), tool=TOOL)
    store(
        world,
        'workflow',
        WORKFLOW,
        llm=name_of('llm', A),
        agent_ref=f'{called}/{name_of("agent_name", A)}',
    )
    await rename(world)

    for kind in ('agent', 'workflow'):
        assert (await run(world, kind)).is_success
        name = name_of(f'{kind}_name', A)
        response = await world.client.post(
            f'{V1}/{kind}s/{called}/{name}/inference',
            headers={HEADER: called},
            json=ASK,
        )
        assert response.is_success, response.text


async def test_the_old_name_and_the_id_still_name_it(world):
    await rename(world)

    agent = f'{V1}/agent-management/agents/{name_of("agent", A)}'
    for called, status in ((C, 200), (A, 200), (namespace_id(A), 200), (B, 404)):
        response = await world.client.get(agent, headers={HEADER: called})
        assert response.status_code == status, response.text


@pytest.mark.parametrize('called', [A, namespace_id(A)], ids=['old name', 'id'])
async def test_no_new_one_is_made_when_off(world, database, called):
    """There, naming one that does not exist would create it."""
    enforcement.start_enforcement('off')
    await rename(world)

    response = await world.client.post(
        f'{V1}/agent-management/agents/new',
        params={'namespace': called},
        content=AGENT.format(llm=name_of('llm', A), tool=TOOL),
    )

    assert response.is_success, response.text
    assert set(names_in(response.json())) == {C}
    async with database.connect() as connection:
        names = await connection.scalars(text('SELECT name FROM namespaces'))
        assert {A, called} & set(names) == set()
        owner = await connection.scalar(
            text("SELECT namespace FROM agents WHERE name = 'new'")
        )
        assert owner == namespace_id(A)
