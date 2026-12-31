"""Filling in the namespace of old executions, against a real database."""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from db_repo_module.models.agent import Agent
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.workflow import Workflow
from floware.app_migrations.registry import load_migrations
from flo_testing.db import insert_minimal_row
from sqlalchemy import select

LONG_AGO = datetime(2020, 1, 1)
AGENT, WORKFLOW, GONE = uuid4(), uuid4(), uuid4()


@pytest.fixture
def migration(monkeypatch):
    (script,) = [s for s in load_migrations() if s.revision == 'f1d8b36a7c05']
    monkeypatch.setattr(script.module, 'BATCH_SIZE', 2)
    return script


@pytest.fixture
def context(db_client):
    return lambda dry_run=False: SimpleNamespace(db_client=db_client, dry_run=dry_run)


@pytest.fixture
async def executions(test_session):
    """Five to fill in, over several batches, and two to leave alone."""
    async with test_session() as session:
        for name in 'ab':
            session.add(Namespace(id=f'ns-{name}', name=name))
        await session.flush()
        session.add(Agent(id=AGENT, name='x', namespace_id='ns-a'))
        session.add(Workflow(id=WORKFLOW, name='x', namespace_id='ns-b'))
        await session.flush()
        for entity_type, entity_id, namespace in [
            *[('agent', AGENT, None)] * 3,
            *[('workflow', WORKFLOW, None)] * 2,
            ('agent', GONE, None),
            # Recorded when it ran; the agent has moved since.
            ('agent', AGENT, 'before'),
        ]:
            await insert_minimal_row(
                session,
                AsyncAgenticExecution.__table__,
                entity_type=entity_type,
                entity_id=entity_id,
                namespace=namespace,
                updated_at=LONG_AGO,
            )
        await session.commit()


async def stored(test_session):
    table = AsyncAgenticExecution.__table__
    async with test_session() as session:
        rows = await session.execute(
            select(table.c.entity_type, table.c.namespace, table.c.updated_at)
        )
        return sorted(rows.all(), key=str)


async def test_it_fills_in_what_it_can_and_changes_nothing_the_second_time(
    migration, context, executions, test_session
):
    assert await migration.module.upgrade(context()) == {'filled': 5}

    after = await stored(test_session)
    assert sorted((kind, namespace or '') for kind, namespace, _ in after) == [
        ('agent', ''),
        ('agent', 'before'),
        ('agent', 'ns-a'),
        ('agent', 'ns-a'),
        ('agent', 'ns-a'),
        ('workflow', 'ns-b'),
        ('workflow', 'ns-b'),
    ]
    assert {updated_at for *_, updated_at in after} == {LONG_AGO}
    assert await migration.module.verify(context()) == []

    assert await migration.module.upgrade(context()) == {'filled': 0}
    assert await stored(test_session) == after


async def test_a_dry_run_only_counts(migration, context, executions, test_session):
    before = await stored(test_session)

    result = await migration.module.upgrade(context(dry_run=True))

    assert result == {'filled': 0, 'missing': 5}
    assert await stored(test_session) == before
    assert await migration.module.verify(context()) != []


async def test_an_empty_table(migration, context):
    assert await migration.module.upgrade(context()) == {'filled': 0}
