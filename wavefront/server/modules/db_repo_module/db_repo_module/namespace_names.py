"""From what a namespace is called to its id, and back.

Everything that belongs to a namespace holds its id, which never changes. People
write names: in headers, addresses, requests and YAML. So a name becomes an id
where it comes in, and an id becomes a name where an answer goes out. In between,
and in every cache, there are only ids.
"""

from typing import Any, Iterable, Mapping, Optional

from dependency_injector.wiring import Provide, inject
from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from .database.connection import DatabaseClient
from .db_repo_container import DatabaseModuleContainer
from .models.namespace import Namespace, NamespaceOldName


async def find_existing_namespaces(
    session: AsyncSession, names: Iterable[str]
) -> dict[str, str]:
    """The id for each name, also for one from before a rename, or for an id.
    Leaves out what does not exist."""
    names = set(names)
    if not names:
        return {}
    found = await session.execute(
        union_all(
            select(Namespace.name, Namespace.id, literal(True)).where(
                Namespace.name.in_(names)
            ),
            # Never the current name of another: a rename and a create both refuse.
            select(
                NamespaceOldName.name, NamespaceOldName.namespace_id, literal(True)
            ).where(NamespaceOldName.name.in_(names)),
            select(Namespace.id, Namespace.id, literal(False)).where(
                Namespace.id.in_(names)
            ),
        )
    )
    # Names last: one that is also the id of another namespace is meant as a name.
    return {name: id for name, id, _ in sorted(found, key=lambda row: row[2])}


async def find_namespace_ids(
    session: AsyncSession, names: Iterable[str]
) -> dict[str, str]:
    """Like ``find_existing_namespaces``, but what does not exist stands for itself.
    Looking for it then finds nothing, where None would be taken for "no namespace
    was named"."""
    names = set(names)
    return {
        **{name: name for name in names},
        **await find_existing_namespaces(session, names),
    }


async def find_namespace_id(session: AsyncSession, name: str) -> str:
    return (await find_namespace_ids(session, [name]))[name]


@inject
async def namespace_id_of(
    name: str,
    db_client: DatabaseClient = Provide[DatabaseModuleContainer.db_client],
) -> str:
    """The id of the namespace that a caller names. See ``find_namespace_ids``."""
    async with db_client.session() as session:
        return await find_namespace_id(session, name)


@inject
async def find_namespace(
    name: str,
    db_client: DatabaseClient = Provide[DatabaseModuleContainer.db_client],
) -> tuple[str, bool]:
    """Like ``namespace_id_of``, and whether there is one."""
    async with db_client.session() as session:
        found = await find_existing_namespaces(session, [name])
    return found.get(name, name), name in found


async def find_namespace_names(
    session: AsyncSession, ids: Iterable[Optional[str]]
) -> dict[str, str]:
    """The current name for each id. Leaves out what does not exist."""
    ids = {id for id in ids if id is not None}
    if not ids:
        return {}
    found = await session.execute(
        select(Namespace.id, Namespace.name).where(Namespace.id.in_(ids))
    )
    return {id: name for id, name in found}


@inject
async def with_namespace_names(
    items: Iterable[Mapping[str, Any]],
    db_client: DatabaseClient = Provide[DatabaseModuleContainer.db_client],
) -> list[dict[str, Any]]:
    """Copies for an answer: with ``namespace``, the name, next to each
    ``namespace_id``. A namespace that is gone is called by its id."""
    items = [dict(item) for item in items]
    ids = {item.get('namespace_id') for item in items} - {None}
    if ids:
        async with db_client.session() as session:
            names = await find_namespace_names(session, ids)
        for item in items:
            if 'namespace_id' in item:
                id = item['namespace_id']
                item['namespace'] = names.get(id, id)
    return items


async def with_namespace_name(item: Mapping[str, Any]) -> dict[str, Any]:
    return (await with_namespace_names([item]))[0]


async def namespace_name_of(namespace_id: str) -> str:
    return (await with_namespace_name({'namespace_id': namespace_id}))['namespace']
