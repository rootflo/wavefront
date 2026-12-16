# flo-error-reporting

Sentry error reporting for flo services: errors only, scrubbed before they
leave the process, and capped in volume. It depends only on `sentry-sdk`.
OpenTelemetry is optional: when a service has it, events carry the OTel trace id.

Wavefront services use it through `common_module.error_reporting`, which adds
their request id, package list, request context and event-loop block reports.
Other repos use it directly:

```python
from flo_error_reporting import (
    ErrorReportingSettings,
    configure_error_reporting,
    shutdown_error_reporting,
)

configure_error_reporting(
    ErrorReportingSettings.from_env(default_service_name='my-service'),
    in_app_packages=['my_service'],
)
...
shutdown_error_reporting()  # at exit: sends pending events, waits up to 2s
```

It is off while `SENTRY_DSN` is empty. Other variables: `SENTRY_ENVIRONMENT`
(falls back to `APP_ENV`), `SENTRY_RELEASE`, `SENTRY_SAMPLE_RATE`,
`SENTRY_BREADCRUMB_LEVEL` (keep `WARNING`) and `SENTRY_MAX_EVENTS_PER_MINUTE`.

Other repos pin it to a wavefront commit that is on `develop`:

```toml
flo-error-reporting = { git = "https://github.com/rootflo/wavefront", rev = "<sha>", subdirectory = "wavefront/server/packages/flo_error_reporting" }
```
