"""Work that floware starts for itself runs for the whole deployment.

Read from the source, because running the real start-up needs every service.
"""

import ast
from pathlib import Path

import floware

LIFESPAN = Path(floware.__file__).parent / 'app' / 'lifespan.py'


def _nodes(inside_system_scope):
    """The nodes of lifespan.py that are, or are not, inside a system_scope."""

    def is_system_scope(node):
        return isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and getattr(item.context_expr.func, 'id', None) == 'system_scope'
            for item in node.items
        )

    def walk(node, inside):
        inside = inside or is_system_scope(node)
        if inside == inside_system_scope:
            yield node
        for child in ast.iter_child_nodes(node):
            yield from walk(child, inside)

    return list(walk(ast.parse(LIFESPAN.read_text(encoding='utf-8')), False))


def _calls(nodes):
    return [
        node.func.attr
        for node in nodes
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]


def test_every_background_task_starts_in_a_system_scope():
    assert _calls(_nodes(True)).count('create_task') == 3
    assert 'create_task' not in _calls(_nodes(False))


def test_start_up_reads_of_owned_tables_are_in_a_system_scope():
    inside, outside = _calls(_nodes(True)), _calls(_nodes(False))
    for name in ('recover_stale_locks', 'load_from_db'):
        assert name in inside
        assert name not in outside


def test_the_app_never_serves_inside_a_system_scope():
    """A scope held across the yield would be reset in another context."""
    assert not [n for n in _nodes(True) if isinstance(n, ast.Yield)]


def test_the_app_migration_check_reads_owned_tables_in_a_system_scope():
    def calls(nodes):
        return [
            node.func.id
            for node in nodes
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]

    assert 'check_app_migrations' in calls(_nodes(True))
    assert 'check_app_migrations' not in calls(_nodes(False))
