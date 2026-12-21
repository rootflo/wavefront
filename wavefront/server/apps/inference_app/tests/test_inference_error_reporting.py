"""The inference app's Sentry wiring: config section, start-up, request context."""

from __future__ import annotations

import base64
import configparser
import json
import logging
from pathlib import Path

import pytest
from dependency_injector import providers
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common_module.config_loader import _resolve_env_markers
from common_module.error_reporting import (
    ErrorReportingContextMiddleware,
    ErrorReportingSettings,
    configure_error_reporting,
)
from common_module.error_reporting import bootstrap
from common_module.middleware.request_id_middleware import RequestIdMiddleware
from inference_app.middleware.rate_limiter import SlidingWindowRateLimiter
from inference_app.middleware.setup import add_middlewares

APP = Path(__file__).resolve().parents[1] / 'inference_app'
SINGLE_URL = '/inference/v1/query/embeddings'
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
    parser.read(APP / 'config.ini')
    return {key: _resolve_env_markers(value) for key, value in parser.items('sentry')}


def test_sentry_is_off_without_environment(monkeypatch):
    for name in SENTRY_VARS:
        monkeypatch.delenv(name, raising=False)

    settings = ErrorReportingSettings.from_config(
        {'env_config': {'app_env': 'dev'}, 'sentry': _sentry_section()},
        default_service_name='inference_app',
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
        default_service_name='inference_app',
    )

    assert settings.dsn == 'https://public@example.invalid/1'
    assert settings.environment == 'tenant-dev'
    assert settings.release == 'abc123'


def test_server_starts_error_reporting_with_fastapi_before_building_the_app():
    source = (APP / 'server.py').read_text()
    configure = source.index('configure_error_reporting(')
    assert "frameworks=('fastapi',)" in source[configure:]
    assert configure < source.index('app = FastAPI(')


def test_context_middleware_runs_inside_request_id():
    app = FastAPI()
    add_middlewares(app, allowed_origins=('http://x',), environment='dev')
    # app.user_middleware is outermost first.
    order = [middleware.cls for middleware in app.user_middleware]
    assert order.index(RequestIdMiddleware) < order.index(
        ErrorReportingContextMiddleware
    )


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
            service_name='inference_app', dsn='https://public@example.invalid/1'
        ),
        frameworks=('fastapi',),
        _transport=transport,
    )
    yield transport
    bootstrap._reset_for_tests()


class _BrokenEmbedding:
    def query_embed(self, image_content, models=None):
        raise RuntimeError('embedding model crashed')


def test_unhandled_error_is_reported_once_with_its_request_id(sentry_transport):
    import sentry_sdk

    from inference_app import server

    # Built at run time so the value never appears in a frame's source lines.
    image = '-'.join(['image', 'bytes', 'marker']).encode()
    container = server.application_container
    with (
        container.image_embedding.override(providers.Object(_BrokenEmbedding())),
        container.rate_limiter.override(providers.Object(SlidingWindowRateLimiter([]))),
    ):
        client = TestClient(server.app, raise_server_exceptions=False)
        response = client.post(
            SINGLE_URL,
            json={'image_data': base64.b64encode(image).decode()},
            # A 500 from the global handler carries no request-id header, so
            # send a valid one and expect it back as the tag.
            headers={'X-Flo-Request-ID': 'fe-abcd1234'},
        )
    sentry_sdk.flush(2)

    assert response.status_code == 500
    (event,) = sentry_transport.events
    assert event['tags']['request_id'] == 'fe-abcd1234'
    assert 'embedding model crashed' in json.dumps(event)
    assert image.decode() not in json.dumps(event)
    assert base64.b64encode(image).decode() not in json.dumps(event)
