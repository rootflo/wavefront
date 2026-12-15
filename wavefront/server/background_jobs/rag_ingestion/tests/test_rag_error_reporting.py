"""RAG ingestion's Sentry wiring: config section, start-up order, worker errors."""

from __future__ import annotations

import configparser
import logging
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import rag_ingestion.main as main
from common_module.config_loader import _resolve_env_markers
from common_module.error_reporting import (
    ErrorReportingSettings,
    configure_error_reporting,
)
from common_module.error_reporting import bootstrap
from flo_utils.utils.log import logger as flo_utils_logger

CONFIG_INI = Path(main.__file__).resolve().parent / 'config.ini'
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


def test_sentry_is_off_without_environment(monkeypatch):
    for name in SENTRY_VARS:
        monkeypatch.delenv(name, raising=False)

    settings = ErrorReportingSettings.from_config(
        {'env_config': {'app_env': 'dev'}, 'sentry': _sentry_section()},
        default_service_name='rag_ingestion',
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
        default_service_name='rag_ingestion',
    )

    assert settings.dsn == 'https://public@example.invalid/1'
    assert settings.environment == 'tenant-dev'
    assert settings.release == 'abc123'


def _fake_container() -> MagicMock:
    container = MagicMock()
    container.config.return_value = {
        'env_config': {'app_name': 'rag_ingestion', 'app_env': 'dev'},
        'sentry': {'dsn': 'https://public@example.invalid/1'},
        'app_config': {'streaming_batch_size': '10', 'retry_count': '3'},
        'model': {
            'inference_service_url': 'http://inference',
            'text_embedding_batch_size': '16',
            'image_embedding_batch_size': '8',
        },
        'queues': {'rag': 'rag-queue'},
        'kms_encryption': {'key': ''},
    }
    return container


@pytest.mark.parametrize('workers_fail', [False, True])
def test_main_starts_before_the_workers_and_flushes_after(monkeypatch, workers_fail):
    calls = []

    def run_workers(thread_count):
        calls.append('run_workers')
        if workers_fail:
            raise RuntimeError('workers crashed')

    listener = MagicMock()
    listener.run_workers.side_effect = run_workers
    monkeypatch.setattr(main, 'create_container', _fake_container)
    monkeypatch.setattr(main, 'RagStreamListener', MagicMock(return_value=listener))
    monkeypatch.setattr(main, 'KbStorageProcessor', MagicMock())
    monkeypatch.setattr(main, 'IndexStatusPublisher', MagicMock())
    monkeypatch.setattr(
        main,
        'configure_error_reporting',
        lambda settings, **kwargs: calls.append(('configure', settings, kwargs)),
    )
    monkeypatch.setattr(main, 'shutdown_error_reporting', lambda: calls.append('flush'))

    if workers_fail:
        with pytest.raises(RuntimeError):
            main.main()
    else:
        main.main()

    (_, settings, kwargs), *rest = calls
    assert settings.service_name == 'rag_ingestion'
    assert settings.dsn == 'https://public@example.invalid/1'
    assert kwargs == {}  # no framework integration
    assert rest == ['run_workers', 'flush']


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
            service_name='rag_ingestion', dsn='https://public@example.invalid/1'
        ),
        _transport=transport,
    )
    yield transport
    bootstrap._reset_for_tests()


def test_worker_thread_errors_are_capped_per_call_site(sentry_transport):
    """Each call site gets its own cap of 5 a minute.

    The flo_utils logger used to report its own line for every error, so all of
    RAG's error logs shared one cap and one location.
    """
    import sentry_sdk

    def worker():
        for _ in range(6):
            flo_utils_logger.error('first call site failed')
        flo_utils_logger.error('second call site failed')

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    sentry_sdk.flush(2)

    messages = [event['logentry']['message'] for event in sentry_transport.events]
    assert messages.count('first call site failed') == 5
    assert messages.count('second call site failed') == 1
