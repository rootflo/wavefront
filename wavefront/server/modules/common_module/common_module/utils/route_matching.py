"""Matching request paths against route patterns with ``{param}`` placeholders.

Used by the auth middleware's route lists and by payload-encryption rules.
"""

import re
from collections.abc import Sequence


def matches_dynamic_route(path: str, route_pattern: str) -> bool:
    """
    Check if a path matches a dynamic route pattern.

    Args:
        path: The actual request path (e.g., '/floware/v1/workflow-runs/123')
        route_pattern: The route pattern with placeholders (e.g., '/floware/v1/workflow-runs/{workflow_run_id}')

    Returns:
        bool: True if the path matches the pattern, False otherwise
    """
    # Convert route pattern to regex
    # First replace {param} with a placeholder, then escape, then replace placeholder
    regex_pattern = route_pattern
    # Replace {param} with a temporary placeholder
    regex_pattern = re.sub(r'\{[^}]+\}', 'PLACEHOLDER', regex_pattern)
    # Escape the pattern
    regex_pattern = re.escape(regex_pattern)
    # Replace the placeholder with the actual regex pattern
    regex_pattern = regex_pattern.replace('PLACEHOLDER', r'[^/]+')
    regex_pattern = f'^{regex_pattern}$'

    return bool(re.match(regex_pattern, path))


def matches_any_route(path: str, route_patterns: Sequence[str]) -> bool:
    """Check if a path matches any route in the list (supports {param} placeholders)."""
    return any(
        path == pattern if '{' not in pattern else matches_dynamic_route(path, pattern)
        for pattern in route_patterns
    )
