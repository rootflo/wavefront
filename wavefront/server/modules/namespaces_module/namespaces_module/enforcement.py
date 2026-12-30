"""The database guard: every query and every save is held to the current scope.

``start_enforcement`` hooks SQLAlchemy's ``Session`` class. In ``off`` it only fills
in where a new row goes. Work done on an engine or a connection instead of a
session is not seen.

A statement that was checked by hand, or needs no check, says so with the
execution option ``namespace_checked=True``.
"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from typing import Any

import db_repo_module.models  # noqa: F401  (registers every table)
from authz_module.enforcement import (
    NamespaceDenied,
    check_usable,
    checking,
    configure,
    enforcing,
    looked_up_from,
    not_named,
    not_visible,
    refuse,
)
from authz_module.scope import NamespaceScope, current_scope
from common_module.log.logger import logger
from db_repo_module.copies import USED, look_from
from db_repo_module.database.base import Base
from db_repo_module.models.namespace import Namespace
from db_repo_module.ownership import (
    CHILD_RULES,
    DEFAULT_NAMESPACE,
    INHERITED,
    KEYED_CHILDREN,
    OWNED,
    RECORDS,
)
from sqlalchemy import Column, Table, event, func, inspect, select
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.selectable import Alias, Join, Select, TextualSelect
from sqlalchemy.sql.util import extract_first_column_annotation

CHECKED = {'namespace_checked': True}

_NAMESPACED = OWNED | INHERITED | RECORDS
# Say themselves which namespace they belong to.
_SAY_WHOSE = OWNED | KEYED_CHILDREN | RECORDS
_MODELS = {
    mapper.local_table.name: mapper.class_
    for mapper in Base.registry.mappers
    if mapper.local_table.name in _NAMESPACED
}


class UncheckableStatement(RuntimeError):
    """The guard cannot tell what this statement touches. A bug in the caller:
    use the model, or check it by hand and set ``namespace_checked``."""


def start_enforcement(value: str | None) -> None:
    """Read the setting and install the guard. Called once at start-up.

    Also in ``off``: which of several copies an id means depends on the scope.
    """
    mode = configure(value)
    look_from(looked_up_from)
    # First, as the guard checks what it fills in.
    if not event.contains(Session, 'before_flush', _fill_in_namespace):
        event.listen(Session, 'before_flush', _fill_in_namespace)
    for name, listener in _LISTENERS:
        installed = event.contains(Session, name, listener)
        if checking() and not installed:
            event.listen(Session, name, listener)
        elif not checking() and installed:
            event.remove(Session, name, listener)
    logger.info(f'Namespace enforcement: {mode}')


# --- Queries -----------------------------------------------------------------


def _check_statement(state: ORMExecuteState) -> None:
    # A reload of a row the session already holds is not filtered. Otherwise
    # saving something the caller may not read back would fail after the commit.
    if state.is_column_load or state.execution_options.get('namespace_checked'):
        return
    scope = current_scope()
    if scope is not None and scope.namespace is None:
        return

    statement = state.statement
    if isinstance(statement, (TextClause, TextualSelect)) or not (
        state.is_select or state.is_insert or state.is_update or state.is_delete
    ):
        refuse(UncheckableStatement('Raw SQL is not checked'), 'raw SQL')
        return

    tables = _tables(statement) & _NAMESPACED
    if state.is_insert and statement.table.name in RECORDS:
        # Saying that something happened is never refused.
        tables = tables - {statement.table.name}
    if not tables:
        return
    what = ', '.join(sorted(tables))
    if scope is None:
        refuse(not_named(), what)
        return

    if state.is_select:
        filtered, unfilterable = _read_tables(statement)
    else:
        filtered, unfilterable = set(), _unfilterable_write(state, tables)
    if unfilterable:
        names = ', '.join(sorted(unfilterable))
        refuse(UncheckableStatement(f'Cannot filter {names} by namespace'), names)
    elif state.is_select:
        return _check_select(state, scope, frozenset(filtered))
    else:
        _check_bulk_write(state, scope)


def _check_select(state: ORMExecuteState, scope: NamespaceScope, tables: frozenset):
    narrowed = state.statement.options(*_read_criteria(scope, tables))
    if enforcing():
        state.statement = narrowed
        return None

    # Report: answer as today, and log if the narrowed answer would differ.
    what = ', '.join(sorted(tables))
    used = state.execution_options.get(USED, list)
    answer = state.invoke_statement().freeze()
    try:
        # A savepoint, so that a failure here cannot undo the caller's work.
        with state.session.connection().begin_nested():
            rows = state.invoke_statement(statement=narrowed).all()
        if _comparable(used(answer().all())) != _comparable(used(rows)):
            refuse(not_visible(), what)
    except Exception as exc:
        logger.warning(
            f'namespace_check_failed what={what}: {type(exc).__name__}', exc_info=True
        )
    return answer()


def _comparable(rows) -> Counter:
    """Compares rows in any order, whatever types they hold."""
    return Counter(map(repr, rows))


def _check_bulk_write(state: ORMExecuteState, scope: NamespaceScope) -> None:
    """Leaves out the rows of others, as a query does, and says so in report."""
    statement = state.statement
    model = state.bind_mapper.class_
    table = model.__tablename__
    if state.is_update and _sets(statement, table, _namespace_column(table)):
        refuse(UncheckableStatement(f'Move {table} rows by loading them'), table)
        return

    if _system_only(table):
        refuse(_for_the_system(), table)
        return

    condition = _condition(table, scope)
    if enforcing():
        state.statement = statement.where(condition)
        # SQLAlchemy may first select the same rows, to update loaded objects.
        state.update_execution_options(**CHECKED)
        return

    matching = select(func.count()).select_from(model)
    if statement.whereclause is not None:
        matching = matching.where(statement.whereclause)

    def count(*conditions) -> int:
        return state.session.scalar(
            matching.where(*conditions), execution_options=CHECKED
        )

    try:
        with state.session.connection().begin_nested():
            differs = count() > count(condition)
        if differs:
            refuse(not_visible(), table)
    except Exception as exc:
        logger.warning(
            f'namespace_check_failed what={table}: {type(exc).__name__}', exc_info=True
        )


def _system_only(table: str) -> bool:
    return table in CHILD_RULES and CHILD_RULES[table].system_only


def _for_the_system() -> NamespaceDenied:
    return NamespaceDenied('Only the system may change this', 403)


def _namespace_column(table: str) -> str:
    """The column that decides which namespace a row belongs to."""
    inherited = table in INHERITED - KEYED_CHILDREN
    return CHILD_RULES[table].parent if inherited else 'namespace'


def _sets(statement: Any, table: str, column: str) -> bool:
    values = [*(statement._values or {})]
    values += [key for key, _ in statement._ordered_values or ()]
    # It can be given as the column or as the attribute, which may differ.
    names = {column, _attribute(table, column).key}
    return not names.isdisjoint(getattr(key, 'key', key) for key in values)


@lru_cache(maxsize=1024)
def _read_criteria(scope: NamespaceScope, tables: frozenset) -> tuple:
    return tuple(
        with_loader_criteria(
            _MODELS[table],
            _condition(table, scope),
            propagate_to_loaders=False,
        )
        for table in tables
    )


def _condition(table: str, scope: NamespaceScope):
    """Which rows of ``table`` a narrowed scope may use."""
    model, namespace = _MODELS[table], scope.namespace
    if table in _SAY_WHOSE:
        return model.namespace_id == namespace
    parent = CHILD_RULES[table].parent
    target = _target(model.__table__.c[parent])
    return _attribute(table, parent).in_(_ids_in(target, namespace))


def _ids_in(key: Column, namespace: str) -> Select:
    """Keys of the rows that belong to ``namespace``, following parents upwards.

    On a bare alias, so the condition is not itself given a condition.
    """
    table = key.table.alias()
    ids = select(table.c[key.name])
    if key.table.name in _SAY_WHOSE:
        return ids.where(table.c.namespace == namespace)
    parent = CHILD_RULES[key.table.name].parent
    owner = _target(key.table.c[parent])
    return ids.where(table.c[parent].in_(_ids_in(owner, namespace)))


def _target(foreign_key: Column) -> Column:
    return next(iter(foreign_key.foreign_keys)).column


def _attribute(table: str, column: str):
    mapper = inspect(_MODELS[table])
    return mapper.get_property_by_column(mapper.local_table.c[column]).class_attribute


def _tables(statement: Any) -> set[str]:
    return {
        node.name for node in visitors.iterate(statement) if isinstance(node, Table)
    }


def _unfilterable_write(state: ORMExecuteState, tables: set[str]) -> set[str]:
    """A write is filtered by hand, so only its own model may be involved."""
    if state.is_insert or state.bind_mapper is None:
        return tables
    return tables - {state.bind_mapper.local_table.name}


def _read_tables(statement: Any) -> tuple[set[str], set[str]]:
    """The namespaced tables a query reads: those SQLAlchemy can add a condition
    to, and those it would leave alone without a word.

    It only does so for models that are selected, joined or selected from. Not
    for a bare table, an alias, a model named only in a condition, or a query
    it does not take for an ORM one. Nor safely for a union: SQLAlchemy leaves
    the condition out of its cache key, so the next namespace would be answered
    with this one's SQL.
    """
    filterable = isinstance(statement, Select) and _is_orm(statement)
    filtered, missed = set(), set()
    for query in visitors.iterate(statement):
        if not isinstance(query, Select):
            continue
        named, aliased = _entities(query)
        if not filterable or not _is_orm(query):
            named = set()
        filtered |= named
        missed |= (_from_tables(query) - named) | aliased
    return filtered & _NAMESPACED, missed & _NAMESPACED


def _is_orm(statement: Select) -> bool:
    return statement._propagate_attrs.get('compile_state_plugin') == 'orm'


def _from_tables(query: Select) -> set[str]:
    names, stack = set(), list(query.get_final_froms())
    while stack:
        source = stack.pop()
        if isinstance(source, Join):
            stack += [source.left, source.right]
        elif isinstance(source, Alias):
            stack.append(source.element)
        elif isinstance(source, Table):
            names.add(source.name)
    return names


def _entities(query: Select) -> tuple[set[str], set[str]]:
    """Tables of the models SQLAlchemy filters in a query, and of aliased ones.

    It takes one model from each selected column: the first one named in it.
    """
    found = [_entity(column) for column in query._raw_columns]
    found += [_annotated(source) for source in query._from_obj]
    for target, _, left, _ in query._setup_joins:
        # A join can name a relationship: ``join(Parent.children)``.
        relationship = getattr(target, 'property', None)
        found.append(getattr(relationship, 'entity', None) or _annotated(target))
        found.append(_annotated(left))
    named, aliased = set(), set()
    for entity in found:
        if entity is not None:
            group = aliased if entity.is_aliased_class else named
            group.add(entity.mapper.local_table.name)
    return named, aliased


def _entity(column: Any) -> Any:
    entity = _annotated(column)
    if entity is None:
        entity = extract_first_column_annotation(column, 'parententity')
    return entity


def _annotated(node: Any) -> Any:
    return getattr(node, '_annotations', {}).get('parententity')


# --- Saves -------------------------------------------------------------------


def _fill_in_namespace(session: Session, _context, _instances) -> None:
    """A new row that names no namespace goes to the one worked in, in every mode.
    See ``namespace_of_new_row``."""
    scope = current_scope()
    if scope is None or scope.namespace is None:
        return
    new = [
        row for row in session.new if _table(row) in OWNED and row.namespace_id is None
    ]
    if new and scope.named and not _exists(session, scope.active):
        raise _does_not_exist(scope.active)
    for row in new:
        row.namespace_id = scope.active or DEFAULT_NAMESPACE


def _exists(session: Session, namespace: str) -> bool:
    query = select(Namespace.id).where(Namespace.id == namespace)
    return session.scalar(query, execution_options=CHECKED) is not None


def _does_not_exist(namespace: str) -> NamespaceDenied:
    return NamespaceDenied(f"Namespace '{namespace}' does not exist.", 404)


def _check_flush(session: Session, _context, _instances) -> None:
    # Owned rows first: a child saved with its parent takes the parent's
    # namespace, which may only be filled in here.
    for row in session.new:
        if _table(row) in OWNED:
            _check_new(session, row)
    for row in session.new:
        if _table(row) in INHERITED:
            _check_child(session, row)

    scope = current_scope()
    if scope is not None and scope.namespace is None:
        return
    for row in session.dirty:
        if _table(row) in _NAMESPACED and session.is_modified(row):
            _check_change(session, row)
    for row in session.deleted:
        if _table(row) in _NAMESPACED:
            _check_change(session, row)


def _check_new(session: Session, row: Any) -> None:
    table = _table(row)
    if row.namespace_id is None:
        refuse(not_named(), table)
        return
    # Also for whole-deployment scope, which may write anywhere: without this a
    # wrong name fails as a foreign key, which some routes call "already exists".
    if not _exists(session, row.namespace_id):
        refuse(_does_not_exist(row.namespace_id), table)
        return
    check_usable(row.namespace_id, table)


def _check_change(session: Session, row: Any) -> None:
    table = _table(row)
    if table in RECORDS:
        check_usable(row.namespace_id, table, _id(row))
    elif table in CHILD_RULES:
        _check_child(session, row)
    else:
        # Where it was and where it goes.
        for namespace in _values(session, row, 'namespace_id'):
            check_usable(namespace, table, _id(row))


def _check_child(session: Session, row: Any) -> None:
    table = _table(row)
    rule = CHILD_RULES[table]
    scope = current_scope()
    if scope is None:
        refuse(not_named(), table, _id(row))
        return
    if scope.namespace is None:
        return
    if rule.system_only:
        refuse(_for_the_system(), table, _id(row))
        return
    for namespace in _owners_of(session, row):
        check_usable(namespace, table, _id(row))
    for column, target in rule.also:
        for id in _values(session, row, column):
            _check_one_usable(session, _MODELS[target], id)


def _check_one_usable(session: Session, model: type, id: Any) -> None:
    """A link holds only an id, so any copy of it that can be used will do."""
    pending = _being_added(session, model, 'id', id)
    namespaces = [pending.namespace_id] if pending is not None else []
    namespaces += session.scalars(
        select(model.namespace_id).where(model.id == id), execution_options=CHECKED
    )
    own = current_scope().namespace
    found = own if own in namespaces else next(iter(namespaces), None)
    check_usable(found, model.__tablename__, id)


def _owners(session: Session, row: Any, column: str) -> list[str | None]:
    """The namespaces ``column`` leads to: now, and before if it is changing.

    ``None`` if there is no such parent, which no narrowed scope can use.
    """
    parent = _related(row, column)
    if parent is not None:
        return _owners_of(session, parent)
    key = _target(_MODELS[_table(row)].__table__.c[column])
    return [
        namespace
        for value in _values(session, row, _attribute(_table(row), column).key)
        for namespace in _lookup(session, key, value)
    ]


def _owners_of(session: Session, row: Any) -> list[str | None]:
    table = _table(row)
    if table in OWNED:
        return [row.namespace_id]
    if table in KEYED_CHILDREN:
        parent = _related(row, CHILD_RULES[table].parent)
        if parent is not None:
            return _owners_of(session, parent)
        return _values(session, row, 'namespace_id')
    return _owners(session, row, CHILD_RULES[table].parent)


def _lookup(session: Session, key: Column, value: Any) -> list[str | None]:
    """The namespace of the row whose ``key`` is ``value``."""
    if value is None:
        return [None]
    model = _MODELS[key.table.name]
    attribute = _attribute(key.table.name, key.name).key
    pending = _being_added(session, model, attribute, value)
    if pending is not None:
        return _owners_of(session, pending)
    column = _namespace_column(key.table.name)
    found = session.scalar(
        select(_attribute(key.table.name, column)).where(
            getattr(model, attribute) == value
        ),
        execution_options=CHECKED,
    )
    if key.table.name in _SAY_WHOSE:
        return [found]
    return _lookup(session, _target(key.table.c[column]), found)


def _being_added(session: Session, model: type, attribute: str, value: Any) -> Any:
    """A row saved in this same flush, which the database does not have yet."""
    return next(
        (
            row
            for row in session.new
            if isinstance(row, model) and str(getattr(row, attribute)) == str(value)
        ),
        None,
    )


def _related(row: Any, column: str) -> Any:
    """The parent, if it was set as an object and its id is not known yet."""
    mapper = inspect(row).mapper
    if getattr(row, mapper.get_property_by_column(mapper.local_table.c[column]).key):
        return None
    for relationship in mapper.relationships:
        if column in {c.name for c in relationship.local_columns}:
            return getattr(row, relationship.key)
    return None


def _values(session: Session, row: Any, attribute: str) -> list[Any]:
    """The value now and, if it is changing, the one in the database."""
    current = getattr(row, attribute)
    state = inspect(row)
    if not state.persistent or not state.attrs[attribute].history.has_changes():
        return [current]
    mapper = state.mapper
    before = session.scalar(
        select(getattr(mapper.class_, attribute)).where(
            *(
                column == value
                for column, value in zip(mapper.primary_key, state.identity)
            )
        ),
        execution_options=CHECKED,
    )
    return [before, current]


def _table(row: Any) -> str:
    return inspect(row).mapper.local_table.name


def _id(row: Any) -> Any:
    return inspect(row).identity


_LISTENERS = (
    ('do_orm_execute', _check_statement),
    ('before_flush', _check_flush),
)
