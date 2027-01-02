"""give every resource a namespace, and every namespace an id

What had no namespace goes to `default`; triggers go to their target's namespace.

A namespace's id never changes, its name can. Those that exist keep their name as
their id, so what other tables, files and old servers say about them stays right.

Several namespaces can have something with the same id, and the same name: the key
becomes the id and the namespace. The rows right below such a thing get its
namespace too. Links to it (a chatbot's model) can no longer be foreign keys, as
they hold only an id.

Going back, a namespace created since then is called by its id, which is what
everything in it points at. Old names are forgotten. It refuses while an id or a
name is there twice.

Revision ID: e7b4d92f60a8
Revises: db13e8d5ac7e
Create Date: 2026-12-30 15:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e7b4d92f60a8'
down_revision: Union[str, None] = 'db13e8d5ac7e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Had no namespace until now.
NEWLY_OWNED = (
    'api_services',
    'datasource',
    'email_connections',
    'image_knowledge_bases',
    'knowledge_bases',
    'llm_inference_config',
    'message_processors',
    'oauth_apps',
    'scheduled_job',
    'secrets',
    'stt_configs',
    'telephony_configs',
    'tts_configs',
    'voice_agent_tools',
    'voice_agents',
)

RECORDS = ('async_agentic_executions', 'datasource_audit_logs')

# Several namespaces can have the same id.
COPYABLE = (
    'agentic_configurations',
    'agents',
    'api_services',
    'chatbots',
    'datasource',
    'knowledge_bases',
    'llm_inference_config',
    'message_processors',
    'oauth_apps',
    'secrets',
    'stt_configs',
    'telephony_configs',
    'tts_configs',
    'voice_agent_tools',
    'voice_agents',
    'workflows',
)

# Table, column, the table it leads to, the foreign key's name until now, ON DELETE.
CHILDREN = (
    ('agent_versions', 'agent_id', 'agents', 'agent_versions_agent_id_fkey', 'CASCADE'),
    ('chat_sessions', 'chatbot_id', 'chatbots', 'chat_sessions_chatbot_id_fkey', None),
    (
        'dynamic_query_yaml',
        'datasource_id',
        'datasource',
        'dynamic_query_yaml_datasource_id_fkey',
        'CASCADE',
    ),
    (
        'knowledge_base_documents',
        'knowledge_base_id',
        'knowledge_bases',
        'knowledge_base_documents_knowledge_base_id_fkey',
        'CASCADE',
    ),
    (
        'voice_agent_tool_associations',
        'voice_agent_id',
        'voice_agents',
        'voice_agent_tool_associations_voice_agent_id_fkey',
        'CASCADE',
    ),
    (
        'workflow_pipeline',
        'workflow_id',
        'workflows',
        'fk_workflow_pipeline_workflow_id',
        None,
    ),
    (
        'workflow_versions',
        'workflow_id',
        'workflows',
        'workflow_versions_workflow_id_fkey',
        'CASCADE',
    ),
)

# The same for links from one thing to another, which hold only an id.
LINKS = (
    (
        'chatbots',
        'llm_config_id',
        'llm_inference_config',
        'chatbots_llm_config_id_fkey',
        None,
    ),
    (
        'email_connections',
        'oauth_app_id',
        'oauth_apps',
        'email_connections_oauth_app_id_fkey',
        'RESTRICT',
    ),
    (
        'voice_agent_tool_associations',
        'tool_id',
        'voice_agent_tools',
        'voice_agent_tool_associations_tool_id_fkey',
        'CASCADE',
    ),
    (
        'voice_agents',
        'llm_config_id',
        'llm_inference_config',
        'voice_agents_llm_config_id_fkey',
        None,
    ),
    (
        'voice_agents',
        'stt_config_id',
        'stt_configs',
        'voice_agents_stt_config_id_fkey',
        None,
    ),
    (
        'voice_agents',
        'telephony_config_id',
        'telephony_configs',
        'voice_agents_telephony_config_id_fkey',
        None,
    ),
    (
        'voice_agents',
        'tts_config_id',
        'tts_configs',
        'voice_agents_tts_config_id_fkey',
        None,
    ),
)

# Names that were unique in the whole deployment, and the constraint that said so.
UNIQUE_NAMES = {
    'knowledge_bases': 'knowledge_bases_name_key',
    'message_processors': 'message_processors_name_key',
    'oauth_apps': 'uq_oauth_app_name',
    'secrets': 'uq_secret_name',
    'voice_agent_tools': 'uq_voice_agent_tool_name',
}

# Unique within the parent, whose id alone no longer says which parent.
UNIQUE_IN_PARENT = (
    ('agent_versions', 'uq_agent_versions_agent_id_version', ['agent_id', 'version']),
    (
        'voice_agent_tool_associations',
        'uq_voice_agent_tool',
        ['voice_agent_id', 'tool_id'],
    ),
    (
        'workflow_versions',
        'uq_workflow_versions_workflow_id_version',
        ['workflow_id', 'version'],
    ),
)


def upgrade() -> None:
    # Every table below stays locked until this commits. Waiting for a lock would
    # also hold up everyone queueing behind it, so give up instead: the old
    # version keeps serving and the next start tries again.
    op.execute("SET LOCAL lock_timeout = '5s'")

    # Renamed, so that the foreign keys that lead here come along as they are.
    op.alter_column('namespaces', 'name', new_column_name='id')
    op.execute('ALTER INDEX ix_namespaces_name RENAME TO ix_namespaces_id')
    op.add_column('namespaces', sa.Column('name', sa.String(length=255), nullable=True))
    op.execute('UPDATE namespaces SET name = id')
    op.alter_column('namespaces', 'name', nullable=False)
    op.create_index(op.f('ix_namespaces_name'), 'namespaces', ['name'], unique=True)
    op.create_table(
        'namespace_old_names',
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('namespace_id', sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(
            ['namespace_id'], ['namespaces.id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('name'),
    )
    op.create_index(
        op.f('ix_namespace_old_names_namespace_id'),
        'namespace_old_names',
        ['namespace_id'],
    )

    op.add_column('namespaces', sa.Column('description', sa.Text(), nullable=True))

    for table in NEWLY_OWNED:
        op.add_column(
            table,
            sa.Column(
                'namespace',
                sa.String(length=255),
                sa.ForeignKey('namespaces.id'),
                nullable=False,
                server_default='default',
            ),
        )
        op.create_index(op.f(f'ix_{table}_namespace'), table, ['namespace'])

    # It was free text that nothing checked. Runs use the target's namespace.
    op.execute(
        """
        UPDATE agentic_triggers AS t SET namespace = COALESCE(
            (SELECT a.namespace FROM agents a
             WHERE t.entity_type = 'agent' AND a.id = t.entity_id),
            (SELECT w.namespace FROM workflows w
             WHERE t.entity_type = 'workflow' AND w.id = t.entity_id),
            'default'
        )
        """
    )
    op.alter_column('agentic_triggers', 'namespace', nullable=False)
    op.create_foreign_key(
        'agentic_triggers_namespace_fkey',
        'agentic_triggers',
        'namespaces',
        ['namespace'],
        ['id'],
    )
    op.create_index(
        op.f('ix_agentic_triggers_namespace'), 'agentic_triggers', ['namespace']
    )

    for table in RECORDS:
        op.add_column(
            table, sa.Column('namespace', sa.String(length=255), nullable=True)
        )

    _allow_the_same_id_in_two_namespaces()


def _allow_the_same_id_in_two_namespaces() -> None:
    for table, _, _, name, _ in (*CHILDREN, *LINKS):
        op.drop_constraint(name, table, type_='foreignkey')

    for table in COPYABLE:
        op.add_column(
            table,
            sa.Column(
                'is_original', sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        )
        op.create_index(
            f'uq_{table}_original',
            table,
            ['id'],
            unique=True,
            postgresql_where=sa.text('is_original'),
        )
        op.drop_constraint(f'{table}_pkey', table, type_='primary')
        # The id first: most lookups have only that.
        op.create_primary_key(f'{table}_pkey', table, ['id', 'namespace'])

    for table, name in UNIQUE_NAMES.items():
        op.drop_constraint(name, table, type_='unique')
        op.create_unique_constraint(
            f'uq_{table}_namespace_name', table, ['namespace', 'name']
        )
    op.drop_index('ix_voice_agent_tools_name', 'voice_agent_tools')
    op.create_index('ix_voice_agent_tools_name', 'voice_agent_tools', ['name'])

    for table, column, parent, name, ondelete in CHILDREN:
        if parent in NEWLY_OWNED:
            # All of these parents are in `default`. Unlike an UPDATE, a column default
            # does not write every row again.
            op.add_column(
                table,
                sa.Column(
                    'namespace',
                    sa.String(length=255),
                    nullable=False,
                    server_default='default',
                ),
            )
            op.alter_column(table, 'namespace', server_default=None)
        else:
            op.add_column(
                table, sa.Column('namespace', sa.String(length=255), nullable=True)
            )
            op.execute(
                f'UPDATE {table} AS child SET namespace = parent.namespace '
                f'FROM {parent} AS parent WHERE parent.id = child.{column}'
            )
            op.alter_column(table, 'namespace', nullable=False)
        op.create_foreign_key(
            f'{table}_{column}_namespace_fkey',
            table,
            parent,
            [column, 'namespace'],
            ['id', 'namespace'],
            onupdate='CASCADE',
            ondelete=ondelete,
        )

    for table, name, columns in UNIQUE_IN_PARENT:
        op.drop_constraint(name, table, type_='unique')
        op.create_unique_constraint(name, table, [*columns, 'namespace'])
    op.drop_constraint('dynamic_query_yaml_pkey', 'dynamic_query_yaml', type_='primary')
    op.create_primary_key(
        'dynamic_query_yaml_pkey',
        'dynamic_query_yaml',
        ['name', 'datasource_id', 'namespace'],
    )

    # Servers from before this change keep running for a while, and add rows to
    # these tables without a namespace. They only know the original.
    op.execute(
        """
        CREATE FUNCTION fill_namespace_from_original() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            EXECUTE format(
                'SELECT namespace FROM %I WHERE id = ($1).%I AND is_original',
                TG_ARGV[0], TG_ARGV[1]
            ) INTO NEW.namespace USING NEW;
            RETURN NEW;
        END $$
        """
    )
    for table, column, parent, _, _ in CHILDREN:
        op.execute(
            f'CREATE TRIGGER fill_namespace BEFORE INSERT ON {table} '
            'FOR EACH ROW WHEN (NEW.namespace IS NULL) '
            f"EXECUTE FUNCTION fill_namespace_from_original('{parent}', '{column}')"
        )

    # Without these the planner takes the namespace for one more filter that leaves
    # few rows, and searches a large knowledge base without its vector index: at
    # first because nothing is known about the new column, later because it follows
    # from the knowledge base. Going back drops them with the column.
    op.execute(
        'CREATE STATISTICS st_knowledge_base_documents_namespace (dependencies) '
        'ON knowledge_base_id, namespace FROM knowledge_base_documents'
    )
    op.execute('ANALYZE knowledge_base_documents')


def _refuse_if_anything_is_there_twice() -> None:
    twice = []
    for table, column in (
        *((table, 'id') for table in COPYABLE),
        *((table, 'name') for table in UNIQUE_NAMES),
    ):
        found = op.get_bind().execute(
            sa.text(
                f'SELECT {column}::text FROM {table} '
                f'GROUP BY {column} HAVING count(*) > 1 ORDER BY 1 LIMIT 5'
            )
        )
        twice += [f'{table}.{column} {value}' for value in found.scalars()]
    if twice:
        raise RuntimeError(
            'Going back needs every id and name to be there once. In several '
            f'namespaces (up to 5 of each): {", ".join(twice)}'
        )


def _go_back_to_one_of_each_id() -> None:
    _refuse_if_anything_is_there_twice()

    for table, column, _, _, _ in CHILDREN:
        op.execute(f'DROP TRIGGER fill_namespace ON {table}')
        op.drop_constraint(
            f'{table}_{column}_namespace_fkey', table, type_='foreignkey'
        )
        # Takes the constraints that name it along, which are made again below.
        op.drop_column(table, 'namespace')
    op.execute('DROP FUNCTION fill_namespace_from_original()')
    op.create_primary_key(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', ['name', 'datasource_id']
    )
    for table, name, columns in UNIQUE_IN_PARENT:
        op.create_unique_constraint(name, table, columns)

    for table, name in UNIQUE_NAMES.items():
        op.drop_constraint(f'uq_{table}_namespace_name', table, type_='unique')
        op.create_unique_constraint(name, table, ['name'])
    op.drop_index('ix_voice_agent_tools_name', 'voice_agent_tools')
    op.create_index(
        'ix_voice_agent_tools_name', 'voice_agent_tools', ['name'], unique=True
    )

    for table in COPYABLE:
        op.drop_constraint(f'{table}_pkey', table, type_='primary')
        op.create_primary_key(f'{table}_pkey', table, ['id'])
        # Takes its index with it.
        op.drop_column(table, 'is_original')

    for table, column, target, name, ondelete in (*CHILDREN, *LINKS):
        op.create_foreign_key(name, table, target, [column], ['id'], ondelete=ondelete)


def downgrade() -> None:
    _go_back_to_one_of_each_id()

    for table in RECORDS:
        op.drop_column(table, 'namespace')

    op.drop_index(op.f('ix_agentic_triggers_namespace'), 'agentic_triggers')
    op.drop_constraint(
        'agentic_triggers_namespace_fkey', 'agentic_triggers', type_='foreignkey'
    )
    op.alter_column('agentic_triggers', 'namespace', nullable=True)

    # Takes the index and the foreign key with it.
    for table in NEWLY_OWNED:
        op.drop_column(table, 'namespace')

    op.drop_column('namespaces', 'description')

    op.drop_table('namespace_old_names')
    # Takes its index with it.
    op.drop_column('namespaces', 'name')
    op.alter_column('namespaces', 'id', new_column_name='name')
    op.execute('ALTER INDEX ix_namespaces_id RENAME TO ix_namespaces_name')
