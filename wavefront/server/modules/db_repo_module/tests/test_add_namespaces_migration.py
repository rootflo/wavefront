"""The namespaces migration, on a small database in the shape it starts from."""

from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from db_repo_module.ownership import (
    CHILD_RULES,
    COPYABLE,
    FOUND_BY_NAME,
    KEYED_CHILDREN,
    OWNED,
)

ALEMBIC_DIR = Path(__file__).resolve().parents[1] / 'db_repo_module' / 'alembic'
MIGRATION = ScriptDirectory(str(ALEMBIC_DIR)).get_revision('e7b4d92f60a8').module
AGENT, WORKFLOW, GONE = uuid4(), uuid4(), uuid4()
# In each table that had no namespace.
ONE, TWO = uuid4(), uuid4()
# Tables that had one.
ALREADY_OWNED = (
    'agentic_configurations',
    'agents',
    'chatbots',
    'guardrail_policies',
    'workflows',
)


@pytest.fixture
def connection(postgres_cluster):
    engine = sa.create_engine(
        sa.make_url(postgres_cluster.url()).set(drivername='postgresql+psycopg')
    )
    schema = f'migration_{uuid4().hex}'
    with engine.connect() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA {schema}'))
        connection.execute(sa.text(f'SET LOCAL search_path = {schema}'))
        run(
            connection,
            'CREATE TABLE namespaces (name varchar(255) PRIMARY KEY, '
            'created_at timestamp NOT NULL, updated_at timestamp NOT NULL)',
            'CREATE INDEX ix_namespaces_name ON namespaces (name)',
            "INSERT INTO namespaces VALUES ('a', now(), now()), ('b', now(), now()), "
            "('default', now(), now())",
            'CREATE TABLE agentic_triggers (name text, entity_type text, '
            'entity_id uuid, namespace varchar(255))',
        )
        for table in ALREADY_OWNED:
            run(
                connection,
                f'CREATE TABLE {table} (id uuid CONSTRAINT {table}_pkey PRIMARY KEY, '
                'namespace varchar(255) NOT NULL REFERENCES namespaces (name))',
            )
        for table in (*MIGRATION.NEWLY_OWNED, *MIGRATION.RECORDS):
            unique = MIGRATION.UNIQUE_NAMES.get(table, f'{table}_name')
            run(
                connection,
                f'CREATE TABLE {table} (id uuid CONSTRAINT {table}_pkey PRIMARY KEY, '
                f'name text DEFAULT gen_random_uuid() CONSTRAINT {unique} UNIQUE)',
                f"INSERT INTO {table} VALUES ('{ONE}')",
            )
        run(
            connection,
            'CREATE UNIQUE INDEX ix_voice_agent_tools_name ON voice_agent_tools (name)',
            f"INSERT INTO agents VALUES ('{AGENT}', 'a')",
            f"INSERT INTO workflows VALUES ('{WORKFLOW}', 'b')",
        )
        make_children_and_links(connection)
        # Never committed, so nothing is left behind.
        yield connection
    engine.dispose()


def make_children_and_links(connection):
    parents = {'agents': AGENT, 'workflows': WORKFLOW, 'chatbots': None}
    unique = {table: (name, on) for table, name, on in MIGRATION.UNIQUE_IN_PARENT}
    for table, column, parent, key, _ in MIGRATION.CHILDREN:
        run(connection, f'CREATE TABLE {table} ({column} uuid, name text, version int)')
        if table == 'voice_agent_tool_associations':
            run(connection, f'ALTER TABLE {table} ADD COLUMN tool_id uuid')
        if table in unique:
            name, on = unique[table]
            run(
                connection,
                f'ALTER TABLE {table} ADD CONSTRAINT {name} UNIQUE ({", ".join(on)})',
            )
        foreign_key(connection, table, column, parent, key)
        id = parents.get(parent, ONE)
        if id:
            run(
                connection,
                f'INSERT INTO {table} ({column}, name, version) '
                f"VALUES ('{id}', 'x', 1)",
            )
    run(
        connection,
        'ALTER TABLE dynamic_query_yaml ADD CONSTRAINT dynamic_query_yaml_pkey '
        'PRIMARY KEY (name, datasource_id)',
    )
    for table, column, target, key, _ in MIGRATION.LINKS:
        run(connection, f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} uuid')
        foreign_key(connection, table, column, target, key)


def foreign_key(connection, table, column, target, name):
    run(
        connection,
        f'ALTER TABLE {table} ADD CONSTRAINT {name} '
        f'FOREIGN KEY ({column}) REFERENCES {target} (id)',
    )


def run(connection, *statements):
    for statement in statements:
        connection.execute(sa.text(statement))


def migrate(connection, direction):
    with Operations.context(MigrationContext.configure(connection)):
        getattr(MIGRATION, direction)()


def rows(connection, query):
    return [tuple(row) for row in connection.execute(sa.text(query))]


def columns(connection, table):
    # Not the inspector: it would look in the public schema.
    found = connection.execute(sa.text(f'SELECT * FROM {table} LIMIT 0'))
    return set(found.keys())


def test_it_covers_every_owned_table():
    assert {
        *MIGRATION.NEWLY_OWNED,
        *ALREADY_OWNED,
        'agentic_triggers',
    } == OWNED


def test_it_covers_every_table_that_can_hold_a_copy():
    children = {(table, column) for table, column, *_ in MIGRATION.CHILDREN}

    assert set(MIGRATION.COPYABLE) == COPYABLE
    assert set(MIGRATION.UNIQUE_NAMES) == FOUND_BY_NAME
    assert children == {(table, CHILD_RULES[table].parent) for table in KEYED_CHILDREN}


def test_existing_and_new_rows_land_in_default(connection):
    migrate(connection, 'upgrade')

    for table in MIGRATION.NEWLY_OWNED:
        # What code from before the migration still sends.
        run(connection, f"INSERT INTO {table} (id) VALUES ('{TWO}')")
        found = rows(connection, f'SELECT id, namespace FROM {table}')
        assert set(found) == {(ONE, 'default'), (TWO, 'default')}, table
        with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
            run(connection, f"UPDATE {table} SET namespace = 'missing'")
    for table in MIGRATION.RECORDS:
        assert rows(connection, f'SELECT namespace FROM {table}') == [(None,)]


def test_triggers_take_their_targets_namespace(connection):
    run(
        connection,
        'INSERT INTO agentic_triggers VALUES '
        f"('agent', 'agent', '{AGENT}', NULL), "
        f"('workflow', 'workflow', '{WORKFLOW}', 'wrong'), "
        f"('gone', 'agent', '{GONE}', 'a')",
    )

    migrate(connection, 'upgrade')

    assert dict(rows(connection, 'SELECT name, namespace FROM agentic_triggers')) == {
        'agent': 'a',
        'workflow': 'b',
        'gone': 'default',
    }
    with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
        run(connection, "UPDATE agentic_triggers SET namespace = 'missing'")


def test_existing_namespaces_keep_their_name_as_their_id(connection):
    migrate(connection, 'upgrade')

    assert rows(connection, 'SELECT id, name FROM namespaces ORDER BY id') == [
        ('a', 'a'),
        ('b', 'b'),
        ('default', 'default'),
    ]


def add_namespace(connection, id, name):
    run(
        connection,
        'INSERT INTO namespaces (id, name, created_at, updated_at) '
        f"VALUES ('{id}', '{name}', now(), now())",
    )


def test_two_namespaces_never_share_a_name(connection):
    migrate(connection, 'upgrade')

    with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
        add_namespace(connection, 'other-id', 'a')


def test_the_old_names_of_a_namespace_go_with_it(connection):
    migrate(connection, 'upgrade')
    add_namespace(connection, 'new-id', 'new')

    run(connection, "INSERT INTO namespace_old_names VALUES ('old', 'new-id')")
    with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
        run(connection, "INSERT INTO namespace_old_names VALUES ('older', 'gone')")
    run(connection, "DELETE FROM namespaces WHERE id = 'new-id'")
    assert rows(connection, 'SELECT * FROM namespace_old_names') == []


def test_down_and_up_again(connection):
    tables = (*MIGRATION.NEWLY_OWNED, *MIGRATION.RECORDS)
    migrate(connection, 'upgrade')
    # What code from before the migration can't know: another name, and an id that
    # is no name.
    run(
        connection,
        "UPDATE namespaces SET name = 'renamed' WHERE id = 'a'",
        "INSERT INTO namespace_old_names VALUES ('a', 'a')",
    )
    add_namespace(connection, 'new-id', 'new')

    migrate(connection, 'downgrade')

    assert rows(connection, 'SELECT name FROM namespaces ORDER BY name') == [
        ('a',),
        ('b',),
        ('default',),
        ('new-id',),
    ]
    assert columns(connection, 'namespaces') == {'name', 'created_at', 'updated_at'}
    assert rows(connection, "SELECT to_regclass('namespace_old_names')") == [(None,)]
    links = {(table, column) for table, column, *_ in MIGRATION.LINKS}
    for table in tables:
        left = {column for of, column in links if of == table}
        assert columns(connection, table) == {'id', 'name'} | left
    for table, *_ in MIGRATION.CHILDREN:
        assert 'namespace' not in columns(connection, table)
    run(connection, "INSERT INTO agentic_triggers (name) VALUES ('no namespace')")

    migrate(connection, 'upgrade')
    for table in tables:
        assert 'namespace' in columns(connection, table)


def add_copy(connection, table, id=ONE, **values):
    add_namespace(connection, 'c', 'c')
    values = {'id': id, 'namespace': 'c', 'is_original': False, **values}
    placeholders = ', '.join(f':{name}' for name in values)
    connection.execute(
        sa.text(f'INSERT INTO {table} ({", ".join(values)}) VALUES ({placeholders})'),
        values,
    )


@pytest.mark.parametrize('table', sorted(COPYABLE))
def test_one_id_in_two_namespaces_has_one_original(connection, table):
    id = {'agents': AGENT, 'workflows': WORKFLOW}.get(table, ONE)
    if table in ('chatbots', 'agentic_configurations'):
        run(connection, f"INSERT INTO {table} (id, namespace) VALUES ('{ONE}', 'a')")
    migrate(connection, 'upgrade')
    add_copy(connection, table, id)

    home = 'a' if table in ALREADY_OWNED else 'default'
    assert rows(
        connection, f"SELECT namespace FROM {table} WHERE id = '{id}' AND is_original"
    ) == [('b' if table == 'workflows' else home,)]
    for statement in (
        f"UPDATE {table} SET is_original = true WHERE id = '{id}'",
        f"UPDATE {table} SET namespace = 'c' WHERE id = '{id}'",
    ):
        with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
            run(connection, statement)


CHILDREN = {table: (column, parent) for table, column, parent, *_ in MIGRATION.CHILDREN}


@pytest.mark.parametrize('table', ['agent_versions', 'dynamic_query_yaml'])
def test_children_say_which_parent_and_follow_it(connection, table):
    column, parent = CHILDREN[table]
    id, home = (AGENT, 'a') if parent == 'agents' else (ONE, 'default')
    migrate(connection, 'upgrade')
    add_copy(connection, parent, id)

    def add(name, version, namespace):
        run(
            connection,
            f'INSERT INTO {table} ({column}, name, version, namespace) '
            f"VALUES ('{id}', '{name}', {version}, {namespace})",
        )

    # The first one was there already. The same again, but of the copy.
    add('x', 1, "'c'")
    # A server from before the change names no namespace, and means the original.
    add('from-old-server', 2, 'NULL')
    found = f'SELECT name, namespace FROM {table} ORDER BY name, namespace'
    assert set(rows(connection, found)) == {
        ('x', home),
        ('x', 'c'),
        ('from-old-server', home),
    }
    with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
        add('z', 3, "'b'")

    # Moving the parent takes only its own along, and deleting it too.
    run(connection, f"UPDATE {parent} SET namespace = 'b' WHERE namespace = '{home}'")
    assert set(rows(connection, found)) == {
        ('x', 'b'),
        ('x', 'c'),
        ('from-old-server', 'b'),
    }
    run(connection, f"DELETE FROM {parent} WHERE namespace = 'c'")
    assert ('x', 'c') not in rows(connection, found)


def test_the_planner_knows_how_much_a_knowledge_base_holds(connection):
    """Or it searches a large one without its vector index."""
    documents = 'knowledge_base_documents'

    def expected(id, namespace):
        plan = connection.scalar(
            sa.text(
                f'EXPLAIN (FORMAT JSON) SELECT 1 FROM {documents} '
                f"WHERE knowledge_base_id = '{id}' AND namespace = '{namespace}'"
            )
        )
        return plan[0]['Plan']['Plan Rows']

    run(connection, f"INSERT INTO knowledge_bases (id) VALUES ('{TWO}')")
    for id in (ONE, TWO):
        run(
            connection,
            f'INSERT INTO {documents} (knowledge_base_id) '
            f"SELECT '{id}' FROM generate_series(1, 1000)",
        )

    migrate(connection, 'upgrade')

    assert 900 < expected(ONE, 'default') < 1100
    # Now the namespace says nothing that the knowledge base does not.
    run(
        connection,
        f"UPDATE knowledge_bases SET namespace = 'a' WHERE id = '{TWO}'",
        f'ANALYZE {documents}',
    )
    assert 900 < expected(TWO, 'a') < 1100


@pytest.mark.parametrize('what', ['id', 'name'])
def test_going_back_refuses_while_something_is_there_twice(connection, what):
    migrate(connection, 'upgrade')
    name = rows(connection, 'SELECT name FROM secrets')[0][0]
    if what == 'id':
        add_copy(connection, 'secrets')
    else:
        add_copy(connection, 'secrets', TWO, name=name)

    with pytest.raises(RuntimeError) as refused, connection.begin_nested():
        migrate(connection, 'downgrade')

    assert f'secrets.{what} {ONE if what == "id" else name}' in str(refused.value)
