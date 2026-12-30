"""Which one to offer, when several namespaces have a tool's resource."""

from typing import Any, Iterable

from db_repo_module.copies import choose


def one_of_each(rows: Iterable[Any], by: str) -> list[Any]:
    """One of those with the same ``by``: the one meant in the namespace that is
    seen from."""
    same: dict[Any, list[Any]] = {}
    for row in rows:
        same.setdefault(getattr(row, by), []).append(row)

    return [row for copies in same.values() if (row := choose(copies))]
