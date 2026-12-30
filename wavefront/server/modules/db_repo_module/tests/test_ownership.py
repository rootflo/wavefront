"""Every table is in one ownership group, and its columns follow the group's rule."""

from collections import Counter
from datetime import datetime

import db_repo_module.models  # noqa: F401  (registers every table)
import pytest
from db_repo_module.database.base import Base
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.voice_agent_tool import ToolType, VoiceAgentTool
from db_repo_module.ownership import (
    CHILD_RULES,
    COPYABLE,
    FOUND_BY_NAME,
    GLOBAL,
    INHERITED,
    KEYED_CHILDREN,
    OWNED,
    RECORDS,
    Copyable,
    KeyedChild,
    NamespaceOwned,
)
from flo_testing.db import insert_minimal_row
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    inspect,
    select,
)

TABLES = Base.metadata.tables
MODELS = {mapper.local_table.name: mapper.class_ for mapper in Base.registry.mappers}
# Callers of these always name a namespace, so there is no default.
WITHOUT_DEFAULT = {
    'agentic_configurations',
    'agentic_triggers',
    'agents',
    'chatbots',
    'guardrail_policies',
    'workflows',
}


def parents(table):
    return {key.column.table.name for key in TABLES[table].foreign_keys}


def namespace_keys(table):
    return {key.target_fullname for key in TABLES[table].c.namespace.foreign_keys}


def misplaced(tables, *groups):
    """Tables in no group, in several, or in one without existing."""
    counts = Counter(table for group in groups for table in group)
    return {table for table in {*tables, *counts} if counts[table] != 1} | (
        set(counts) - set(tables)
    )


def test_every_table_is_in_exactly_one_group():
    wrong = misplaced(TABLES, OWNED, INHERITED, RECORDS, GLOBAL)
    assert wrong == set(), 'each table goes in one group in ownership.py'


def test_the_check_above_finds_each_mistake():
    assert misplaced({'a', 'b'}, {'a'}, {'b'}) == set()
    assert misplaced({'a', 'new'}, {'a'}, set()) == {'new'}
    assert misplaced({'a', 'twice'}, {'a', 'twice'}, {'twice'}) == {'twice'}
    assert misplaced({'a'}, {'a', 'gone'}, set()) == {'gone'}


@pytest.mark.parametrize('table', sorted(OWNED))
def test_owned_tables_have_a_required_namespace(table):
    column = TABLES[table].c.namespace

    assert not column.nullable
    assert namespace_keys(table) == {'namespaces.id'}
    assert issubclass(MODELS[table], NamespaceOwned)
    assert (column.server_default is None) == (table in WITHOUT_DEFAULT)


def test_only_owned_models_use_the_mixin():
    owned = {name for name in MODELS if issubclass(MODELS[name], NamespaceOwned)}
    assert owned == OWNED


@pytest.mark.parametrize('table', sorted(INHERITED))
def test_inherited_tables_lead_to_an_owned_one(table):
    assert ('namespace' in TABLES[table].c) == (table in KEYED_CHILDREN)

    seen, reached = {table}, parents(table)
    while reached - seen and not reached & OWNED:
        seen |= reached
        reached = set().union(*(parents(name) for name in reached))
    assert reached & OWNED


@pytest.mark.parametrize('table', sorted(INHERITED))
def test_a_child_rule_names_foreign_keys_that_lead_to_an_owner(table):
    rule = CHILD_RULES[table]

    def owner(table, column):
        (key,) = TABLES[table].c[column].foreign_keys
        parent = key.column.table.name
        if parent in OWNED:
            return parent
        return owner(parent, CHILD_RULES[parent].parent)

    assert owner(table, rule.parent) in OWNED
    for column, target in rule.also:
        # Not a foreign key: it holds an id that several namespaces can have.
        assert not TABLES[table].c[column].foreign_keys
        assert target in COPYABLE


def with_mixin(mixin):
    return {name for name in MODELS if issubclass(MODELS[name], mixin)}


def test_what_can_be_copied_is_told_apart_by_id_and_namespace():
    assert with_mixin(Copyable) == COPYABLE < OWNED
    for table in COPYABLE:
        assert {column.name for column in TABLES[table].primary_key} == {
            'id',
            'namespace',
        }
        assert f'uq_{table}_original' in {index.name for index in TABLES[table].indexes}


def uniques(table):
    """The columns of each unique constraint or index, and of the key."""
    table = TABLES[table]
    found = [*table.constraints, *(index for index in table.indexes if index.unique)]
    return [
        {column.name for column in one.columns}
        for one in found
        if not isinstance(one, (CheckConstraint, ForeignKeyConstraint))
    ]


def test_a_child_of_something_copyable_says_which_parent():
    below_copyable = {table for table in INHERITED if parents(table) & COPYABLE}
    assert with_mixin(KeyedChild) == KEYED_CHILDREN == below_copyable
    for table in KEYED_CHILDREN:
        parent = CHILD_RULES[table].parent
        (key,) = (
            key
            for key in TABLES[table].foreign_key_constraints
            if parent in key.column_keys
        )
        assert set(key.column_keys) == {parent, 'namespace'}
        assert key.onupdate == 'CASCADE', 'or moving the parent fails'
        for unique in uniques(table):
            assert parent not in unique or 'namespace' in unique


def test_names_are_unique_within_a_namespace():
    for table in FOUND_BY_NAME:
        assert {'namespace', 'name'} in uniques(table)
        assert {'name'} not in uniques(table)


def test_nothing_points_at_something_copyable_by_its_id_alone():
    """The database would refuse it anyway: such an id is not unique."""
    wrong = {
        (table.name, key.column_keys[0])
        for table in TABLES.values()
        for key in table.foreign_key_constraints
        if key.referred_table.name in COPYABLE and len(key.column_keys) == 1
    }
    assert wrong == set()


def test_no_global_model_has_a_relationship_to_a_namespaced_one():
    """Such a query names only the global model, so it would not be checked."""
    wrong = {
        f'{model.__name__}.{relationship.key}'
        for table, model in MODELS.items()
        if table in GLOBAL
        for relationship in inspect(model).relationships
        if relationship.mapper.local_table.name not in GLOBAL
    }
    assert wrong == set()


@pytest.mark.parametrize('table', sorted(RECORDS))
def test_records_outlive_their_namespace(table):
    assert namespace_keys(table) == set()


# Says what a namespace was called, and doesn't belong to it.
ABOUT_NAMESPACES = {'namespace_old_names'}


@pytest.mark.parametrize('table', sorted(GLOBAL - ABOUT_NAMESPACES))
def test_global_tables_have_no_namespace(table):
    assert 'namespace' not in TABLES[table].c


# Must satisfy a check constraint.
CHECKED_VALUES = {'knowledge_bases': {'type': 'text'}}


@pytest.mark.parametrize('table', sorted(OWNED - WITHOUT_DEFAULT))
async def test_rows_without_a_namespace_land_in_default(test_session, table):
    table = TABLES[table]
    async with test_session() as session:
        await insert_minimal_row(session, table, **CHECKED_VALUES.get(table.name, {}))
        assert await session.scalar(select(table.c.namespace)) == 'default'


def test_dicts_that_old_code_rebuilds_models_from_leave_the_namespace_out():
    """They are cached, and one is sent to the worker. Servers and workers on
    older code call Model(**dict), which fails on a column they do not know: LLM
    calls would break during a deploy, and for 24 hours after a rollback."""
    config = LlmInferenceConfig(llm_model='m', type='openai', namespace_id='default')
    tool = VoiceAgentTool(name='t', tool_type=ToolType.API, namespace_id='default')

    for stored in (
        config.to_stored_dict(),
        config.to_dict(),
        tool.to_dict(exclude_sensitive=False),
    ):
        assert not {'namespace', 'namespace_id'} & stored.keys()


DICTS = {
    table: model
    for table, model in MODELS.items()
    if table in OWNED and hasattr(model, 'to_dict')
}


@pytest.mark.parametrize('table', sorted(DICTS))
def test_dicts_never_pass_an_id_off_as_a_name(table):
    row = DICTS[table](namespace_id='ns-a')
    for attribute in inspect(DICTS[table]).column_attrs:
        if isinstance(attribute.columns[0].type, DateTime):
            setattr(row, attribute.key, datetime(2026, 1, 1))

    found = row.to_dict()

    assert 'namespace' not in found
    assert found.get('namespace_id', 'ns-a') == 'ns-a'
