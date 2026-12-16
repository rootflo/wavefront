"""flo_error_reporting on its own, as repos outside Wavefront use it.

The full behaviour (scrubbing, the event cap, framework integrations) is tested
through common_module.error_reporting in modules/common_module/tests.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import sentry_sdk

from flo_error_reporting import (
    ErrorReportingSettings,
    configure_error_reporting,
    shutdown_error_reporting,
)
from flo_error_reporting import bootstrap, scrubbing

PACKAGE = Path(__file__).resolve().parents[1] / 'flo_error_reporting'
DSN = 'https://public@example.invalid/1'

log = logging.getLogger('standalone_service.worker')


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
def start():
    bootstrap._reset_for_tests()

    def start(**kwargs):
        transport = _CapturingTransport.create()
        assert configure_error_reporting(
            ErrorReportingSettings(service_name='standalone', dsn=DSN),
            _transport=transport,
            **kwargs,
        )
        return transport

    yield start
    bootstrap._reset_for_tests()


def _only_event(transport) -> dict:
    sentry_sdk.flush(2)
    (event,) = transport.events
    return event


def test_package_never_imports_common_module():
    # Other repos install this package without the Wavefront modules.
    imports = re.compile(r'^\s*(from|import)\s+common_module\b', re.MULTILINE)
    for path in PACKAGE.glob('*.py'):
        assert not imports.search(path.read_text()), path.name


def test_from_env_without_variables_is_off():
    settings = ErrorReportingSettings.from_env(
        default_service_name='standalone', environ={}
    )

    assert settings.dsn is None
    assert settings.service_name == 'standalone'
    assert settings.environment == 'dev'
    assert settings.release is None
    assert settings.sample_rate == 1.0
    assert settings.breadcrumb_level == logging.WARNING
    assert settings.max_events_per_minute == 30


def test_from_env_reads_the_sentry_variables():
    settings = ErrorReportingSettings.from_env(
        default_service_name='standalone',
        environ={
            'SENTRY_DSN': DSN,
            'SENTRY_ENVIRONMENT': 'tenant-dev',
            'SENTRY_RELEASE': 'abc123',
            'SENTRY_SAMPLE_RATE': '0.5',
            'SENTRY_BREADCRUMB_LEVEL': 'ERROR',
            'SENTRY_MAX_EVENTS_PER_MINUTE': '10',
            'APP_ENV': 'qa',
        },
    )

    assert settings.dsn == DSN
    assert settings.environment == 'tenant-dev'
    assert settings.release == 'abc123'
    assert settings.sample_rate == 0.5
    assert settings.breadcrumb_level == logging.ERROR
    assert settings.max_events_per_minute == 10


def test_from_env_environment_falls_back_to_app_env():
    settings = ErrorReportingSettings.from_env(
        default_service_name='standalone', environ={'APP_ENV': 'qa'}
    )

    assert settings.environment == 'qa'


def test_from_env_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv('SENTRY_DSN', DSN)

    settings = ErrorReportingSettings.from_env(default_service_name='standalone')

    assert settings.dsn == DSN


def test_marks_the_given_packages_in_app(start):
    start(in_app_packages=['standalone_service'])

    assert sentry_sdk.get_client().options['in_app_include'] == ['standalone_service']


def test_events_have_no_request_id_without_a_provider(start):
    transport = start()

    log.error('worker failed')

    assert 'request_id' not in _only_event(transport)['tags']


def test_request_id_comes_from_the_provider(start):
    transport = start(request_id=lambda: 'be-abcd1234')

    log.error('worker failed')

    assert _only_event(transport)['tags']['request_id'] == 'be-abcd1234'


def test_events_are_sent_without_opentelemetry(start, monkeypatch):
    # As in a service that does not install OTel: the import fallback.
    monkeypatch.setattr(scrubbing, 'otel_trace', None)
    transport = start()

    log.error('worker failed')

    event = _only_event(transport)
    assert event['logentry']['message'] == 'worker failed'
    assert 'otel.trace_id' not in event['tags']


def test_shutdown_is_safe_when_never_started():
    bootstrap._reset_for_tests()
    shutdown_error_reporting()
