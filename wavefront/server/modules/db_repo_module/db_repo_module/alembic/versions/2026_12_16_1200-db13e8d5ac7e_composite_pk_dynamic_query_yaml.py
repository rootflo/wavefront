"""composite primary key for dynamic_query_yaml

Revision ID: db13e8d5ac7e
Revises: d7f2a9c4e1b3
Create Date: 2026-12-16 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'db13e8d5ac7e'
down_revision: Union[str, None] = 'd7f2a9c4e1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Object-storage datasource types, frozen as of this migration. Dynamic queries
# only run on SQL datasources, so orphaned queries never belong to one of these.
FILE_STORAGE_TYPES = ('aws_s3', 'gcs', 'azure_blob_storage')


def upgrade() -> None:
    # datasource_id must be non-null to take part in the primary key. Queries
    # stored without one were reachable from any datasource; every deployment has
    # exactly one SQL (non-file-storage) datasource, so they are assigned to it.
    # Anything else is ambiguous and stops the upgrade instead of guessing.
    conn = op.get_bind()
    orphans = (
        conn.execute(
            sa.text(
                'SELECT name FROM dynamic_query_yaml '
                'WHERE datasource_id IS NULL ORDER BY name'
            )
        )
        .scalars()
        .all()
    )
    if orphans:
        sql_datasources = (
            conn.execute(
                sa.text(
                    'SELECT id FROM datasource '
                    'WHERE type NOT IN :file_types ORDER BY created_at, id'
                ).bindparams(sa.bindparam('file_types', expanding=True)),
                {'file_types': list(FILE_STORAGE_TYPES)},
            )
            .scalars()
            .all()
        )
        if len(sql_datasources) != 1:
            raise RuntimeError(
                f'{len(orphans)} dynamic_query_yaml row(s) have no datasource_id '
                f'({", ".join(orphans)}), and {len(sql_datasources)} non-file-storage '
                'datasources exist to assign them to (expected exactly 1). Set '
                'datasource_id on these rows before upgrading.'
            )
        conn.execute(
            sa.text(
                'UPDATE dynamic_query_yaml SET datasource_id = :datasource_id '
                'WHERE datasource_id IS NULL'
            ),
            {'datasource_id': sql_datasources[0]},
        )

    op.alter_column(
        'dynamic_query_yaml',
        'datasource_id',
        existing_type=sa.UUID(),
        nullable=False,
    )
    op.drop_constraint('dynamic_query_yaml_pkey', 'dynamic_query_yaml', type_='primary')
    op.create_primary_key(
        'dynamic_query_yaml_pkey',
        'dynamic_query_yaml',
        ['name', 'datasource_id'],
    )


def downgrade() -> None:
    # The name-only key cannot hold a query name used by two datasources; refuse
    # rather than pick which datasource's query to drop.
    conn = op.get_bind()
    shared_names = (
        conn.execute(
            sa.text(
                'SELECT name FROM dynamic_query_yaml '
                'GROUP BY name HAVING COUNT(*) > 1 ORDER BY name'
            )
        )
        .scalars()
        .all()
    )
    if shared_names:
        raise RuntimeError(
            'Cannot restore the name-only primary key: these dynamic query names '
            f'exist on more than one datasource: {", ".join(shared_names)}. '
            'Delete or rename the extra copies before downgrading.'
        )

    op.drop_constraint('dynamic_query_yaml_pkey', 'dynamic_query_yaml', type_='primary')
    op.create_primary_key(
        'dynamic_query_yaml_pkey',
        'dynamic_query_yaml',
        ['name'],
    )
    # Back to the column as bb3907e50d30 created it: nullable.
    op.alter_column(
        'dynamic_query_yaml',
        'datasource_id',
        existing_type=sa.UUID(),
        nullable=True,
    )
