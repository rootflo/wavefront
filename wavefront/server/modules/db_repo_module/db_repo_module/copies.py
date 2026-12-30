"""Which one an id means, when several namespaces have it.

The first one made is the original, the others are copies of it. This is the only
place that chooses. In this order:

1. the one in the namespace we work in;
2. the original, if it may be seen.

Changing and deleting is stricter: when a namespace is named, only its own.
Otherwise deleting a copy twice would delete the original.

First choose, and only then look whether it is marked as deleted. A deleted copy
does not lead to the original.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession


# The namespace we work in, and the only one that may be seen: None for all of them.
View = tuple[Optional[str], Optional[str]]


# Execution option for a query that reads every copy to choose one: a function that
# picks from its rows what is used. `report` compares only that, because `enforce`
# may hide the other copies without changing anything for the caller.
USED = 'namespace_used'


def _from_nowhere() -> View:
    return None, None


_view: Callable[[], View] = _from_nowhere


def look_from(view: Callable[[], View]) -> None:
    """Set where ids are looked up from.

    ``namespaces_module.enforcement.start_enforcement`` does, with
    ``authz_module.enforcement.looked_up_from``. Without it, an id means the
    original.
    """
    global _view
    _view = view


def choose(copies: Iterable[Any], changing: bool = False) -> Any:
    """The one that is meant, or None. ``copies`` have the same id, or for a lookup
    by name the same name."""
    working, only = _view()
    seen = [copy for copy in copies if only in (None, copy.namespace_id)]
    for copy in seen:
        if copy.namespace_id == working:
            return copy
    if changing and working:
        return None
    originals = [copy for copy in seen if copy.is_original]
    if len(originals) > 1:
        return min(originals, key=lambda copy: copy.created_at)
    return originals[0] if originals else None


def to_choose_from(changing: bool = False) -> dict[str, Callable]:
    """Execution options for a query whose rows all go to ``choose``."""
    return {USED: lambda rows: [choose(rows, changing)]}


async def find_namespace_of(
    session: AsyncSession, model: Any, id: Any, changing: bool = False
) -> Optional[str]:
    """Whose copy ``id`` means, for a query that is written by hand.

    The query then has to compare the namespace and the id.
    """
    rows = await session.execute(
        select(model.namespace_id, model.is_original).where(model.id == id),
        execution_options=to_choose_from(changing),
    )
    meant = choose(rows.all(), changing)
    return meant.namespace_id if meant else None


def leads_to(namespace: Any, row: Any) -> ColumnElement[bool]:
    """Condition for the links that mean ``row``, next to comparing the id.

    ``namespace`` is the column with the namespace of what the link is in. A link
    means the one in its own namespace, or else the original. Not for an UPDATE or
    a DELETE, which the database guard can't check with this in it.
    """
    own = namespace == row.namespace_id
    if not row.is_original:
        return own
    model = type(row)
    return or_(own, namespace.not_in(select(model.namespace_id).filter_by(id=row.id)))


def leads_to_target(namespace: Any, target: Any) -> ColumnElement[bool]:
    """The same for a join, where ``target`` is the model that is joined."""
    other = target.__table__.alias()
    has_its_own = (
        select(other.c.id)
        .where(other.c.id == target.id, other.c.namespace == namespace)
        .exists()
    )
    return or_(namespace == target.namespace_id, and_(target.is_original, ~has_its_own))


def to_cache(copies: Iterable[Any], as_dict: Callable[[Any], dict]) -> str:
    """One cache entry for an id, with every copy of it.

    So clearing it by id clears them all. Clear it too when a copy is made.
    """
    return json.dumps(
        [
            {
                'namespace_id': copy.namespace_id,
                'is_original': copy.is_original,
                'is_deleted': getattr(copy, 'is_deleted', False),
                'item': as_dict(copy),
            }
            for copy in copies
        ]
    )


@dataclass(frozen=True)
class _Cached:
    namespace_id: str
    is_original: bool
    is_deleted: bool
    item: dict


def from_cache(entry: str) -> Optional[dict]:
    """The one that is meant, or None if there is none or it was deleted."""
    meant = choose([_Cached(**copy) for copy in json.loads(entry)])
    return meant.item if meant and not meant.is_deleted else None


def file_path(row: Any, path: str) -> str:
    """Where a file of ``row`` is, given where the original's is.

    ``path`` holds an id, so a copy needs a folder of its own. The original's never
    changes.
    """
    return path if row.is_original else f'namespaces/{row.namespace_id}/{path}'
