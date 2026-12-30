"""Someone who is refused zebra by the authz provider, and is no admin of everything."""

import json
import re

import pytest
from floware.authorization.namespace_scope import needs_whole_deployment
from namespace_app import SERVICE, USER
from namespace_seeds import A, B, name_of, namespace_id
from namespaces_module import enforcement
from route_check import HEADER, shows
from test_every_route import SNAPSHOT

V1 = '/floware/v1'
OF_A = namespace_id(A)


@pytest.fixture
def limited(world):
    world.who.principal, world.admin.all_namespaces = USER, False
    world.admin.only = {namespace_id(A), 'default'}
    return world


@pytest.mark.parametrize('names', [[A, 'default'], [A], []])
async def test_they_are_offered_only_what_they_may_use(limited, names):
    """Also when `default`, which a request without a header is for, is not."""
    limited.admin.only = {'default' if name == 'default' else OF_A for name in names}

    response = await limited.client.get(f'{V1}/namespaces')

    answer = response.json()['data']['data']
    assert [each['name'] for each in answer['namespaces']] == names
    assert (answer['count'], answer['enforcement']) == (len(names), 'enforce')
    assert not shows(response.text)


async def test_who_may_not_use_default_has_to_name_another(limited):
    limited.admin.only = {OF_A}
    agent = f'{V1}/agent-management/agents/{name_of("agent", A)}'

    for headers, status in (({}, 403), ({HEADER: A}, 200)):
        response = await limited.client.get(agent, headers=headers)
        assert response.status_code == status, response.text
    refused = await limited.client.get(f'{V1}/namespaces', headers={HEADER: B})
    assert refused.status_code == 403


@pytest.mark.parametrize('principal, called', [(USER, '*'), (SERVICE, A)])
async def test_who_may_use_everything_is_offered_everything(world, principal, called):
    """One of our own services also while it works in one of them."""
    world.who.principal = principal
    world.admin.only = set() if principal is SERVICE else None
    response = await world.client.get(f'{V1}/namespaces', headers={HEADER: called})

    names = [each['name'] for each in response.json()['data']['data']['namespaces']]
    assert names == [A, 'default', B]


@pytest.mark.parametrize('called', [B, namespace_id(B), '*'])
async def test_what_they_may_not_use(limited, caplog, called):
    """By its id, so that it does not matter how the namespace is called."""
    agent = f'{V1}/agent-management/agents/{name_of("agent", B)}'

    response = await limited.client.get(agent, headers={HEADER: called})
    assert response.status_code == 403, response.text
    assert not shows(response.text)

    enforcement.start_enforcement('report')
    response = await limited.client.get(agent, headers={HEADER: called})
    assert response.status_code == 200, response.text
    assert 'what=namespaces' in caplog.text


async def test_what_is_for_every_namespace_is_out_of_reach(limited):
    """Although this user is an admin on every one of these routes."""
    tried = 0
    for route in json.loads(SNAPSHOT.read_text())['routes']:
        for method in route['methods']:
            if route['public'] or not any(
                needs_whole_deployment(action, method) for action in route['actions']
            ):
                continue
            path = re.sub(r'\{.*?\}', 'any', route['path'])
            for headers, answer in (
                ({}, 'cannot use every namespace'),
                ({HEADER: A}, 'applies to every namespace'),
            ):
                response = await limited.client.request(method, path, headers=headers)
                about = f'{method} {path} {headers}: {response.text}'
                assert response.status_code == 403, about
                assert answer in response.text, about
            tried += 1
    assert tried > 20
