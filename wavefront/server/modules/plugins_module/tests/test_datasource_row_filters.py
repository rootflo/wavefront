"""A restricted caller's $filter must stay inside their row filters."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from authz_module import RowAccess, RowFilter, user_principal
from common_module.common_container import CommonContainer
from datasource import PostgresConfig
from datasource.types import DataSourceType
from dependency_injector import providers
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from plugins_module.controllers import datasource_controller
from plugins_module.plugins_container import PluginsContainer

DATASOURCE_ID = '11111111-1111-1111-1111-111111111111'
ORDERS_URL = f'/v1/datasources/{DATASOURCE_ID}/resources/orders'
PG_CONFIG = PostgresConfig('h', 5432, 'db', 'u', 'p')


@pytest.fixture(scope='module')
def client():
    container = CommonContainer()
    container.wire(modules=[datasource_controller])
    plugins = PluginsContainer()
    plugins.datasource_audit_service.override(
        providers.Object(MagicMock(capture_limit=100))
    )
    plugins.wire(modules=[datasource_controller])
    app = FastAPI()

    @app.middleware('http')
    async def session(request: Request, call_next):
        request.state.principal = user_principal('user', role_id='role')
        return await call_next(request)

    app.include_router(datasource_controller.datasource_router)
    yield TestClient(app)
    plugins.unwire()
    container.unwire()


@pytest.fixture
def plugin():
    access = RowAccess.only((RowFilter('tenant', ('A',)),))
    with (
        patch.object(
            datasource_controller, 'row_access', AsyncMock(return_value=access)
        ),
        patch.object(
            datasource_controller,
            'get_datasource_config',
            AsyncMock(return_value=(DataSourceType.POSTGRES, PG_CONFIG)),
        ),
        patch.object(datasource_controller, 'DatasourcePlugin') as plugin_class,
    ):
        instance = plugin_class.return_value
        instance.fetch_data.return_value = MagicMock(result=[])
        yield instance


def test_filter_that_only_balances_inside_the_wrapper_is_rejected(client, plugin):
    response = client.get(ORDERS_URL, params={'$filter': 'id eq 1) $or (id eq 2'})

    assert response.status_code == 400
    plugin.fetch_data.assert_not_called()


def test_or_filter_is_wrapped_with_the_row_filter(client, plugin):
    response = client.get(ORDERS_URL, params={'$filter': 'id eq 1 $or id eq 2'})

    assert response.status_code == 200
    assert plugin.fetch_data.call_args.kwargs['filter'] == (
        "(id eq 1 $or id eq 2) $and ((tenant eq 'A'))"
    )
