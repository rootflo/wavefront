"""The Celery worker's Sentry wiring: config section, signal order, task privacy."""

from __future__ import annotations

import configparser
import json
import logging
from pathlib import Path

import pytest
from celery import Celery
from celery.signals import (
    worker_process_init,
    worker_process_shutdown,
    worker_shutdown,
)

import celery_worker.signals as signals
from common_module.config_loader import _resolve_env_markers
from common_module.error_reporting import (
    ErrorReportingSettings,
    configure_error_reporting,
)
from common_module.error_reporting import bootstrap

CONFIG_INI = Path(signals.__file__).resolve().parent / 'config.ini'
SENTRY_VARS = (
    'SENTRY_DSN',
    'SENTRY_ENVIRONMENT',
    'SENTRY_RELEASE',
    'SENTRY_SAMPLE_RATE',
    'SENTRY_BREADCRUMB_LEVEL',
    'SENTRY_MAX_EVENTS_PER_MINUTE',
)


def _sentry_section() -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(CONFIG_INI)
    return {key: _resolve_env_markers(value) for key, value in parser.items('sentry')}


def _receivers(signal) -> list:
    """The signal's receivers in dispatch (connection) order."""
    return list(signal._live_receivers(sender=None))


def test_sentry_is_off_without_environment(monkeypatch):
    for name in SENTRY_VARS:
        monkeypatch.delenv(name, raising=False)

    settings = ErrorReportingSettings.from_config(
        {'env_config': {'app_env': 'dev'}, 'sentry': _sentry_section()},
        default_service_name='wavefront-celery-worker',
    )

    assert settings.dsn is None
    assert settings.environment == 'dev'
    assert settings.release is None
    assert settings.sample_rate == 1.0
    assert settings.breadcrumb_level == logging.WARNING
    assert settings.max_events_per_minute == 30


def test_sentry_reads_its_environment(monkeypatch):
    monkeypatch.setenv('SENTRY_DSN', 'https://public@example.invalid/1')
    monkeypatch.setenv('SENTRY_ENVIRONMENT', 'tenant-dev')
    monkeypatch.setenv('SENTRY_RELEASE', 'abc123')

    settings = ErrorReportingSettings.from_config(
        {'env_config': {'app_env': 'dev'}, 'sentry': _sentry_section()},
        default_service_name='wavefront-celery-worker',
    )

    assert settings.dsn == 'https://public@example.invalid/1'
    assert settings.environment == 'tenant-dev'
    assert settings.release == 'abc123'


def test_setup_error_reporting_configures_celery(monkeypatch):
    calls = []
    monkeypatch.setattr(
        'common_module.error_reporting.configure_error_reporting',
        lambda settings, frameworks: calls.append((settings, frameworks)),
    )

    signals.setup_error_reporting()

    ((settings, frameworks),) = calls
    assert frameworks == ('celery',)
    assert settings.service_name == 'wavefront-celery-worker'


def test_error_reporting_starts_after_telemetry_and_before_warmup():
    order = _receivers(worker_process_init)
    telemetry = order.index(signals.setup_telemetry)
    error_reporting = order.index(signals.setup_error_reporting)
    warmup = order.index(signals.warm_guardrails)
    assert telemetry < error_reporting < warmup


@pytest.mark.parametrize('signal', [worker_process_shutdown, worker_shutdown])
def test_error_reporting_flushes_between_loop_and_telemetry_teardown(signal):
    order = _receivers(signal)
    loop = order.index(signals.teardown_event_loop)
    error_reporting = order.index(signals.teardown_error_reporting)
    telemetry = order.index(signals.teardown_telemetry)
    assert loop < error_reporting < telemetry


def test_teardown_error_reporting_is_safe_when_never_started():
    bootstrap._reset_for_tests()
    signals.teardown_error_reporting()


class _CapturingTransport:
    @staticmethod
    def create():
        from sentry_sdk.transport import Transport

        class Capturing(Transport):
            def __init__(self):
                super().__init__()
                self.events = []

            def capture_envelope(self, envelope):
                self.events += [
                    item.payload.json for item in envelope.items if item.type == 'event'
                ]

        return Capturing()


@pytest.fixture
def sentry_transport():
    bootstrap._reset_for_tests()
    transport = _CapturingTransport.create()
    assert configure_error_reporting(
        ErrorReportingSettings(
            service_name='wavefront-celery-worker',
            dsn='https://public@example.invalid/1',
        ),
        frameworks=('celery',),
        _transport=transport,
    )
    yield transport
    bootstrap._reset_for_tests()


def test_failed_task_is_reported_once_without_its_payload(sentry_transport):
    import sentry_sdk

    # Built at run time so the value never appears in a frame's source lines.
    marker = '-'.join(['prompt', 'payload', 'marker'])
    app = Celery('error-reporting-test', broker='memory://')

    @app.task(name='error_reporting_test.fail')
    def fail(payload, *, note):
        raise RuntimeError('task failed')

    result = fail.apply(args=({'prompt': marker},), kwargs={'note': marker})
    sentry_sdk.flush(2)

    assert result.state == 'FAILURE'
    (event,) = sentry_transport.events
    assert event['tags']['celery_task_id'] == result.id
    assert event['extra']['celery-job'] == {
        'task_name': 'error_reporting_test.fail',
        'args': '[Filtered]',
        'kwargs': '[Filtered]',
    }
    assert marker not in json.dumps(event)
