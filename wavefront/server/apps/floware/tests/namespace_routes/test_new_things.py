"""What is made with the header is in the namespace it names, in every mode. So with
the same header it can then be changed and deleted. `enforce` has `test_every_route.py`.
"""

import json
import re

import pytest
from db_repo_module.ownership import OWNED
from namespace_app import settle
from namespace_seeds import A, namespace_id
from route_check import (
    HEADER,
    Caller,
    ids_and_cases,
    with_things_of,
    works,
)
from test_every_route import CASES

V1 = '/floware/v1'
MAKES_SOMETHING_NEW = {
    f'{V1}/{path}'
    for path in (
        'agent-management/agents/{name}',
        'api-services',
        'chatbots',
        'datasources',
        'email-connections',
        'knowledge-bases',
        'llm-inference-configs',
        'message-processors',
        'oauth-apps',
        'scheduled-jobs',
        'secrets',
        'stt-configs',
        'telephony-configs',
        'tools',
        'tts-configs',
        'voice-agents',
        'workflow-management/workflows/{name}',
    )
}
CREATES = {
    route: case
    for route, case in CASES.items()
    if route.removeprefix('POST ') in MAKES_SOMETHING_NEW
}
SECRET = {'name': 'MADE_HERE', 'value': 'secret'}


@pytest.fixture(params=['off', 'report'])
def mode(request):
    return request.param


def test_every_kind_is_here():
    assert len(CREATES) == len(MAKES_SOMETHING_NEW)


@pytest.mark.parametrize('route, case', ids_and_cases(CREATES))
async def test_it_is_there_and_can_be_deleted(world, database, caplog, route, case):
    caller = Caller(world, route, case, database)
    before, *_ = await caller.state()

    made = await caller.call(A, with_things_of(A, ()))

    assert works(case, made), made.text
    if case.status:
        return
    assert 'would_refuse' not in caplog.text
    after, *_ = await caller.state()
    new = [json.loads(row) for table, row in after - before if table in OWNED]
    assert [row['namespace'] for row in new] == [namespace_id(A)]

    path = f'{caller.template.removesuffix("/{name}")}/{new[0]["id"]}'
    deleted = await world.client.delete(path, headers={HEADER: A})
    await settle()
    assert deleted.is_success, f'{path}: {deleted.text}'


async def test_it_can_be_changed(world):
    made = await world.client.post(f'{V1}/secrets', headers={HEADER: A}, json=SECRET)
    assert made.is_success, made.text
    id = re.search(r'"id": ?"([^"]+)"', made.text)[1]

    changed = await world.client.put(
        f'{V1}/secrets/{id}', headers={HEADER: A}, json={'value': 'changed'}
    )
    assert changed.is_success, changed.text


async def test_a_mistyped_namespace_is_refused(world):
    answer = await world.client.post(
        f'{V1}/secrets', headers={HEADER: 'mistyped'}, json=SECRET
    )
    assert answer.status_code == 404, answer.text
    assert "'mistyped' does not exist" in answer.text
