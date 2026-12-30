"""An id alone can match a row in several namespaces.

The repository chooses the right one. A query that is written by hand has to say
whose it means, so this reads every query in the server.
"""

import ast
import re
from pathlib import Path

import db_repo_module.models  # noqa: F401 - fills Base with every model
from db_repo_module.database.base import Base
from db_repo_module.ownership import CHILD_RULES, COPYABLE, KEYED_CHILDREN

SERVER = Path(__file__).parents[3]
SKIPPED = {'tests', 'alembic', 'app_migrations', '.venv', 'node_modules', 'flo_testing'}

# The columns that hold an id which can be there more than once, by model.
COLUMNS = {
    model.__name__: {'id'}
    if model.__tablename__ in COPYABLE
    else {CHILD_RULES[model.__tablename__].parent}
    for model in (mapper.class_ for mapper in Base.registry.mappers)
    if model.__tablename__ in COPYABLE | KEYED_CHILDREN
}
TABLES = '|'.join(sorted(COPYABLE | KEYED_CHILDREN))
RAW_SQL = re.compile(rf'\b(from|join|update|into)\s+"?({TABLES})\b', re.IGNORECASE)
# What says whose a row is. Reading its namespace is not enough: it may be another's.
SAYS_WHOSE = re.compile(
    r'namespace(_id)?"? *(=|<>|!=|in\b|\.in_|\.not_in|\.is_)|leads_to|is_original',
    re.IGNORECASE,
)

# Queries that are right without it, as `file: function`, and why.
FINE = {
    'apps/floware/floware/namespace_move/caches.py: _voice_agent': (
        'Clears the cached numbers of every copy'
    ),
}


def sources():
    for folder in ('apps', 'background_jobs', 'modules', 'packages', 'scripts'):
        for file in sorted((SERVER / folder).rglob('*.py')):
            if not SKIPPED.intersection(file.relative_to(SERVER).parts):
                yield file


def compares_an_id(node):
    """``Agent.id == …`` or ``AgentVersion.agent_id.in_(…)``."""
    if isinstance(node, ast.Compare):
        sides = [node.left, *node.comparators]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        sides = [node.func.value] if node.func.attr in ('in_', 'is_', 'any_') else []
    else:
        return False
    return any(
        isinstance(side, ast.Attribute)
        and isinstance(side.value, ast.Name)
        and side.attr in COLUMNS.get(side.value.id, ())
        for side in sides
    )


def is_raw_sql(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and RAW_SQL.search(node.value) is not None
        and re.search(r'\bid\b|_id\b', node.value) is not None
    )


def lookups_by_id_alone(tree):
    """The name of each function with one, and its line."""

    def visit(node, function, statement):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.stmt):
            # Of a block only its head, or a namespace anywhere in it would do.
            blocks = ('body', 'orelse', 'finalbody', 'handlers')
            statement = ' '.join(
                ast.unparse(part)
                for name, value in ast.iter_fields(node)
                if name not in blocks
                for part in (value if isinstance(value, list) else [value])
                if isinstance(part, ast.AST)
            )
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                return  # a docstring
        if (compares_an_id(node) or is_raw_sql(node)) and not SAYS_WHOSE.search(
            statement
        ):
            yield function, node.lineno
        for child in ast.iter_child_nodes(node):
            yield from visit(child, function, statement)

    yield from visit(tree, '', '')


def test_the_check_finds_one():
    found = lookups_by_id_alone(
        ast.parse(
            'def one():\n'
            '    """Reads from agents by id."""\n'
            '    return select(Agent).where(Agent.id == id)\n'
            'def two():\n'
            '    return select(AgentVersion).where(\n'
            '        AgentVersion.agent_id.in_(ids), AgentVersion.namespace_id == ns)\n'
            'def three():\n'
            "    return text('SELECT name FROM datasource WHERE id = :id')\n"
            'def four():\n'
            '    return select(EmailConnection).where(EmailConnection.id == id)\n'
            'def five():\n'
            '    return select(Agent.namespace_id).where(Agent.id == id)\n'
        )
    )
    assert list(found) == [('one', 3), ('three', 8), ('five', 12)]


def test_every_query_says_whose_row_it_means():
    """Compare ``namespace_id`` too, or say in ``FINE`` why the query is right."""
    found = {
        f'{file.relative_to(SERVER)}: {function}'
        for file in sources()
        for function, _ in lookups_by_id_alone(ast.parse(file.read_text()))
    }
    assert sorted(found - FINE.keys()) == []
    # What is no longer there should not stay in the list.
    assert sorted(FINE.keys() - found) == []
