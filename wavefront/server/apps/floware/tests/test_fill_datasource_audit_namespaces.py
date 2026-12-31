"""Filling in the namespace of old datasource changes, against a real database."""

from types import SimpleNamespace

import pytest
from db_repo_module.models.datasource_audit_log import DatasourceAuditLog
from floware.app_migrations.registry import load_migrations
from flo_testing.db import insert_minimal_row
from sqlalchemy import select

TABLE = DatasourceAuditLog.__table__


@pytest.fixture
def migration(monkeypatch):
    (script,) = [s for s in load_migrations() if s.revision == 'a3c9e5d7f214']
    monkeypatch.setattr(script.module, 'BATCH_SIZE', 2)
    return script.module


@pytest.fixture
def context(db_client):
    return lambda dry_run=False: SimpleNamespace(db_client=db_client, dry_run=dry_run)


@pytest.fixture
async def changes(test_session):
    """Five to fill in, over several batches, and one to leave alone."""
    async with test_session() as session:
        for namespace in [None] * 5 + ['ns-a']:
            await insert_minimal_row(session, TABLE, namespace=namespace)
        await session.commit()


async def stored(test_session):
    async with test_session() as session:
        rows = await session.scalars(select(TABLE.c.namespace))
        return sorted(rows.all(), key=str)


async def test_it_fills_in_default_and_changes_nothing_the_second_time(
    migration, context, changes, test_session
):
    assert await migration.upgrade(context()) == {'filled': 5}
    assert await stored(test_session) == ['default'] * 5 + ['ns-a']
    assert await migration.verify(context()) == []

    assert await migration.upgrade(context()) == {'filled': 0}


async def test_a_dry_run_only_counts(migration, context, changes, test_session):
    result = await migration.upgrade(context(dry_run=True))

    assert result == {'filled': 0, 'missing': 5}
    assert (await stored(test_session)).count(None) == 5
    assert await migration.verify(context()) != []


async def test_an_empty_table(migration, context):
    assert await migration.upgrade(context()) == {'filled': 0}
