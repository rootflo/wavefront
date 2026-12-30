import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import Mock, patch

import flo_lib.http as httpx
import pytest
from fastapi import FastAPI, HTTPException
from common_module.response_formatter import ResponseFormatter
from api_services_module.core.router import ProxyRouter
from api_services_module.core.proxy import ApiProxy
from api_services_module.config.registry import ServiceRegistry
from api_services_module.models.service import (
    ServiceDefinition,
    AuthConfig,
    ApiConfig,
    AuthType,
    HttpMethod,
)
from api_services_module.pipeline.stages import RequestSenderStage

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def test_service_deletion_cleanup():
    logger.info('Starting test_service_deletion_cleanup')

    # Setup
    api_services_manager = AsyncMock()
    api_services_manager.get_api_service.return_value = SimpleNamespace(
        id='test-service', namespace_id=None, is_original=True
    )
    service_registry = ServiceRegistry(api_services_manager)
    response_formatter = ResponseFormatter()

    # Create a dummy service definition
    service_def = ServiceDefinition(
        id='test-service',
        base_url='http://test.com',
        auth=AuthConfig(id='test-auth', type=AuthType.BEARER, token='token'),
        apis=[
            ApiConfig(
                id='test-api', path='/test', backend_path='/test', method=HttpMethod.GET
            )
        ],
    )

    # Register service manually
    service_registry.register_service(service_def)

    api_change_publisher = Mock()
    api_proxy = ApiProxy(service_registry, api_services_manager, api_change_publisher)

    # Initialize Proxy and Router
    proxy_router = ProxyRouter(
        api_proxy, service_registry, response_formatter, api_services_manager
    )
    app = FastAPI()
    proxy_router.set_app(app)

    # Force route setup
    proxy_router._setup_dynamic_api_routes()

    # Verify initial state
    logger.info('Verifying initial state...')
    assert (
        service_registry.get_service('test-service') is not None
    ), 'Service not in registry'
    # A real call signs in, and caches a pipeline
    send = AsyncMock(return_value=httpx.Response(200, json={}))
    with patch.object(RequestSenderStage, '_send_with_retry', send):
        await proxy_router.proxy.process_request('test-service', 'test-api')
    sent = send.await_args.args[0]['headers']
    assert sent['Authorization'] == 'Bearer token'
    assert (
        proxy_router.proxy.pipeline_cache.get_pipeline('test-service', 'test-api')
        is not None
    ), 'Pipeline not cached'

    # Verify routes exist
    route_names = [r.name for r in proxy_router.router.routes]
    assert 'proxy_test-service_test-api_v1' in route_names, 'Route not found in router'

    app_route_names = [r.name for r in app.router.routes]
    assert (
        'proxy_test-service_test-api_v1_app' in app_route_names
    ), 'Route not found in app'

    logger.info('Initial state verified.')

    # --- ACTION: Delete Service ---
    logger.info('Deleting service...')
    await proxy_router.proxy.delete_api_services('test-service')
    # Also remove routes (this is what the endpoint does)
    proxy_router.remove_service_routes('test-service')

    # --- VERIFICATION ---
    logger.info('Verifying cleanup...')

    failures = []

    # 1. Registry
    service = service_registry.get_service('test-service')
    if service:
        failures.append('FAIL: Service still in registry')
    else:
        logger.info('PASS: Service removed from registry')

    # 2. Calls
    api_services_manager.get_api_service_copies.return_value = []
    with pytest.raises(HTTPException) as gone:
        await proxy_router.proxy.process_request('test-service', 'test-api')
    if gone.value.status_code != 404:
        failures.append('FAIL: Service can still be called')
    else:
        logger.info('PASS: Service can no longer be called')

    # 3. Pipeline Cache
    pipeline = proxy_router.proxy.pipeline_cache.get_pipeline(
        'test-service', 'test-api'
    )
    if pipeline:
        failures.append('FAIL: Pipeline still cached')
    else:
        logger.info('PASS: Pipeline invalidated')

    # 4. Routes
    route_names = [r.name for r in proxy_router.router.routes]
    if 'proxy_test-service_test-api_v1' in route_names:
        failures.append('FAIL: Route still exists in router')
    else:
        logger.info('PASS: Route removed from router')

    app_route_names = [r.name for r in app.router.routes]
    if 'proxy_test-service_test-api_v1_app' in app_route_names:
        failures.append('FAIL: Route still exists in app')
    else:
        logger.info('PASS: Route removed from app')

    assert not failures, '\n'.join(failures)
    logger.info('All checks passed!')


if __name__ == '__main__':
    asyncio.run(test_service_deletion_cleanup())
