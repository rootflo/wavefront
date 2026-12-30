"""Whether namespaces are checked, and the checks themselves.

``NAMESPACE_ENFORCEMENT`` is ``off``, ``report`` or ``enforce``. Every check goes
through here, so each one does nothing in ``off``, only logs in ``report``, and
refuses in ``enforce``. No database code: the database guard is
``namespaces_module.enforcement``.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Awaitable, Callable, Collection, Iterable, Iterator, Mapping

from authz_module.context import current_principal
from authz_module.principal import Principal
from authz_module.protocols import AccessDenied, Decision
from authz_module.scope import (
    DEFAULT_NAMESPACE,
    NAMESPACE_HEADER,
    NamespaceScope,
    current_scope,
    system_scope,
    working_namespace,
)

logger = logging.getLogger(__name__)

OFF = 'off'
REPORT = 'report'
ENFORCE = 'enforce'

# The id of the principal that the internal secret signs in as.
PASSTHROUGH = 'passthrough'

_mode = OFF
_current_route: ContextVar[str | None] = ContextVar(
    'namespace_current_route', default=None
)


class NamespaceDenied(AccessDenied):
    """Refused because of the namespace something belongs to."""

    def __init__(self, reason: str, status_code: int):
        super().__init__(Decision.deny(reason, status_code), action='namespace')


def not_visible() -> NamespaceDenied:
    """Says no more than for something that does not exist."""
    return NamespaceDenied('Not found', 404)


def not_named() -> NamespaceDenied:
    """Nobody set a scope, or something new was made for the whole deployment."""
    return NamespaceDenied(
        f'No namespace was named. Send one in the {NAMESPACE_HEADER} header.', 400
    )


def configure(value: str | None) -> str:
    """Set the mode, once at start-up. Empty means ``off``.

    A typo raises, because quietly meaning ``off`` would leave everything open.
    """
    global _mode
    mode = (value or OFF).strip().lower() or OFF
    if mode not in (OFF, REPORT, ENFORCE):
        raise ValueError(
            f'NAMESPACE_ENFORCEMENT must be {OFF}, {REPORT} or {ENFORCE}, not {value!r}'
        )
    _mode = mode
    return mode


def mode() -> str:
    return _mode


def checking() -> bool:
    """True unless ``off``. Put lookups that only serve a check behind this."""
    return _mode != OFF


def enforcing() -> bool:
    return _mode == ENFORCE


def is_platform_service(
    principal: Principal, platform_services: Collection[str]
) -> bool:
    """Whether this is one of our own services, which may use every namespace.

    The internal secret carries no identity, so whoever has it is one. On the mesh
    a service has to be listed in ``NAMESPACE_PLATFORM_SERVICES`` by its SPIFFE id:
    other workloads may call us there too. An HMAC client never is.
    """
    if not principal.is_service:
        return False
    return (
        principal.id == PASSTHROUGH
        or principal.attributes.get('spiffe_id') in platform_services
    )


@contextmanager
def serving_route(route: str) -> Iterator[None]:
    """Name the route in the log line of anything refused while serving it."""
    token = _current_route.set(route)
    try:
        yield
    finally:
        _current_route.reset(token)


def refuse(error: Exception, what: str, id: object = None) -> None:
    """Raise ``error`` in ``enforce``. Log it in both modes.

    ``what`` is a table or a kind of resource. Never pass anything read from a
    row other than its id: this goes to the log.
    """
    if not checking():
        return
    scope = current_scope()
    logger.warning(
        'namespace_would_refuse mode=%s what=%s id=%s scope=%s caller=%s route=%s: %s',
        _mode,
        what,
        id,
        _describe(scope),
        _caller(),
        _current_route.get(),
        error,
    )
    if enforcing():
        raise error


def is_usable(namespace: str | None, what: str = 'resource', id: object = None) -> bool:
    """For routes that already answer for a missing thing: treat one the caller may
    not use as missing, so both get the same answer.

    With no scope set this raises in ``enforce``. Answering False would make a
    forgotten scope look like "not found".
    """
    if not checking():
        return True
    scope = current_scope()
    if scope is None:
        refuse(not_named(), what, id)
        return True
    if scope.namespace in (None, namespace):
        return True
    if enforcing():
        return False
    refuse(not_visible(), what, id)
    return True


def check_usable(
    namespace: str | None, what: str = 'resource', id: object = None
) -> None:
    """For routes with no answer of their own for a missing thing, and before
    changing something that no database check sees."""
    if not is_usable(namespace, what, id):
        refuse(not_visible(), what, id)


def looked_up_from() -> tuple[str | None, str | None]:
    """For ``db_repo_module.copies``: the namespace we work in, and the only one that
    can be seen, or None for all of them. Only ``enforce`` hides any."""
    scope = current_scope()
    return working_namespace(), scope.namespace if enforcing() and scope else None


def check_whole_deployment(what: str) -> None:
    """For settings there is only one of, such as the primary mailbox."""
    if not checking():
        return
    scope = current_scope()
    if scope is None:
        refuse(not_named(), what)
    elif scope.namespace is not None:
        refuse(
            NamespaceDenied(
                'This applies to every namespace and cannot be changed from one', 403
            ),
            what,
        )


def sees_everything() -> bool:
    """True when nothing is held back: ``off``, or the whole deployment.

    Only then may a cached list be used, since it holds every namespace's. A
    narrowed scope asks the database for its own. So does a missing scope, which
    the database guard then refuses.
    """
    if not checking():
        return True
    scope = current_scope()
    return scope is not None and scope.namespace is None


def can_be_checked(copy: dict) -> bool:
    """False for a cached copy from before copies said whose they are. Treat it
    as a miss."""
    return 'namespace_id' in copy


async def check_references(
    owner: str,
    what: str,
    references: Iterable[tuple[str, str, str]],
    find_owners: Callable[[Iterable[tuple[str, str]]], Awaitable[Mapping]],
) -> None:
    """What something points at must be in its own namespace.

    Compared with ``owner``, never with the caller's scope: the console sees
    everything, so that would allow everything. ``references`` are places with
    the kind and key each names; two may share a place. ``find_owners`` is
    ``db_repo_module.namespace_owners.find_owners`` with its session bound.
    """
    if not checking():
        return
    # First, or the answer says which namespace the things named here are in.
    check_usable(owner, what)
    if not references:
        return
    with system_scope('look up who owns what this names'):
        owners = await find_owners({(kind, key) for _, kind, key in references})
    bad = [
        f'{place} ({key})'
        for place, kind, key in references
        if owner not in owners.get((kind, key), ())
    ]
    if bad:
        # The same words for what does not exist, so this can't be used to find out.
        refuse(
            NamespaceDenied(f'Not found in its own namespace: {", ".join(bad)}', 400),
            what,
        )


async def check_file(
    bucket: str,
    path: str,
    own_bucket: str,
    find_owner: Callable[[str], Awaitable[str | None]],
) -> None:
    """A storage link may only lead to a file of something the caller can use.

    ``find_owner`` is ``db_repo_module.namespace_owners.find_file_owner`` with its
    session bound. Other buckets are refused too: we can't tell whose they are.
    """
    if sees_everything():
        return
    scope = current_scope()
    if scope is None:
        refuse(not_named(), 'storage')
        return
    namespace = None
    if bucket == own_bucket:
        with system_scope('look up who owns a file'):
            namespace = await find_owner(path)
    if namespace != scope.namespace:
        # Only the first folder: the rest of a path can hold a customer's file name.
        refuse(not_visible(), 'storage', path.partition('/')[0])


def namespace_of_new_row() -> str:
    """Where a new row goes that names no namespace. In every mode the one worked
    in, or its maker could not change it there afterwards. Every save fills in the
    same one. With none the database guard refuses, so say so before anything else
    is checked: what the row names would be looked for in `default`, and not found.
    """
    scope = current_scope()
    if scope and scope.active:
        return scope.active
    if enforcing():
        refuse(not_named(), 'new row')
    return DEFAULT_NAMESPACE


def _describe(scope: NamespaceScope | None) -> str:
    if scope is None:
        return 'none'
    if scope.namespace is None:
        return 'all'
    return scope.namespace if scope.named else f'{scope.namespace},no-header'


def _caller() -> str | None:
    principal = current_principal()
    return principal.caller if principal else None
