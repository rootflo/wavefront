"""dynamic_query_yaml is keyed by its name and datasource, and the migration that
made it so sits on a single, linear alembic history."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic.script import ScriptDirectory

from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml

ALEMBIC_DIR = Path(__file__).resolve().parents[1] / 'db_repo_module' / 'alembic'
REVISION = 'db13e8d5ac7e'


def _scripts() -> ScriptDirectory:
    return ScriptDirectory(str(ALEMBIC_DIR))


def test_primary_key_is_name_and_datasource():
    pk = {column.name for column in DynamicQueryYaml.__table__.primary_key.columns}
    # Whose datasource, because a copy of one has the same id.
    assert pk == {'name', 'datasource_id', 'namespace'}
    assert DynamicQueryYaml.__table__.c.datasource_id.nullable is False


def test_migration_history_has_a_single_head():
    heads = _scripts().get_heads()
    assert len(heads) == 1, f'multiple alembic heads: {heads}'


def test_composite_key_migration_runs_after_every_earlier_migration():
    """It must not fork off an older revision: everything before it in file
    order is one of its ancestors."""
    scripts = _scripts()
    ancestors = {
        rev.revision for rev in scripts.iterate_revisions(REVISION, 'base')
    } - {REVISION}
    migration = scripts.get_revision(REVISION)
    older = [
        rev.revision
        for rev in scripts.walk_revisions()
        if Path(rev.path).name < Path(migration.path).name
    ]
    assert set(older) <= ancestors


def _load_migration():
    path = Path(_scripts().get_revision(REVISION).path)
    spec = importlib.util.spec_from_file_location(f'migration_{REVISION}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeConnection:
    """Answers the migration's lookups and records every statement run."""

    def __init__(self, orphans=(), sql_datasources=(), shared_names=()):
        self.answers = {
            'FROM dynamic_query_yaml WHERE datasource_id IS NULL': list(orphans),
            'FROM datasource WHERE type NOT IN': list(sql_datasources),
            'GROUP BY name HAVING': list(shared_names),
        }
        self.statements = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params))
        result = MagicMock()
        for fragment, rows in self.answers.items():
            if fragment in sql:
                result.scalars.return_value.all.return_value = rows
        return result

    def updates(self):
        return [(sql, p) for sql, p in self.statements if sql.startswith('UPDATE')]


def _run(monkeypatch, step, connection):
    migration = _load_migration()
    op = MagicMock()
    op.get_bind.return_value = connection
    monkeypatch.setattr(migration, 'op', op)
    getattr(migration, step)()
    return op


def _assert_composite_key_made(op):
    assert op.alter_column.call_args.kwargs['nullable'] is False
    op.drop_constraint.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', type_='primary'
    )
    op.create_primary_key.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', ['name', 'datasource_id']
    )


def test_upgrade_without_orphans_only_changes_the_key(monkeypatch):
    connection = _FakeConnection()

    op = _run(monkeypatch, 'upgrade', connection)

    assert connection.updates() == []
    _assert_composite_key_made(op)


def test_upgrade_gives_orphans_to_the_only_sql_datasource(monkeypatch):
    connection = _FakeConnection(orphans=['churn', 'sales'], sql_datasources=['pg'])

    op = _run(monkeypatch, 'upgrade', connection)

    [(sql, params)] = connection.updates()
    assert 'WHERE datasource_id IS NULL' in sql
    assert params == {'datasource_id': 'pg'}
    _assert_composite_key_made(op)


def test_upgrade_never_considers_file_storage_datasources(monkeypatch):
    connection = _FakeConnection(orphans=['sales'], sql_datasources=['pg'])

    _run(monkeypatch, 'upgrade', connection)

    [(sql, params)] = [
        (sql, p) for sql, p in connection.statements if 'FROM datasource' in sql
    ]
    assert 'type NOT IN' in sql
    assert set(params['file_types']) == {'aws_s3', 'gcs', 'azure_blob_storage'}


@pytest.mark.parametrize('sql_datasources', [[], ['pg-1', 'pg-2']])
def test_upgrade_refuses_to_guess_without_exactly_one_sql_datasource(
    monkeypatch, sql_datasources
):
    connection = _FakeConnection(
        orphans=['churn', 'sales'], sql_datasources=sql_datasources
    )

    with pytest.raises(RuntimeError, match=r'2 dynamic_query_yaml row.*churn, sales'):
        _run(monkeypatch, 'upgrade', connection)

    assert connection.updates() == []


def test_upgrade_refusal_leaves_the_schema_alone(monkeypatch):
    migration = _load_migration()
    op = MagicMock()
    op.get_bind.return_value = _FakeConnection(orphans=['sales'])
    monkeypatch.setattr(migration, 'op', op)

    with pytest.raises(RuntimeError):
        migration.upgrade()

    op.alter_column.assert_not_called()
    op.drop_constraint.assert_not_called()


def test_downgrade_restores_the_name_only_nullable_key(monkeypatch):
    op = _run(monkeypatch, 'downgrade', _FakeConnection())

    op.create_primary_key.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', ['name']
    )
    assert op.alter_column.call_args.kwargs['nullable'] is True


def test_downgrade_refuses_when_a_name_is_on_two_datasources(monkeypatch):
    migration = _load_migration()
    op = MagicMock()
    op.get_bind.return_value = _FakeConnection(shared_names=['sales'])
    monkeypatch.setattr(migration, 'op', op)

    with pytest.raises(RuntimeError, match='more than one datasource: sales'):
        migration.downgrade()

    op.drop_constraint.assert_not_called()
    op.create_primary_key.assert_not_called()
