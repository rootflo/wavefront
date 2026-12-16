"""mTLS identity from the service mesh's ``X-Forwarded-Client-Cert`` header.

The sidecar authenticates the peer and appends it as the last element of the
header. Earlier elements arrived with the request and can say anything, so only
the last one is read. It must carry exactly one SPIFFE URI. Elements are
``;``-separated ``key=value`` pairs, joined by ``,``; a quoted value (a
certificate Subject) may contain both separators.
"""

from __future__ import annotations

from collections.abc import Iterable

XFCC_HEADER = 'X-Forwarded-Client-Cert'

_TRUST_DOMAIN_PREFIX = 'spiffe://cluster.local/ns/'


def spiffe_namespace_prefixes(
    namespaces: Iterable[str] | str | None,
) -> tuple[str, ...]:
    """SPIFFE ID prefixes for callers in ``namespaces``.

    Accepts a sequence or a comma-separated string; blanks are skipped. The
    trailing ``/`` keeps namespace ``api`` from also admitting ``api-evil``.
    """
    if namespaces is None:
        return ()
    if isinstance(namespaces, str):
        namespaces = namespaces.split(',')
    names = [name.strip() for name in namespaces if name and name.strip()]
    return tuple(f'{_TRUST_DOMAIN_PREFIX}{name}/' for name in names)


def _split_unquoted(text: str, sep: str) -> list[str] | None:
    """Split on ``sep`` outside double quotes; None if a quote is left open.

    Quotes inside a quoted value are escaped as ``\\"``.
    """
    parts, start, quoted, escaped = [], 0, False, False
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
        elif quoted and ch == '\\':
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif ch == sep and not quoted:
            parts.append(text[start:i])
            start = i + 1
    if quoted:
        return None
    parts.append(text[start:])
    return parts


def peer_spiffe_id(xfcc: str | None) -> str | None:
    """The SPIFFE ID of the peer the sidecar authenticated, if any.

    None unless the last element names exactly one ``spiffe://`` URI. A bare
    SPIFFE ID is not an XFCC element, and an open quote in a forged element
    (which would swallow the sidecar's separator) fails the whole header.
    """
    elements = _split_unquoted(xfcc or '', ',')
    if not elements:
        return None
    pairs = _split_unquoted(elements[-1], ';') or []
    uris = [
        value.strip().strip('"')
        for key, _, value in (pair.partition('=') for pair in pairs)
        if key.strip().lower() == 'uri'
    ]
    if len(uris) != 1 or not uris[0].startswith('spiffe://'):
        return None
    return uris[0]


def allowed_spiffe_id(xfcc: str | None, prefixes: Iterable[str]) -> str | None:
    """The peer's SPIFFE ID when it starts with one of ``prefixes``, else None.

    Build ``prefixes`` with ``spiffe_namespace_prefixes``. With none configured,
    no peer is allowed.
    """
    spiffe_id = peer_spiffe_id(xfcc)
    prefixes = tuple(prefixes)
    if spiffe_id is None or not prefixes or not spiffe_id.startswith(prefixes):
        return None
    return spiffe_id
