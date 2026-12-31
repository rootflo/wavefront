"""``default`` holds what was there before namespaces. It is one like any other: what
is in it can be used only from there, or as a copy.
"""

import logging

import pytest
from db_repo_module.ownership import OWNED
from namespace_app import settle
from namespace_seeds import A, B, BUCKET, name_of, namespace_id, stored_path
from namespaces_module import enforcement
from route_check import HEADER
from test_copying import copy
from test_indirect_paths import LISTS, listed
from test_moving import MODEL, V1, execute

ASK = {'inputs': [{'role': 'user', 'content': 'Hello'}], 'output_json_enabled': False}


@pytest.fixture
async def zebra_in_default(database, files):
    """Where everything was put that had no namespace. Before floware starts, which
    then loads the API services."""
    for table in sorted(OWNED - {'guardrail_policies'}):
        await execute(
            database,
            f"UPDATE {table} SET namespace = 'default' WHERE namespace = :zebra",
            zebra=namespace_id(B),
        )
    for kind in ('agent', 'workflow'):
        path = stored_path(kind, B)
        file = files.pop((BUCKET, path))
        files[BUCKET, path.replace(namespace_id(B), 'default')] = file


@pytest.mark.parametrize('path, kind', LISTS.items())
async def test_its_things_are_not_for_everyone(zebra_in_default, world, path, kind):
    name = name_of(kind, B)

    async def shown_to(ns):
        everything = await world.client.get(f'{V1}/{path}', headers={HEADER: ns})
        assert everything.is_success, everything.text
        return listed(everything.json(), name) is not None

    assert await shown_to('default')
    assert not await shown_to(A)
    if kind == 'configuration':
        return  # They are read by namespace and key.
    # First from there, so that what is cached by its id is `default`'s.
    for ns, statuses in (('default', (200,)), (A, (400, 404))):
        one = await world.client.get(f'{V1}/{path}/{name}', headers={HEADER: ns})
        assert one.status_code in statuses, one.text


async def ask(world, kind):
    world.cache.values.clear()
    world.outside.calls.clear()
    response = await world.client.post(
        f'/floware/v2/{kind}s/{name_of(kind, A)}/inference',
        headers={HEADER: A},
        json=ASK,
    )
    await settle()
    return response, any('apple-model' in call for call in world.outside.calls)


@pytest.mark.parametrize('kind', ['agent', 'workflow'])
async def test_a_model_that_was_left_there(world, database, caplog, kind):
    """The way to `enforce`: nothing stops in `report`, and a copy solves it."""
    await execute(
        database,
        "UPDATE llm_inference_config SET namespace = 'default' WHERE namespace = :apple",
        apple=namespace_id(A),
    )
    for mode in ('off', 'report'):
        caplog.clear()
        enforcement.start_enforcement(mode)
        with caplog.at_level(logging.WARNING):
            response, reached = await ask(world, kind)
        assert response.is_success and reached, response.text
        logged = [each for each in caplog.records if 'namespace' in each.getMessage()]
        assert bool(logged) == (mode == 'report')

    enforcement.start_enforcement('enforce')
    response, reached = await ask(world, kind)
    assert not response.is_success and not reached

    await copy(world, MODEL, A, ns='default')
    response, reached = await ask(world, kind)
    assert response.is_success and reached, response.text


async def test_one_that_is_called_shared(world):
    """The name means nothing any more."""
    made = await world.client.post(f'{V1}/namespaces', json={'name': 'shared'})
    assert made.is_success, made.text
    secret = {'name': 'THEIRS', 'value': 'x'}
    response = await world.client.post(
        f'{V1}/secrets', headers={HEADER: 'shared'}, json=secret
    )
    assert response.is_success, response.text

    for ns, expected in (('shared', True), (A, False)):
        response = await world.client.get(f'{V1}/secrets', headers={HEADER: ns})
        assert response.is_success, response.text
        assert ('THEIRS' in response.text) == expected


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
@pytest.mark.parametrize('kind', ['agent', 'workflow'])
async def test_without_a_header(zebra_in_default, world, caplog, mode, kind):
    """It is what there is for whoever names nothing. Until `enforce`, what is
    elsewhere is found and can be changed as before."""
    enforcement.start_enforcement(mode)
    things = f'{V1}/{kind}-management/{kind}s'

    async def seen_and_changed(ns):
        thing = f'{things}/{name_of(kind, ns)}'
        read = await world.client.get(thing)
        content = read.json()['data'].get('yaml_content', '') if read.is_success else ''
        changed = await world.client.put(thing, content=content or 'x: 1')
        return read.status_code, changed.status_code != 404

    assert await seen_and_changed(B) == (200, True)
    assert 'would_refuse' not in caplog.text

    found = await seen_and_changed(A)
    assert found == ((404, False) if mode == 'enforce' else (200, True))
    assert ('would_refuse' in caplog.text) == (mode == 'report')


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_what_is_made_without_a_header(world, caplog, mode):
    enforcement.start_enforcement(mode)

    made = await world.client.post(f'{V1}/secrets', json={'name': 'NEW', 'value': 'x'})

    assert made.is_success, made.text
    assert 'would_refuse' not in caplog.text
    listed = await world.client.get(f'{V1}/secrets', headers={HEADER: 'default'})
    assert 'NEW' in listed.text


@pytest.mark.parametrize('kind', ['agent', 'workflow'])
async def test_an_address_that_names_the_namespace(world, kind):
    """Such as those from before there was a header."""
    name = name_of(f'{kind}_name', A)

    async def call(called, headers):
        address = f'{V1}/{kind}s/{called}/{name}/inference'
        return await world.client.post(address, headers=headers, json=ASK)

    for called in (A, namespace_id(A)):
        response = await call(called, {})
        assert response.is_success, response.text
    for called, headers in ((B, {}), ('default', {}), (A, {HEADER: B})):
        response = await call(called, headers)
        assert not response.is_success, response.text
        assert response.status_code in (400, 404), response.text
