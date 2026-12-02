"""Error-reporting (Sentry) settings, from an app's config.ini or the environment."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from typing import Any, Mapping

logger = logging.getLogger(__name__)

# [sentry] key -> environment variable. The config.ini sections of the
# Wavefront services read the same variables.
_ENV_VARS = {
    'dsn': 'SENTRY_DSN',
    'environment': 'SENTRY_ENVIRONMENT',
    'release': 'SENTRY_RELEASE',
    'sample_rate': 'SENTRY_SAMPLE_RATE',
    'breadcrumb_level': 'SENTRY_BREADCRUMB_LEVEL',
    'max_events_per_minute': 'SENTRY_MAX_EVENTS_PER_MINUTE',
}

_BREADCRUMB_LEVELS = {
    'DEBUG': logging.DEBUG,
    'INFO': logging.INFO,
    'WARNING': logging.WARNING,
    'ERROR': logging.ERROR,
}


def _text(value: Any) -> str | None:
    """A config value as a stripped string; empty or missing becomes None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _sample_rate(value: Any) -> float:
    text = _text(value)
    if text is None:
        return 1.0
    try:
        rate = float(text)
    except ValueError:
        rate = math.nan
    if not math.isfinite(rate) or not 0.0 <= rate <= 1.0:
        logger.warning(
            f'[sentry] sample_rate must be a number from 0 to 1, got {text!r}; using 1.0'
        )
        return 1.0
    return rate


def _flag(name: str, value: Any, default: bool) -> bool:
    text = _text(value)
    if text is None:
        return default
    lowered = text.lower()
    if lowered in ('true', '1', 'yes', 'on'):
        return True
    if lowered in ('false', '0', 'no', 'off'):
        return False
    logger.warning(
        f'[sentry] {name} must be true or false, got {text!r}; using {default}'
    )
    return default


def _breadcrumb_level(value: Any) -> int:
    text = _text(value)
    if text is None:
        return logging.WARNING
    level = _BREADCRUMB_LEVELS.get(text.upper())
    if level is None:
        logger.warning(
            f'[sentry] breadcrumb_level must be one of {", ".join(_BREADCRUMB_LEVELS)}, '
            f'got {text!r}; using WARNING'
        )
        return logging.WARNING
    if level < logging.WARNING:
        logger.warning(
            f'[sentry] breadcrumb_level={text}: INFO and DEBUG logs carry personal '
            'data in places; only lower it where that data may leave the deployment'
        )
    return level


def _max_events_per_minute(value: Any) -> int:
    text = _text(value)
    if text is None:
        return 30
    try:
        count = int(text)
    except ValueError:
        count = 0
    if count < 1:
        logger.warning(
            f'[sentry] max_events_per_minute must be a whole number of at least 1, '
            f'got {text!r}; using 30'
        )
        return 30
    return count


@dataclass(frozen=True)
class ErrorReportingSettings:
    service_name: str
    # Empty or missing disables error reporting: Sentry is never initialised.
    dsn: str | None = None
    environment: str = 'dev'
    release: str | None = None
    sample_rate: float = 1.0
    # INFO logs carry secrets and personal data in places, so breadcrumbs
    # start at WARNING until those logs are cleaned up.
    breadcrumb_level: int = logging.WARNING
    # Report event-loop blocks (from the loop monitor) as Sentry issues. Off
    # switch for that one feature; the rest of error reporting is unaffected.
    report_loop_blocks: bool = True
    # Per-process cap on events per minute (each source is also capped at
    # 5 a minute; see throttle.py). Protects the quota during incidents.
    max_events_per_minute: int = 30

    @classmethod
    def from_config(
        cls,
        config: Mapping[str, Any],
        *,
        default_service_name: str,
    ) -> ErrorReportingSettings:
        """Build from the ``[sentry]`` section. Never raises on bad values."""
        env = config.get('env_config') or {}
        sentry = config.get('sentry') or {}
        return cls(
            service_name=_text(sentry.get('service_name')) or default_service_name,
            dsn=_text(sentry.get('dsn')),
            environment=_text(sentry.get('environment'))
            or _text(env.get('app_env'))
            or 'dev',
            release=_text(sentry.get('release')),
            sample_rate=_sample_rate(sentry.get('sample_rate')),
            breadcrumb_level=_breadcrumb_level(sentry.get('breadcrumb_level')),
            report_loop_blocks=_flag(
                'loop_blocks', sentry.get('loop_blocks'), default=True
            ),
            max_events_per_minute=_max_events_per_minute(
                sentry.get('max_events_per_minute')
            ),
        )

    @classmethod
    def from_env(
        cls,
        *,
        default_service_name: str,
        environ: Mapping[str, str] | None = None,
    ) -> ErrorReportingSettings:
        """Build from ``SENTRY_*`` variables, for services without a config.ini.

        Same variables and defaults as the ``[sentry]`` section; an empty
        ``SENTRY_ENVIRONMENT`` falls back to ``APP_ENV``. Never raises.
        """
        environ = os.environ if environ is None else environ
        return cls.from_config(
            {
                'env_config': {'app_env': environ.get('APP_ENV')},
                'sentry': {key: environ.get(var) for key, var in _ENV_VARS.items()},
            },
            default_service_name=default_service_name,
        )
