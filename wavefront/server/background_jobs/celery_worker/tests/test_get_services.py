"""get_services caching and required config guards."""

from unittest.mock import MagicMock, patch

import pytest

import celery_worker.services as services


@pytest.fixture(autouse=True)
def _clear_services_singleton():
    previous = services._services, services._result_cache
    services._services = None
    services._result_cache = None
    yield
    services._services, services._result_cache = previous


def test_get_services_returns_cached_singleton():
    sentinel = MagicMock(name='WorkerServices')
    services._services = sentinel
    assert services.get_services() is sentinel


def test_get_services_requires_application_bucket():
    config = {
        'database': {
            'username': 'u',
            'password': 'p',
            'host': 'localhost',
            'port': '5432',
            'db_name': 'floware',
            'pool_size': 1,
            'max_overflow': 0,
            'pool_timeout': 1,
            'pool_recycle': 1,
        },
        'env_config': {
            'base_url': 'http://localhost:8001',
            'passthrough_secret': '',
            'app_env': 'dev',
        },
        'celery': {'broker_url': 'redis://localhost:6379/0'},
        'storage': {'application_bucket': '', 'account_url': ''},
        'cloud': {
            'platform': 'aws',
            'region': '',
            'project_id': '',
        },
        'hermes': {'url': ''},
    }

    with (
        patch.object(services, 'CONFIG', config),
        pytest.raises(ValueError, match='APPLICATION_BUCKET'),
    ):
        services.get_services()

    assert services._services is None


def test_worker_reads_llm_configs_from_floware_and_holds_no_cipher():
    from common_module.security.secret_cipher import UnavailableSecretCipher
    from llm_inference_config_module.clients.floware_llm_config_client import (
        FlowareLlmConfigClient,
    )

    container = services.ApplicationContainer()
    container.config.from_dict(
        {
            'env_config': {
                'base_url': 'http://floware:8001',
                'passthrough_secret': 'shh',
                'app_env': 'dev',
            }
        }
    )

    client = container.llm_config_client()
    assert isinstance(client, FlowareLlmConfigClient)
    assert client.base_url == 'http://floware:8001'
    assert client.passthrough_secret == 'shh'
    assert client.app_env == 'dev'
    assert isinstance(container.plugins.secret_cipher(), UnavailableSecretCipher)
    assert isinstance(container.api_services.secret_cipher(), UnavailableSecretCipher)


def test_get_result_cache_builds_one_cache_per_process():
    with patch.object(services, 'build_result_cache') as build:
        first = services.get_result_cache()
        second = services.get_result_cache()

    assert first is second is build.return_value
    build.assert_called_once_with()


def test_build_result_cache_uses_the_full_redis_settings():
    config = {
        'env_config': {'app_name': 'floware'},
        'redis': {
            'host': 'redis.internal',
            'port': '6380',
            'protocol': 'redis',
            'password': '',
            'db': '2',
            'pool_size': '5',
            'pool_timeout': '2',
            'socket_timeout': '7',
            'connection_timeout': '9',
            'max_retries': '4',
            'initial_backoff': '2',
            'max_backoff': '20',
            'async_pool_size': '3',
            'async_command_timeout': '1.5',
        },
    }

    with (
        patch.object(services, 'CONFIG', config),
        patch.object(services.CacheManager, '__init__', return_value=None) as init,
    ):
        services.build_result_cache()

    kwargs = init.call_args.kwargs
    assert kwargs['namespace'] == 'floware'
    settings = kwargs['settings']
    assert settings.host == 'redis.internal'
    assert settings.db == '2'
    assert settings.socket_timeout == '7'
    assert settings.connection_timeout == '9'
    assert settings.max_retries == '4'


def test_build_result_cache_retries_then_raises():
    container = MagicMock()
    container.return_value.cache_manager.side_effect = RuntimeError('ping failed')

    with (
        patch.object(services, 'DatabaseModuleContainer', container),
        patch.object(services.time, 'sleep') as sleep,
        pytest.raises(RuntimeError, match='ping failed'),
    ):
        services.build_result_cache(attempts=3, initial_backoff=1.0)

    assert container.return_value.cache_manager.call_count == 3
    assert [c.args[0] for c in sleep.call_args_list] == [1.0, 2.0]


def test_build_result_cache_returns_after_a_retry():
    container = MagicMock()
    cache = MagicMock()
    container.return_value.cache_manager.side_effect = [RuntimeError('ping'), cache]

    with (
        patch.object(services, 'DatabaseModuleContainer', container),
        patch.object(services.time, 'sleep'),
    ):
        assert services.build_result_cache() is cache


def test_get_services_shuts_down_resources_when_setup_fails():
    container = MagicMock()
    container.agents.agent_inference_service.side_effect = RuntimeError('bad config')

    with (
        patch.object(services, 'CONFIG', {'storage': {'application_bucket': 'b'}}),
        patch.object(services, 'get_result_cache'),
        patch.object(services, 'ApplicationContainer', return_value=container),
        pytest.raises(RuntimeError, match='bad config'),
    ):
        services.get_services()

    container.init_resources.assert_called_once_with()
    container.shutdown_resources.assert_called_once_with()
    assert services._services is None
