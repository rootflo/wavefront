"""Tells floware which namespace a voice agent's tool calls are for.

An API tool can point at floware itself, at a function for example. Those calls
carry the agent's namespace; calls to any other address must not. ApiToolWrapper
sets the header, after everything the tool's author can write.
"""

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

_DEFAULT_PORTS = {'http': 80, 'https': 443}


def _origin(url: Any) -> Optional[Tuple[str, str, Optional[int]]]:
    """Scheme, host and port. A prefix check would let http://floware match
    http://floware-other."""
    try:
        parts = urlsplit(str(url or ''))
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or _DEFAULT_PORTS.get(parts.scheme)


def with_floware_namespace(
    tools: List[Dict[str, Any]], namespace: Optional[str], floware_base_url: str
) -> List[Dict[str, Any]]:
    """The tools, each API tool with the namespace to send, or None for no header.

    ``namespace`` is None for an agent cached without one. The given tools are
    not changed.
    """
    floware = _origin(floware_base_url)
    return [
        {
            **tool,
            'floware_namespace': namespace if _calls(tool, floware) else None,
        }
        if tool.get('tool_type') == 'api'
        else tool
        for tool in tools
    ]


def _calls(
    tool: Dict[str, Any], floware: Optional[Tuple[str, str, Optional[int]]]
) -> bool:
    config = tool.get('config') or {}
    overrides = (tool.get('association') or {}).get('config_overrides') or {}
    # The agent's override replaces the tool's own url.
    origin = _origin(overrides.get('url', config.get('url')))
    return origin is not None and origin == floware
