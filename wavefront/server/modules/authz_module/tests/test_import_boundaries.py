"""Keep the auth layering from drifting back.

* ``authz_module`` is the shared, app-neutral layer: it imports no other
  workspace package.
* ``floware.authorization`` (floware's middleware and authenticator) belongs
  to floware; only ``flo_testing`` may reach into it from outside.
* ``user_management_module.authorization`` (session and HMAC lookups, the
  legacy resolver) is floware wiring, not an API for other modules. Modules
  take identity from ``authz_module.principal_of`` and secret checks from
  ``authz_module.authn``. Tests may still patch the resolver.
"""

import ast
from pathlib import Path

import pytest

SERVER_ROOT = Path(__file__).resolve().parents[3]
MEMBER_GROUPS = (
    'apps',
    'modules',
    'misc',
    'packages',
    'plugins',
    'background_jobs',
)
SKIP_DIRS = {'.venv', 'node_modules', '__pycache__', 'build', 'dist'}


def _members() -> list[Path]:
    return sorted(
        member
        for group in MEMBER_GROUPS
        if (SERVER_ROOT / group).is_dir()
        for member in (SERVER_ROOT / group).iterdir()
        if (member / 'pyproject.toml').is_file()
    )


def _workspace_packages() -> set[str]:
    names = set()
    for member in _members():
        for child in member.iterdir():
            if (
                child.is_dir()
                and child.name not in SKIP_DIRS | {'tests'}
                and child.name.isidentifier()
                and any(child.glob('*.py'))
            ):
                names.add(child.name)
    return names


def _python_files(root: Path):
    for path in root.rglob('*.py'):
        if not SKIP_DIRS.intersection(path.relative_to(root).parts):
            yield path


def _imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.append((node.lineno, node.module))
            # ``from pkg import sub`` can name a submodule.
            found.extend(
                (node.lineno, f'{node.module}.{alias.name}') for alias in node.names
            )
    return found


def _under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + '.')


def _all_imports():
    for member in _members():
        for path in _python_files(member):
            rel = path.relative_to(SERVER_ROOT)
            for lineno, module in _imports(path):
                yield rel, lineno, module


@pytest.fixture(scope='module')
def all_imports():
    return list(_all_imports())


def test_authz_module_imports_no_workspace_package():
    package_root = SERVER_ROOT / 'modules' / 'authz_module' / 'authz_module'
    others = _workspace_packages() - {'authz_module'}
    offending = [
        f'{path.relative_to(SERVER_ROOT)}:{lineno} imports {module}'
        for path in _python_files(package_root)
        for lineno, module in _imports(path)
        if module.split('.')[0] in others
    ]
    assert not offending, '\n'.join(offending)


def test_floware_authorization_stays_in_floware(all_imports):
    allowed = (Path('apps/floware'), Path('packages/flo_testing'))
    offending = [
        f'{rel}:{lineno} imports {module}'
        for rel, lineno, module in all_imports
        if _under(module, 'floware.authorization')
        and not any(rel.is_relative_to(root) for root in allowed)
    ]
    assert not offending, '\n'.join(offending)


def test_user_management_authorization_is_not_a_module_api(all_imports):
    allowed = (
        Path('modules/user_management_module'),
        Path('apps/floware'),
        Path('packages/flo_testing'),
    )
    offending = [
        f'{rel}:{lineno} imports {module}'
        for rel, lineno, module in all_imports
        if _under(module, 'user_management_module.authorization')
        and 'tests' not in rel.parts
        and not any(rel.is_relative_to(root) for root in allowed)
    ]
    assert not offending, '\n'.join(offending)
