"""Fill in the namespace of datasource changes made before the column existed

Everything was in `default` then. Run it once every old pod is gone: what an old pod
writes afterwards stays empty. To fill those in too, `downgrade a3c9e5d7f214`
(changes no data) and `upgrade` again; an applied migration is otherwise skipped.
"""

from typing import List
from uuid import UUID

from sqlalchemy import text

from floware.app_migrations.context import AppMigrationContext

revision = 'a3c9e5d7f214'
down_revision = 'f1d8b36a7c05'
description = 'Fill in the namespace of old datasource changes'
blocking = False

BATCH_SIZE = 5000

_COUNT_MISSING = text(
    'SELECT count(*) FROM datasource_audit_logs WHERE namespace IS NULL'
)

# Walks the primary key, so each row is looked at once.
_FILL_BATCH = text(
    """
    WITH batch AS (
        SELECT id FROM datasource_audit_logs
        WHERE id > :after ORDER BY id LIMIT :size
    ), filled AS (
        UPDATE datasource_audit_logs SET namespace = 'default'
        WHERE namespace IS NULL AND id IN (SELECT id FROM batch)
        RETURNING id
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
        print(f'[dry-run] datasource_audit_logs: {missing} to fill in')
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
    print(f'datasource_audit_logs: {filled} filled in')
    return {'filled': filled}


async def verify(ctx: AppMigrationContext) -> List[str]:
    missing = await _count_missing(ctx)
    return (
        [f'{missing} datasource change(s) still have no namespace'] if missing else []
    )


async def downgrade(ctx: AppMigrationContext) -> dict:
    print('Nothing to undo: the filled-in values are correct either way')
    return {}
