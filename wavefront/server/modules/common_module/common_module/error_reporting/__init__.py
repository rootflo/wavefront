"""Sentry error reporting for the Wavefront services.

Errors only: OpenTelemetry stays the only tracer, and each Sentry event is
linked to the active OTel trace id. The core (settings, start-up, scrubbing,
the event cap) is the ``flo_error_reporting`` package, which other repos use
too. This layer adds what only Wavefront has: its package list, the request id
from ``RequestIdMiddleware``, per-request context and event-loop block reports.
Only these two packages import ``sentry_sdk``; services call
``configure_error_reporting`` here and never touch the SDK directly.
"""

from __future__ import annotations

from typing import Any, Sequence

from flo_error_reporting import (
    ErrorReportingSettings,
    bootstrap,
    error_reporting_enabled,
    shutdown_error_reporting,
)
from flo_error_reporting import configure_error_reporting as _configure

from common_module.middleware.request_id_middleware import get_current_request_id

from .context import ErrorReportingContextMiddleware
from .loop_blocks import start_loop_block_reporting
from .loop_blocks import stop_loop_block_reporting
from .workspace import WORKSPACE_PACKAGES


_NO_REQUEST_ID = 'NO-REQUEST-ID'


def _request_id() -> str | None:
    request_id = get_current_request_id()
    if request_id and request_id != _NO_REQUEST_ID:
        return request_id
    return None


def configure_error_reporting(
    settings: ErrorReportingSettings,
    *,
    frameworks: Sequence[str] = (),
    _transport: Any = None,
) -> bool:
    """``flo_error_reporting.configure_error_reporting`` for a Wavefront service.

    Marks the workspace packages in-app and tags events with the request id.
    Never raises; see the core function for the rest.
    """
    return _configure(
        settings,
        frameworks=frameworks,
        in_app_packages=WORKSPACE_PACKAGES,
        request_id=_request_id,
        _transport=_transport,
    )


__all__ = [
    'bootstrap',
    'configure_error_reporting',
    'error_reporting_enabled',
    'ErrorReportingContextMiddleware',
    'ErrorReportingSettings',
    'shutdown_error_reporting',
    'start_loop_block_reporting',
    'stop_loop_block_reporting',
    'WORKSPACE_PACKAGES',
]
