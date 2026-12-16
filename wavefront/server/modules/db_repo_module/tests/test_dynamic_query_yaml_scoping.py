"""dynamic_query_yaml is keyed by (name, datasource_id), and the migration that
makes it so sits on a single, linear alembic history."""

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
    assert pk == {'name', 'datasource_id'}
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


def _op_with_orphans(remaining: int) -> MagicMock:
    op = MagicMock()
    op.get_bind.return_value.execute.return_value.scalar.return_value = remaining
    return op


def test_upgrade_backfills_orphans_then_makes_the_composite_key(monkeypatch):
    migration = _load_migration()
    op = _op_with_orphans(remaining=0)
    monkeypatch.setattr(migration, 'op', op)

    migration.upgrade()

    backfill_sql = str(op.get_bind.return_value.execute.call_args_list[0].args[0])
    assert 'UPDATE dynamic_query_yaml' in backfill_sql
    assert 'WHERE datasource_id IS NULL' in backfill_sql
    op.alter_column.assert_called_once()
    assert op.alter_column.call_args.kwargs['nullable'] is False
    op.drop_constraint.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', type_='primary'
    )
    op.create_primary_key.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', ['name', 'datasource_id']
    )


def test_upgrade_refuses_when_rows_cannot_be_assigned_a_datasource(monkeypatch):
    migration = _load_migration()
    op = _op_with_orphans(remaining=3)
    monkeypatch.setattr(migration, 'op', op)

    with pytest.raises(RuntimeError, match='3 dynamic_query_yaml row'):
        migration.upgrade()

    op.alter_column.assert_not_called()
    op.drop_constraint.assert_not_called()


def test_downgrade_restores_the_name_only_key(monkeypatch):
    migration = _load_migration()
    op = MagicMock()
    monkeypatch.setattr(migration, 'op', op)

    migration.downgrade()

    op.create_primary_key.assert_called_once_with(
        'dynamic_query_yaml_pkey', 'dynamic_query_yaml', ['name']
    )
    assert op.alter_column.call_args.kwargs['nullable'] is True
