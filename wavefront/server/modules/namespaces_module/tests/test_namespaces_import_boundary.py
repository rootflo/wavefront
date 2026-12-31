"""Agents, chatbots and plugins import this module, so it must not import them
(or any other feature module) back."""

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / 'namespaces_module'
ALLOWED = {'authz_module', 'common_module', 'db_repo_module', 'namespaces_module'}


def _imported_packages(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            yield from (alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module.split('.')[0]


def test_imports_no_other_feature_module():
    offending = [
        f'{path.relative_to(PACKAGE)} imports {package}'
        for path in PACKAGE.rglob('*.py')
        for package in _imported_packages(path)
        if package.endswith('_module') and package not in ALLOWED
    ]
    assert not offending, '\n'.join(offending)
