"""Moved to ``authz_module.authn``; kept so existing imports keep working."""

from authz_module.authn.secret_access import require_secret_access

__all__ = ['require_secret_access']
