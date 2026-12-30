"""A namespace is deleted only when nothing is left in it."""

import asyncio

import pytest
from db_repo_module.models.agent import Agent
from db_repo_module.ownership import OWNED
from flo_testing.db import insert_minimal_row
from namespaces_module.errors import (
    NamespaceNotEmptyError,
    NamespaceNotFoundError,
    NamespaceProtectedError,
)
from namespaces_module.services.namespace_service import KINDS, NAMESPACE_CONTENTS

NAME = 'support'
# Have no `is_deleted`.
DELETED_BY_STATUS = {'triggers', 'email_connections'}
# Must satisfy a check constraint.
CHECKED_VALUES = {'knowledge_bases': {'type': 'text'}}


@pytest.fixture
async def namespace_id(namespace_service):
    return (await namespace_service.create_namespace(NAME))['id']


async def insert(session_factory, kind, namespace_id):
    """One row of a kind, with nothing it refers to."""
    live_kind = kind.removeprefix('deleted_')
    table = KINDS[live_kind].__table__
    values = {'namespace': namespace_id, **CHECKED_VALUES.get(live_kind, {})}
    if kind != live_kind:
        by_status = live_kind in DELETED_BY_STATUS
        values |= {'status': 'deleted'} if by_status else {'is_deleted': True}
    async with session_factory() as session:
        await insert_minimal_row(session, table, **values)
        await session.commit()


async def names(service):
    """Of all but `default`, which there always is."""
    found = [namespace['name'] for namespace in await service.list_namespaces()]
    return [name for name in found if name != 'default']


async def test_an_empty_namespace_is_deleted(namespace_service, namespace_id):
    await namespace_service.create_namespace('other')

    await namespace_service.delete_namespace(NAME)

    assert await names(namespace_service) == ['other']


@pytest.mark.parametrize('kind', NAMESPACE_CONTENTS)
async def test_a_namespace_holding_anything_is_kept(
    namespace_service, namespace_id, test_session, kind
):
    await insert(test_session, kind, namespace_id)

    with pytest.raises(NamespaceNotEmptyError) as error:
        await namespace_service.delete_namespace(NAME)

    assert error.value.contents == {kind: 1}
    assert f'{kind.replace("_", " ")}: 1' in str(error.value)
    assert await names(namespace_service) == [NAME]


async def test_what_other_namespaces_hold_does_not_count(
    namespace_service, namespace_id, test_session
):
    other = await namespace_service.create_namespace('other')
    await insert(test_session, 'agents', other['id'])

    await namespace_service.delete_namespace(NAME)

    assert await names(namespace_service) == ['other']


async def test_default_is_never_deleted(namespace_service):
    with pytest.raises(NamespaceProtectedError):
        await namespace_service.delete_namespace('default')

    await namespace_service.require_namespace('default')


async def test_deleting_a_missing_namespace(namespace_service):
    with pytest.raises(NamespaceNotFoundError):
        await namespace_service.delete_namespace('missing')


async def test_a_delete_waits_for_a_create_in_progress_and_then_sees_it(
    namespace_service, namespace_id, test_session
):
    async with asyncio.timeout(30):
        async with test_session() as session:
            session.add(Agent(name='a', namespace_id=namespace_id))
            await session.flush()

            deletion = asyncio.create_task(namespace_service.delete_namespace(NAME))
            done, _ = await asyncio.wait({deletion}, timeout=0.5)
            assert not done, 'the delete did not wait for the uncommitted agent'

            await session.commit()

        with pytest.raises(NamespaceNotEmptyError):
            await deletion

    assert await names(namespace_service) == [NAME]


def test_every_owned_table_is_counted():
    counted = {model.__tablename__ for model, _ in NAMESPACE_CONTENTS.values()}

    assert counted == OWNED, 'KINDS in namespace_service.py must match ownership.py'


def test_every_soft_deleted_kind_is_counted_separately():
    soft_deleted = {
        kind
        for kind, model in KINDS.items()
        if 'is_deleted' in model.__table__.c or kind in DELETED_BY_STATUS
    }
    counted = {kind for kind in NAMESPACE_CONTENTS if kind.startswith('deleted_')}

    assert counted == {f'deleted_{kind}' for kind in soft_deleted}
