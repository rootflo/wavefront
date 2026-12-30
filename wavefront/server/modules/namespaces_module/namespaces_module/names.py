"""What a namespace may be called.

Checked only when a namespace is created or renamed. Names that already exist are never
checked again, so a deployment with an odd one keeps working.
"""

import re

from authz_module.scope import current_scope
from db_repo_module.ownership import DEFAULT_NAMESPACE
from namespaces_module.errors import InvalidNamespaceNameError

MAX_NAME_LENGTH = 63

# Same characters as agent and workflow names: a namespace is a segment of URL
# paths and of storage keys such as agents/{namespace}/{name}/{version}.yaml.
# Anchored with \Z, not $: Python's $ also matches just before a trailing newline.
NAME_PATTERN = re.compile(rf'[a-zA-Z0-9][a-zA-Z0-9_-]{{0,{MAX_NAME_LENGTH - 1}}}\Z')


def validate_new_namespace_name(name: str) -> None:
    """Raise InvalidNamespaceNameError unless a new namespace may use this name."""
    if not NAME_PATTERN.match(name):
        raise InvalidNamespaceNameError(
            f'Invalid namespace name {name!r}. It must start with a letter or '
            'number, contain only letters, numbers, hyphens and underscores, '
            f'and be at most {MAX_NAME_LENGTH} characters long.'
        )


def namespace_for_new(named: str | None) -> str:
    """Where a new agent, workflow or chatbot goes: what the request names, else
    the namespace the caller is working in, else ``default``."""
    if named is not None:
        return named
    scope = current_scope()
    return (scope and scope.active) or DEFAULT_NAMESPACE
