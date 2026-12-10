"""Whether the caller may receive plaintext secrets (``?include_secrets=true``).

The authenticator grants it to internal service callers only (mTLS, or
passthrough outside production); every other caller, and every request the
authenticator never ran for, is refused.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from starlette.requests import HTTPConnection

_STATE_KEY = 'secret_access'


def grant_secret_access(conn: HTTPConnection) -> None:
    setattr(conn.state, _STATE_KEY, True)


def revoke_secret_access(conn: HTTPConnection) -> None:
    setattr(conn.state, _STATE_KEY, False)


def has_secret_access(conn: HTTPConnection) -> bool:
    return bool(getattr(conn.state, _STATE_KEY, False))


def require_secret_access(conn: HTTPConnection) -> None:
    """Raise 403 unless the authenticator granted this caller secret access."""
    if not has_secret_access(conn):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Secrets are only returned to internal services',
        )
