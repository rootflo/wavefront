"""HMAC request signatures: ``hex(HMAC-SHA256(secret, f'{nonce}:{timestamp}'))``."""

from __future__ import annotations

import hashlib
import hmac
import time

#: How far a signed timestamp may be from now, either way, to stop replays.
HMAC_TIMESTAMP_WINDOW_SECONDS = 300


def hmac_signature(secret: str, nonce: str, timestamp: str) -> str:
    return hmac.new(
        secret.encode('utf-8'),
        f'{nonce}:{timestamp}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def hmac_signature_matches(
    signature: str, secret: str, nonce: str, timestamp: str
) -> bool:
    """Whether ``signature`` signs ``nonce:timestamp`` with ``secret``, compared in
    constant time."""
    return hmac.compare_digest(signature, hmac_signature(secret, nonce, timestamp))


def hmac_timestamp_is_fresh(
    timestamp: str,
    *,
    now: float | None = None,
    window_seconds: int = HMAC_TIMESTAMP_WINDOW_SECONDS,
) -> bool:
    """Whether ``timestamp`` (unix seconds) is within the window of now.

    Raises ``ValueError`` when it is not an integer, so callers can tell a
    malformed timestamp from a stale one.
    """
    current = int(time.time() if now is None else now)
    return abs(current - int(timestamp)) <= window_seconds
