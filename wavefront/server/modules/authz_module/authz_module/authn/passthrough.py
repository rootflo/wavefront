"""The shared passthrough secret services present to each other off the mesh."""

from __future__ import annotations

import hmac

PASSTHROUGH_HEADER = 'X-Passthrough'


def passthrough_matches(presented: str | None, configured: str | None) -> bool:
    """Whether ``presented`` is the configured passthrough secret.

    False when either is missing: an unconfigured secret admits no one. The
    comparison takes the same time however much of the secret was guessed.
    """
    if not presented or not configured:
        return False
    return hmac.compare_digest(presented.encode(), configured.encode())
