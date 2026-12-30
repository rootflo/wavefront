"""Which namespaces a caller may use. The authz provider decides."""

from __future__ import annotations

from typing import Any

from authz_module import (
    Legacy,
    Principal,
    ResourceRef,
    decide,
    define_action,
    principal_of,
)
from authz_module.enforcement import enforcing
from authz_module.scope import current_scope
from starlette.requests import HTTPConnection

USE_NAMESPACE = define_action(
    'namespaces:UseNamespace',
    legacy=Legacy.AUTHENTICATED,
    resource_type='namespace',
    description='Work in one namespace, `default` if a request names none',
).name

USE_ALL_NAMESPACES = define_action(
    'namespaces:UseAllNamespaces',
    legacy=Legacy.ADMIN,
    description='Work in every namespace at once',
).name


async def may_use(conn: HTTPConnection, principal: Principal, id: str) -> bool:
    resource = ResourceRef('namespace', id)
    return (await decide(principal, USE_NAMESPACE, resource, conn=conn)).allowed


async def may_use_all(conn: HTTPConnection, principal: Principal) -> bool:
    # Every service counts as an admin, so don't ask. Only our own may.
    if principal.is_service:
        return False
    return (await decide(principal, USE_ALL_NAMESPACES, conn=conn)).allowed


def never_ask(conn: HTTPConnection) -> None:
    """The caller is one of our own services, which may use every namespace."""
    conn.state.namespaces_never_asked = True


def _is_ours(conn: HTTPConnection) -> bool:
    return getattr(conn.state, 'namespaces_never_asked', False)


async def only_usable(
    conn: HTTPConnection, namespaces: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Those of ``namespaces`` that the caller may know of."""
    scope = current_scope()
    if not enforcing() or (scope and scope.namespace is None) or _is_ours(conn):
        return namespaces
    principal = principal_of(conn)
    return [each for each in namespaces if await may_use(conn, principal, each['id'])]
