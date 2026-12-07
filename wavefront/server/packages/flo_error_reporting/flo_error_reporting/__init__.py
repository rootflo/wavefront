"""Sentry error reporting, shared by the Python services.

Errors only: where a service has OpenTelemetry, it stays the only tracer, and
each Sentry event is linked to the active OTel trace id. Every event is
scrubbed before it leaves the process and capped in volume.

Services call ``configure_error_reporting`` with their settings and never
touch ``sentry_sdk`` directly. Wavefront services go through
``common_module.error_reporting``, which adds their request id and package
list; other repos use this package directly.
"""

from .bootstrap import FRAMEWORKS
from .bootstrap import configure_error_reporting
from .bootstrap import error_reporting_enabled
from .bootstrap import shutdown_error_reporting
from .settings import ErrorReportingSettings

__all__ = [
    'FRAMEWORKS',
    'configure_error_reporting',
    'error_reporting_enabled',
    'ErrorReportingSettings',
    'shutdown_error_reporting',
]
