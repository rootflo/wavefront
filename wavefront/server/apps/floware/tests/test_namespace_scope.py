"""The scope each request runs in, from who called and the header they sent."""

import logging
from types import SimpleNamespace

import pytest
from authz_module import (
    ANONYMOUS,
    AccessDenied,
    AuthzProvider,
    ResourceRef,
    enforcement,
    service_principal,
    user_principal,
)
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)
from authz_module.testing import ScriptedAuthorizer, StaticAuthenticator
from common_module.runtime_settings import RuntimeSettings
from db_repo_module import namespace_names
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from floware.authorization import RequireAuthMiddleware
from floware.authorization.namespace_scope import (
    NamespaceScopeMiddleware,
    needs_whole_deployment,
    request_scope,
    warn_without_platform_services,
)
from floware.middleware import setup as middleware_setup

pytestmark = pytest.mark.usefixtures('made_up_namespaces')

USER = user_principal('u1')
SERVICE = service_principal('svc')

OWN_SPIFFE_ID = 'spiffe://cluster.local/ns/wavefront/sa/wavefront'
ADMIN = user_principal('admin')
PASSTHROUGH = service_principal('passthrough')
OWN_ON_MESH = service_principal('service-mesh', attributes={'spiffe_id': OWN_SPIFFE_ID})
CLIENT_ON_MESH = service_principal(
    'service-mesh',
    attributes={'spiffe_id': 'spiffe://cluster.local/ns/client/sa/backend'},
)
HMAC = service_principal('hmac-service', attributes={'client_key': 'hmac_k'})

# What the provider says USER, HMAC and CLIENT_ON_MESH may use below. It is asked
# with the id. A header has the name.
THEIRS = frozenset({'ns-a', 'ns-b', 'default'})


def id_of(name):
    # What does not exist stands for itself.
    unchanged = (None, '*', 'default', 'no-such-namespace')
    return name if name in unchanged else f'ns-{name}'


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.mark.parametrize(
    'principal, header, expected',
    [
        (USER, 'acme', narrowed_to('acme')),
        (USER, 'default', narrowed_to('default')),
        (USER, '*', whole_deployment()),
        (USER, None, without_header()),
        (USER, '', without_header()),
        (SERVICE, 'acme', narrowed_to('acme')),
        (SERVICE, '*', whole_deployment()),
        (SERVICE, None, without_header()),
        (SERVICE, '', without_header()),
        (ANONYMOUS, 'acme', None),
        (ANONYMOUS, '*', None),
        (ANONYMOUS, None, None),
    ],
)
def test_scope_of_a_request(principal, header, expected):
    for mode in ('off', 'report'):
        enforcement.configure(mode)
        assert request_scope(principal, header) == expected

    enforcement.configure('enforce')
    if expected == without_header():
        # Then it is no different from naming it.
        expected = narrowed_to('default')
    assert request_scope(principal, header) == expected


def _asgi_scope(principal=None, header=None):
    headers = [(b'x-flo-namespace', header)] if header else []
    state = {'principal': principal} if principal else {}
    return {
        'type': 'http',
        'method': 'GET',
        'path': '/v1/agents',
        'headers': headers,
        'state': state,
    }


async def _seen_by_app(asgi_scope):
    seen = []

    async def app(scope, receive, send):
        seen.append(current_scope())

    await NamespaceScopeMiddleware(app)(asgi_scope, None, None)
    return seen


async def test_the_scope_ends_with_the_request():
    assert await _seen_by_app(_asgi_scope(USER, b'acme')) == [narrowed_to('ns-acme')]
    assert current_scope() is None


async def test_a_request_never_inherits_a_scope():
    with use_scope(whole_deployment()):
        assert await _seen_by_app(_asgi_scope(SERVICE)) == [without_header()]
        assert current_scope() == whole_deployment()


async def test_a_request_without_a_principal_has_no_scope():
    assert await _seen_by_app(_asgi_scope(header=b'*')) == [None]


async def test_the_scope_ends_when_the_app_fails():
    async def app(scope, receive, send):
        raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        await NamespaceScopeMiddleware(app)(_asgi_scope(USER), None, None)
    assert current_scope() is None


def test_a_streamed_body_and_a_sync_route_see_the_scope():
    app = FastAPI()

    @app.get('/stream')
    async def stream():
        async def body():
            yield current_scope().active

        return StreamingResponse(body())

    @app.get('/sync')
    def sync():
        return current_scope().active

    app.add_middleware(NamespaceScopeMiddleware)

    @app.middleware('http')
    async def sign_in(request, call_next):
        request.state.principal = USER
        return await call_next(request)

    client = TestClient(app, headers={'x-flo-namespace': 'acme'})
    assert client.get('/stream').text == 'ns-acme'
    assert client.get('/sync').json() == 'ns-acme'


def test_it_runs_directly_inside_require_auth(monkeypatch):
    monkeypatch.setattr(middleware_setup, 'instrument_fastapi', lambda app: None)
    app = FastAPI()
    middleware_setup.add_middlewares(
        app,
        runtime=RuntimeSettings(
            app_env='dev',
            floware_base_url='http://localhost:8001',
            allowed_origins=('http://localhost:5173',),
            worker_count=1,
            uvicorn_log_level='critical',
        ),
        hmac_routes=[],
        mtls_allowed_namespaces=[],
    )

    # Outermost first
    order = [middleware.cls for middleware in app.user_middleware]
    assert order.index(NamespaceScopeMiddleware) == (
        order.index(RequireAuthMiddleware) + 1
    )


# Who gets what, once namespaces are checked


class App:
    """What is behind the middleware, and who is let through to it."""

    def __init__(self, allowed=THEIRS):
        self.scopes = []
        self.allowed = allowed
        self.authorizer = ScriptedAuthorizer(self._decide)

    def _decide(self, principal, action, resource):
        if isinstance(self.allowed, Exception):
            raise self.allowed
        if action == 'namespaces:UseNamespace':
            return principal is ADMIN or resource.id in self.allowed
        # A service counts as an admin everywhere, so this must not be asked.
        assert not principal.is_service
        return principal is ADMIN

    async def __call__(self, scope, receive, send):
        self.scopes.append(current_scope())

    async def call(
        self, principal, header=None, method='GET', actions=(), in_address=None
    ):
        """The status and body of a refusal, or None when the app was reached."""
        asgi_scope = _asgi_scope(principal, header.encode() if header else None)
        asgi_scope['method'] = method
        if in_address:
            asgi_scope['path_params'] = {'namespace': in_address}
        asgi_scope['state'] |= {
            'authz_actions': actions,
            'authz_provider': AuthzProvider(
                StaticAuthenticator(principal), self.authorizer
            ),
        }
        sent = []

        async def send(message):
            sent.append(message)

        middleware = NamespaceScopeMiddleware(self, platform_services=[OWN_SPIFFE_ID])
        await middleware(asgi_scope, None, send)
        if not sent:
            return None
        return SimpleNamespace(status=sent[0]['status'], body=sent[1]['body'])


EVERYTHING = whole_deployment()
NONE_NAMED = without_header()


@pytest.mark.parametrize('mode', ['report', 'enforce'])
@pytest.mark.parametrize(
    'principal, header, expected',
    [
        (ANONYMOUS, 'a', None),
        (ANONYMOUS, None, None),
        *(
            row
            for ours in (PASSTHROUGH, OWN_ON_MESH)
            for row in [
                (ours, '*', EVERYTHING),
                (ours, 'c', narrowed_to('ns-c')),
                (ours, 'default', narrowed_to('default')),
            ]
        ),
        (ADMIN, None, NONE_NAMED),
        (ADMIN, '*', EVERYTHING),
        (ADMIN, 'c', narrowed_to('ns-c')),
        (ADMIN, 'default', narrowed_to('default')),
        (USER, None, NONE_NAMED),
        (USER, 'a', narrowed_to('ns-a')),
        (USER, 'default', narrowed_to('default')),
        *(
            row
            for other in (HMAC, CLIENT_ON_MESH)
            for row in [
                (other, 'a', narrowed_to('ns-a')),
                (other, None, NONE_NAMED),
            ]
        ),
    ],
)
async def test_who_gets_what(mode, principal, header, expected, caplog):
    enforcement.configure(mode)
    app = App()

    assert await app.call(principal, header) is None

    if expected is NONE_NAMED and mode == 'enforce':
        expected = narrowed_to('default')
    assert app.scopes == [expected]
    assert not caplog.records


@pytest.mark.parametrize('principal', [PASSTHROUGH, OWN_ON_MESH])
@pytest.mark.parametrize('header', [None, ''])
@pytest.mark.parametrize(
    'request_for',
    [
        {},
        {'in_address': 'a'},
        # Assumed to be for every namespace if nobody says so.
        {'method': 'POST', 'actions': ('users:CreateUser',)},
    ],
)
async def test_our_own_services_have_to_name_one(
    principal, header, request_for, caplog
):
    """An API service with floware's own address calls floware as floware."""
    app = App()
    for mode in ('off', 'report'):
        enforcement.configure(mode)
        assert await app.call(principal, header, **request_for) is None
    assert not caplog.records

    enforcement.configure('enforce')
    refused = await app.call(principal, header, **request_for)
    assert refused.status == 400
    assert b'X-Flo-Namespace' in refused.body
    assert len(app.scopes) == 2


@pytest.mark.parametrize('principal', [USER, ADMIN, HMAC])
async def test_the_address_names_it_if_the_header_does_not(principal):
    app = App()
    for mode, unnamed in (('report', without_header), ('enforce', narrowed_to)):
        enforcement.configure(mode)
        await app.call(principal, in_address='a')
        await app.call(principal, 'b', in_address='a')
        await app.call(PASSTHROUGH, '*', in_address='a')
        assert app.scopes[-3:] == [unnamed('ns-a'), narrowed_to('ns-b'), EVERYTHING]

    assert (await app.call(USER, in_address='c')).status == 403


@pytest.mark.parametrize('principal', [USER, HMAC, CLIENT_ON_MESH])
@pytest.mark.parametrize('header', ['zebra', 'no-such-namespace', '*'])
async def test_a_namespace_they_may_not_use(principal, header, caplog):
    app = App()
    enforcement.configure('report')
    assert await app.call(principal, header) is None
    # Unchanged, so that nothing breaks and what follows is logged as usual.
    assert app.scopes == [request_scope(principal, id_of(header))]
    assert f'what=namespaces id={id_of(header)} ' in caplog.text

    enforcement.configure('enforce')
    refused = await app.call(principal, header)
    assert refused.status == 403
    # The same words for all, so it can't be used to find out what exists.
    every = 'every' if header == '*' else 'this'
    assert f'You cannot use {every} namespace'.encode() in refused.body
    assert header.encode() not in refused.body
    assert len(app.scopes) == 1


@pytest.mark.parametrize(
    'principal, named',
    [
        (ADMIN, {'header': 'no-such-namespace'}),
        (ADMIN, {'in_address': 'no-such-namespace'}),
        (PASSTHROUGH, {'header': 'no-such-namespace'}),
        (OWN_ON_MESH, {'header': 'no-such-namespace'}),
    ],
)
async def test_a_namespace_that_does_not_exist(principal, named, caplog):
    """Only for who may use any: see the test above."""
    app = App()
    enforcement.configure('report')
    assert await app.call(principal, **named) is None
    assert 'does not exist' in caplog.text

    enforcement.configure('enforce')
    refused = await app.call(principal, **named)
    assert refused.status == 404
    assert b'no-such-namespace' in refused.body
    assert len(app.scopes) == 1


@pytest.mark.parametrize('principal', [USER, HMAC, CLIENT_ON_MESH, ADMIN])
@pytest.mark.parametrize('header', [None, '*', 'c', 'default', 'no-such-namespace'])
async def test_off_asks_nothing_and_changes_nothing(principal, header, caplog):
    app = App()

    assert await app.call(principal, header, 'POST', ('users:CreateUser',)) is None

    assert app.scopes == [request_scope(principal, id_of(header))]
    assert app.authorizer.calls == []
    assert not caplog.records


async def test_the_provider_can_also_refuse_the_default():
    enforcement.configure('enforce')
    app = App(allowed=frozenset())

    assert (await app.call(USER)).status == 403

    assert app.scopes == []


async def test_the_provider_is_asked_with_the_id():
    enforcement.configure('enforce')
    app = App()

    await app.call(HMAC, 'a')
    await app.call(USER)

    assert app.authorizer.calls == [
        (HMAC, 'namespaces:UseNamespace', ResourceRef('namespace', 'ns-a')),
        (USER, 'namespaces:UseNamespace', ResourceRef('namespace', 'default')),
    ]


async def test_nobody_is_asked_about_our_own_services():
    enforcement.configure('enforce')
    app = App()

    await app.call(PASSTHROUGH, '*')
    await app.call(OWN_ON_MESH, 'a')

    assert app.authorizer.calls == []
    assert len(app.scopes) == 2


async def test_a_namespace_is_looked_up_once(monkeypatch):
    look_up, calls = namespace_names.find_existing_namespaces, []

    async def counted(session, names):
        calls.append(list(names))
        return await look_up(session, names)

    monkeypatch.setattr(namespace_names, 'find_existing_namespaces', counted)
    enforcement.configure('enforce')
    app = App()

    await app.call(USER, 'a')
    await app.call(USER, in_address='b')
    await app.call(USER)
    await app.call(ADMIN, '*')

    assert calls == [['a'], ['b']]


async def test_a_change_counts_from_the_next_request():
    enforcement.configure('enforce')
    app = App()
    assert await app.call(USER, 'a') is None

    app.allowed = frozenset({'ns-b'})

    assert (await app.call(USER, 'a')).status == 403


@pytest.mark.parametrize('mode', ['report', 'enforce'])
@pytest.mark.parametrize('principal', [USER, HMAC, CLIENT_ON_MESH])
async def test_a_provider_that_fails_opens_nothing(mode, principal):
    enforcement.configure(mode)
    app = App(allowed=ConnectionError('no flo-iam'))

    with pytest.raises(ConnectionError):
        await app.call(principal, 'a')

    assert app.scopes == []


# What is for every namespace


@pytest.mark.parametrize(
    'action, method, expected',
    [
        ('users:CreateUser', 'POST', True),
        ('users:ListUsers', 'GET', False),
        ('developer:CreateHmacSecret', 'POST', True),
        ('authenticators:DeleteAuthenticator', 'DELETE', True),
        ('namespaces:MoveResources', 'POST', True),
        ('namespaces:ListResources', 'GET', True),
        ('settings:UpdateAppConfig', 'POST', True),
        ('settings:GetAppConfig', 'GET', False),
        ('agents:ListNamespaces', 'GET', False),
        ('agents:CreateAgent', 'POST', False),
    ],
)
def test_which_routes_are_about_every_namespace(action, method, expected):
    assert needs_whole_deployment(action, method) is expected


MOVE = {'method': 'POST', 'actions': ('namespaces:MoveResources',)}


@pytest.mark.parametrize(
    'principal, header, status',
    [
        (ADMIN, None, None),
        (ADMIN, '*', None),
        (ADMIN, 'a', 403),
        (PASSTHROUGH, '*', None),
        (PASSTHROUGH, 'a', 403),
        # Counted as admins, which is why the route alone would let them.
        (HMAC, '*', 403),
        (HMAC, 'a', 403),
        (HMAC, None, 403),
        (CLIENT_ON_MESH, '*', 403),
        (USER, None, 403),
    ],
)
async def test_who_may_change_what_is_for_every_namespace(
    principal, header, status, caplog
):
    app = App()
    enforcement.configure('report')
    with caplog.at_level(logging.WARNING):
        assert await app.call(principal, header, **MOVE) is None
    assert ('would_refuse' in caplog.text) is bool(status)

    enforcement.configure('enforce')
    refused = await app.call(principal, header, **MOVE)
    assert (refused and refused.status) == status


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_a_public_route_is_never_checked(mode, caplog):
    enforcement.configure(mode)
    app = App()

    assert await app.call(ANONYMOUS, 'a', 'POST', ('users:ResetPassword',)) is None

    assert app.scopes == [None]
    assert not caplog.records


async def test_a_refusal_inside_the_app_is_left_to_the_app():
    """The app's own handlers answer those, and may have started to."""
    enforcement.configure('enforce')

    async def app(scope, receive, send):
        enforcement.check_usable('ns-b')

    with pytest.raises(AccessDenied):
        await NamespaceScopeMiddleware(app, platform_services=[OWN_SPIFFE_ID])(
            _asgi_scope(PASSTHROUGH, b'a'), None, None
        )


@pytest.mark.parametrize(
    'mode, mtls_namespaces, platform_services, warns',
    [
        ('report', ['wavefront'], [], True),
        ('enforce', ['wavefront'], [], True),
        ('enforce', ['wavefront'], [OWN_SPIFFE_ID], False),
        ('enforce', [], [], False),
        ('off', ['wavefront'], [], False),
    ],
)
def test_a_mesh_without_a_list_of_our_services_is_logged(
    mode, mtls_namespaces, platform_services, warns, caplog
):
    enforcement.configure(mode)

    warn_without_platform_services(mtls_namespaces, platform_services)

    assert ('NAMESPACE_PLATFORM_SERVICES' in caplog.text) is warns
