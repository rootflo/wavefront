"""Which namespaces a caller may use. The authz provider decides."""

import pytest
from authz_module import (
    AuthzProvider,
    ResourceRef,
    enforcement,
    service_principal,
    user_principal,
)
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from authz_module.testing import ScriptedAuthorizer, StaticAuthenticator
from namespaces_module.access import may_use, may_use_all, never_ask, only_usable
from starlette.applications import Starlette
from starlette.requests import HTTPConnection

USER = user_principal('u1')
CLIENT = service_principal('hmac-service', attributes={'client_key': 'hmac_k'})
LISTED = [{'id': 'ns-a', 'name': 'a'}, {'id': 'ns-b', 'name': 'b'}]


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def connection(principal, authorizer):
    app = Starlette()
    app.state.authz_provider = AuthzProvider(StaticAuthenticator(principal), authorizer)
    state = {'principal': principal, 'authz_provider': app.state.authz_provider}
    scope = {'type': 'http', 'method': 'GET', 'path': '/', 'headers': []}
    return HTTPConnection({**scope, 'app': app, 'state': state})


def only(*ids):
    return ScriptedAuthorizer(lambda principal, action, resource: resource.id in ids)


async def test_the_provider_is_asked_about_one_namespace_by_its_id():
    authorizer = only('ns-a')
    for principal in (USER, CLIENT):
        conn = connection(principal, authorizer)
        assert await may_use(conn, principal, 'ns-a')
        assert not await may_use(conn, principal, 'ns-b')

    assert authorizer.calls[:2] == [
        (USER, 'namespaces:UseNamespace', ResourceRef('namespace', 'ns-a')),
        (USER, 'namespaces:UseNamespace', ResourceRef('namespace', 'ns-b')),
    ]


async def test_a_service_never_gets_every_namespace_by_asking():
    """To the default provider every service is an admin."""
    authorizer = ScriptedAuthorizer('*')

    assert await may_use_all(connection(USER, authorizer), USER)
    assert not await may_use_all(connection(CLIENT, authorizer), CLIENT)
    assert [principal for principal, *_ in authorizer.calls] == [USER]


@pytest.mark.parametrize(
    'mode, scope, expected',
    [
        ('off', narrowed_to('ns-a'), LISTED),
        ('report', narrowed_to('ns-a'), LISTED),
        ('enforce', narrowed_to('ns-a'), LISTED[:1]),
        ('enforce', None, LISTED[:1]),
        ('enforce', whole_deployment(), LISTED),
    ],
)
async def test_what_someone_can_choose_from(mode, scope, expected):
    enforcement.configure(mode)
    conn = connection(USER, only('ns-a'))

    with use_scope(scope):
        assert await only_usable(conn, LISTED) == expected


async def test_our_own_services_are_not_asked_about():
    enforcement.configure('enforce')
    authorizer = only()
    conn = connection(CLIENT, authorizer)
    never_ask(conn)

    with use_scope(narrowed_to('ns-a')):
        assert await only_usable(conn, LISTED) == LISTED
    assert authorizer.calls == []
