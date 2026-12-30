"""What the authz provider can decide by namespace, and naming one that does not exist."""

from uuid import uuid4

import pytest
from authz_module import Decision
from namespace_app import USER
from namespace_seeds import A, B, name_of, namespace_id
from namespaces_module import enforcement
from route_check import HEADER

V1 = '/floware/v1'
AGENTS = f'{V1}/agent-management/agents'


@pytest.fixture
def editor_of_a(world, monkeypatch):
    """May change agents in apple and only look at them in zebra, as a provider with
    a role for each namespace says it."""
    world.who.principal = USER
    decide, asked = world.admin.authorize, []

    async def by_namespace(principal, action, resource, ctx):
        asked.append((action, ctx.namespace))
        if action == 'agents:DeleteAgent' and ctx.namespace != namespace_id(A):
            return Decision.deny()
        return await decide(principal, action, resource, ctx)

    monkeypatch.setattr(world.admin, 'authorize', by_namespace)
    world.asked = asked
    return world


async def test_a_role_in_one_namespace_is_none_in_another(editor_of_a):
    of_b = f'{AGENTS}/{name_of("agent", B)}'

    assert (await editor_of_a.client.get(of_b, headers={HEADER: B})).is_success
    for called in (B, namespace_id(B), '*', None):
        headers = {HEADER: called} if called else {}
        refused = await editor_of_a.client.delete(of_b, headers=headers)
        assert refused.status_code == 403, refused.text

    allowed = await editor_of_a.client.delete(
        f'{AGENTS}/{uuid4()}', headers={HEADER: A}
    )
    assert allowed.status_code == 404, allowed.text


@pytest.mark.parametrize('called, told', [(None, 'default'), (A, namespace_id(A))])
async def test_it_is_told_the_id_or_the_default(editor_of_a, called, told):
    await editor_of_a.client.get(AGENTS, headers={HEADER: called} if called else {})

    assert ('agents:ListAgents', told) in editor_of_a.asked
    assert {namespace for _, namespace in editor_of_a.asked} == {told}


async def test_off_it_is_told_only_what_the_request_names(editor_of_a):
    enforcement.start_enforcement('off')

    await editor_of_a.client.get(AGENTS)
    await editor_of_a.client.get(AGENTS, headers={HEADER: A})

    assert {namespace for _, namespace in editor_of_a.asked} == {None, namespace_id(A)}


@pytest.mark.parametrize(
    'method, path, options',
    [
        ('GET', 'secrets', {'headers': {HEADER: 'mistyped'}}),
        ('GET', 'agent-management/agents', {'headers': {HEADER: 'mistyped'}}),
        ('GET', 'configurations/mistyped/any', {}),
    ],
)
async def test_a_mistyped_namespace_is_not_found(world, method, path, options):
    answer = await world.client.request(method, f'{V1}/{path}', **options)
    assert answer.status_code == 404, answer.text
    assert "'mistyped' does not exist" in answer.text
