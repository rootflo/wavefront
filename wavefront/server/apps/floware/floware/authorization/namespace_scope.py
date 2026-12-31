"""Sets the namespace scope of each request."""

from __future__ import annotations

from collections.abc import Collection

from authz_module import ANONYMOUS, Principal
from authz_module.enforcement import (
    NamespaceDenied,
    check_whole_deployment,
    checking,
    enforcing,
    is_platform_service,
    not_named,
    refuse,
    serving_route,
)
from authz_module.scope import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    NAMESPACE_HEADER,
    NamespaceScope,
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)
from common_module.log.logger import logger
from db_repo_module.namespace_names import find_namespace
from namespaces_module.access import may_use, may_use_all, never_ask
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from floware.authorization.middleware import render_error

# Users, keys and sign-in are for every namespace, so changing them from inside
# one would be a way out of it: make yourself an admin, for example.
WRITES_FOR_EVERYONE = frozenset({'users', 'developer', 'authenticators'})

# Holds only what the caller may use. So it needs no namespace, or whoever may not
# use `default` could not find out which one to name.
LIST_TO_CHOOSE_FROM = 'agents:ListNamespaces'


def request_scope(
    principal: Principal, header: str | None, in_address: str | None = None
) -> NamespaceScope | None:
    """``header`` and ``in_address``, the namespace in the address of the route, are
    ids by now. A request that has neither is for ``default``."""
    if principal.is_anonymous:
        return None
    if header == ALL_NAMESPACES:
        return whole_deployment()
    if header:
        return narrowed_to(header)
    assumed = in_address or DEFAULT_NAMESPACE
    return narrowed_to(assumed) if enforcing() else without_header(assumed)


def needs_whole_deployment(action: str, method: str) -> bool:
    """Whether a route that declares ``action`` is about every namespace."""
    area = action.partition(':')[0]
    if area == 'namespaces' or action == 'settings:UpdateAppConfig':
        # Reading too: what is in one is not for the others to see. The list
        # everyone chooses from has another action.
        return True
    return area in WRITES_FOR_EVERYONE and method not in ('GET', 'HEAD')


def _for_whole_deployment(conn: HTTPConnection) -> list[str]:
    return [
        action
        for action in getattr(conn.state, 'authz_actions', ())
        if needs_whole_deployment(action, conn.scope['method'])
    ]


async def find_scope(
    conn: HTTPConnection, principal: Principal
) -> NamespaceScope | None:
    """The scope a request asks for. Kept: the permission check needs it first."""
    if hasattr(conn.state, 'namespace_scope'):
        return conn.state.namespace_scope
    header, in_address = conn.headers.get(NAMESPACE_HEADER), None
    # There is always a `default`.
    conn.state.namespace_exists = True
    if principal.is_anonymous:
        pass
    elif header:
        if header != ALL_NAMESPACES:
            header, conn.state.namespace_exists = await find_namespace(header)
    elif checking():
        if _for_whole_deployment(conn):
            header = ALL_NAMESPACES
        elif in_address := conn.path_params.get('namespace'):
            in_address, conn.state.namespace_exists = await find_namespace(in_address)
    conn.state.namespace_scope = request_scope(principal, header, in_address)
    return conn.state.namespace_scope


def warn_without_platform_services(
    mtls_allowed_namespaces: Collection[str], platform_services: Collection[str]
) -> None:
    if checking() and mtls_allowed_namespaces and not platform_services:
        logger.error(
            'NAMESPACE_ENFORCEMENT is on and NAMESPACE_PLATFORM_SERVICES is empty: '
            'on a service mesh the console and our own services cannot work in every '
            'namespace. List their SPIFFE ids.'
        )


class NamespaceScopeMiddleware:
    """Runs directly inside ``RequireAuthMiddleware``, which sets the principal.

    Plain ASGI, so the scope also covers the body of a streamed response. What is
    refused here is answered here: the app's exception handlers are further in.
    Anything else that goes wrong fails the request. It never opens everything.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        platform_services: Collection[str] = (),
    ) -> None:
        self.app = app
        self.platform_services = frozenset(platform_services)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        principal = getattr(conn.state, 'principal', ANONYMOUS)
        with serving_route(f'{scope["method"]} {scope["path"]}'):
            try:
                requested = await find_scope(conn, principal)
                if requested and checking():
                    await self._check(conn, principal, requested)
            except NamespaceDenied as exc:
                response = render_error(exc.decision.status_code, str(exc))
                await response(scope, receive, send)
                return
            with use_scope(requested):
                await self.app(scope, receive, send)

    async def _check(
        self, conn: HTTPConnection, principal: Principal, requested: NamespaceScope
    ) -> None:
        """Asked for every request, so that a change counts from the next one."""
        with use_scope(requested):
            if is_platform_service(principal, self.platform_services):
                # An API service or a voice tool with floware's address also gets
                # here as one of us, but can't send the header. Nothing in `report`:
                # there our own calls leave it out if nobody named a namespace.
                if enforcing() and not conn.headers.get(NAMESPACE_HEADER):
                    refuse(not_named(), 'namespaces')
                never_ask(conn)
            elif requested.namespace is None:
                if not await may_use_all(conn, principal):
                    refuse(
                        NamespaceDenied('You cannot use every namespace', 403),
                        'namespaces',
                        ALL_NAMESPACES,
                    )
            elif not self._asks_what_to_choose(conn) and not await may_use(
                conn, principal, requested.namespace
            ):
                refuse(
                    NamespaceDenied('You cannot use this namespace', 403),
                    'namespaces',
                    requested.namespace,
                )
            # After the question, or the answer says which ones exist.
            if not conn.state.namespace_exists:
                refuse(
                    NamespaceDenied(
                        f"Namespace '{requested.namespace}' does not exist.", 404
                    ),
                    'namespaces',
                    requested.namespace,
                )
            for action in _for_whole_deployment(conn):
                check_whole_deployment(action)

    @staticmethod
    def _asks_what_to_choose(conn: HTTPConnection) -> bool:
        actions = getattr(conn.state, 'authz_actions', ())
        return LIST_TO_CHOOSE_FROM in actions and not conn.headers.get(NAMESPACE_HEADER)
