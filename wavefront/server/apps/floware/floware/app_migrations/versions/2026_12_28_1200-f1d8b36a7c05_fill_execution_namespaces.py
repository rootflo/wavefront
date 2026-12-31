"""Fill in the namespace of executions made before the column existed

Run it once every old pod is gone: what an old pod writes afterwards stays empty.
To fill those in too, `downgrade f1d8b36a7c05` (changes no data) and `upgrade`
again; an applied migration is otherwise skipped.
"""

from typing import List
from uuid import UUID

from sqlalchemy import text

from floware.app_migrations.context import AppMigrationContext

revision = 'f1d8b36a7c05'
down_revision = 'c4e7a1f09b2d'
description = 'Fill in the namespace of old executions'
blocking = False

BATCH_SIZE = 5000

# Nothing to fill in where the agent or workflow is gone: those stay empty. There
# were no copies when these ran.
_MISSING = """
    FROM async_agentic_executions e
    LEFT JOIN agents a
        ON e.entity_type = 'agent' AND a.id = e.entity_id AND a.is_original
    LEFT JOIN workflows w
        ON e.entity_type = 'workflow' AND w.id = e.entity_id AND w.is_original
    WHERE e.namespace IS NULL AND COALESCE(a.namespace, w.namespace) IS NOT NULL
"""

_COUNT_MISSING = text(f'SELECT count(*) {_MISSING}')

# Walks the primary key, so each row is looked at once. Plain SQL, because the
# model would set updated_at and make every old run look recent.
_FILL_BATCH = text(
    f"""
    WITH batch AS (
        SELECT id FROM async_agentic_executions
        WHERE id > :after ORDER BY id LIMIT :size
    ), found AS (
        SELECT e.id, COALESCE(a.namespace, w.namespace) AS namespace
        {_MISSING} AND e.id IN (SELECT id FROM batch)
    ), filled AS (
        UPDATE async_agentic_executions e SET namespace = found.namespace
        FROM found WHERE e.id = found.id
        RETURNING e.id
    )
    SELECT (SELECT id FROM batch ORDER BY id DESC LIMIT 1) AS last,
           (SELECT count(*) FROM filled) AS filled
    """
)


async def _count_missing(ctx: AppMigrationContext) -> int:
    async with ctx.db_client.session() as session:
        return await session.scalar(_COUNT_MISSING)


async def upgrade(ctx: AppMigrationContext) -> dict:
    if ctx.dry_run:
        missing = await _count_missing(ctx)
        print(f'[dry-run] async_agentic_executions: {missing} to fill in')
        return {'filled': 0, 'missing': missing}

    filled = 0
    last = UUID(int=0)
    while last is not None:
        async with ctx.db_client.session() as session:
            batch = (
                await session.execute(_FILL_BATCH, {'after': last, 'size': BATCH_SIZE})
            ).one()
            await session.commit()
        filled += batch.filled
        last = batch.last
    print(f'async_agentic_executions: {filled} filled in')
    return {'filled': filled}


async def verify(ctx: AppMigrationContext) -> List[str]:
    missing = await _count_missing(ctx)
    return [f'{missing} execution(s) still have no namespace'] if missing else []


async def downgrade(ctx: AppMigrationContext) -> dict:
    print('Nothing to undo: the filled-in values are correct either way')
    return {}
