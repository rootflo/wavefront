"""The bearer token of an ``Authorization`` header."""

from __future__ import annotations

from collections.abc import Mapping


def bearer_token(headers: Mapping[str, str]) -> str | None:
    """The token of ``Authorization: Bearer <token>``, or None.

    Only the ``Bearer`` scheme counts; anything else is no token at all.
    """
    authorization = headers.get('Authorization')
    if not authorization or not authorization.startswith('Bearer '):
        return None
    return authorization.split(' ')[1] or None
