"""Which namespace the running code works for.

Namespaces are named by their id here. Only the header may also hold a name.

Every entry point (a request, a run, a job) sets a scope, and anything it calls
reads it with ``current_scope``. ``None`` means nobody set one. It never means
"everything": that has to be asked for with ``whole_deployment``.

Set a scope in a coroutine or a task, never in the body of a generator. A
generator shares its caller's context, so the scope leaks to whoever reads the
stream, and closing the stream from another task fails.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, ContextManager, Iterator

logger = logging.getLogger(__name__)

NAMESPACE_HEADER = 'X-Flo-Namespace'
# The header's value for the whole deployment.
ALL_NAMESPACES = '*'
# Same value as ``db_repo_module.ownership.DEFAULT_NAMESPACE``, which this
# package cannot import.
DEFAULT_NAMESPACE = 'default'


@dataclass(frozen=True)
class NamespaceScope:
    """The one namespace that may be used. ``None`` is the whole deployment.

    ``named`` is False for a request that named none, in `off` and `report`. It is
    answered as before there were namespaces, and only checked against this one. In
    `enforce` it is the same as naming it.
    """

    namespace: str | None
    named: bool = True

    @property
    def active(self) -> str | None:
        """The namespace we work in: what an id means first, and where new things
        go. ``None`` if none was named."""
        return self.namespace if self.named else None


def whole_deployment() -> NamespaceScope:
    return NamespaceScope(None)


def narrowed_to(namespace: str) -> NamespaceScope:
    return NamespaceScope(namespace)


def without_header(namespace: str = DEFAULT_NAMESPACE) -> NamespaceScope:
    """For a request without the header, in `off` and `report`."""
    return NamespaceScope(namespace, named=False)


_current_scope: ContextVar[NamespaceScope | None] = ContextVar(
    'namespace_current_scope', default=None
)
_seen_from: ContextVar[str | None] = ContextVar('namespace_seen_from', default=None)


def current_scope() -> NamespaceScope | None:
    return _current_scope.get()


@contextmanager
def use_scope(scope: NamespaceScope | None) -> Iterator[None]:
    token, seen_from_token = _current_scope.set(scope), _seen_from.set(None)
    try:
        yield
    finally:
        _seen_from.reset(seen_from_token)
        _current_scope.reset(token)


@contextmanager
def seen_from(namespace: str | None) -> Iterator[None]:
    """Follow links from something in ``namespace``.

    An id then means the one in there first, whoever is asking. What may be used
    stays the same.
    """
    token = _seen_from.set(namespace)
    try:
        yield
    finally:
        _seen_from.reset(token)


@contextmanager
def system_scope(reason: str) -> Iterator[None]:
    """The whole deployment, for system work that no caller asked for.

    An id still means the same one as outside.
    """
    logger.debug('Whole-deployment scope: %s', reason)
    working = working_namespace()
    with use_scope(whole_deployment()), seen_from(working):
        yield


def working_namespace() -> str | None:
    """Where an id is looked up first: from ``seen_from``, or else the header's or
    the run's namespace."""
    scope = current_scope()
    return _seen_from.get() or (scope.active if scope else None)


def run_scope(namespace: str) -> ContextManager[None]:
    """The scope of a run, given where its agent or workflow is. The caller must be
    able to use that."""
    # Imported here because enforcement imports this module.
    from authz_module.enforcement import check_usable

    check_usable(namespace, 'namespace', namespace)
    return use_scope(narrowed_to(namespace))


def scope_headers() -> dict[str, str]:
    """The header that passes the current scope on to floware.

    Empty when none was named: floware then does the same as for the request we got.
    No scope at all is a bug of ours. floware would quietly take `default`, so
    `enforce` refuses it here.
    """
    scope = current_scope()
    if scope is None:
        # It imports this module.
        from authz_module.enforcement import not_named, refuse

        refuse(not_named(), 'a call to floware')
        return {}
    if scope.namespace is None:
        return {NAMESPACE_HEADER: ALL_NAMESPACES}
    return {NAMESPACE_HEADER: scope.active} if scope.active else {}


def without_namespace_header(settings: Any) -> Any:
    """``settings`` without that header, however deep and in any letter case.

    For settings an author writes that can end up as headers of a call floware
    makes. If the call reaches floware, it arrives as floware itself. Headers can
    be written as a dict or as a list of ``[name, value]``.
    """
    if isinstance(settings, dict):
        return {
            key: without_namespace_header(value)
            for key, value in settings.items()
            if not _is_namespace_header(key)
        }
    if isinstance(settings, list):
        return [
            without_namespace_header(item)
            for item in settings
            if not (isinstance(item, list) and item and _is_namespace_header(item[0]))
        ]
    return settings


def _is_namespace_header(name: Any) -> bool:
    return isinstance(name, str) and name.lower() == NAMESPACE_HEADER.lower()
