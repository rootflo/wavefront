"""Dynamic-query execute caching, and export failures giving the slot back."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from authz_module import user_principal
from starlette.requests import Request
from user_management_module.authorization import legacy_resolver
from user_management_module.utils import user_utils
from datasource import PostgresConfig
from datasource.executor import DatasourceBusyError
from datasource.types import DataSourceType
from db_repo_module.models.resource import Resource

from common_module.response_formatter import ResponseFormatter
from plugins_module.controllers import datasource_controller

PG_CONFIG = PostgresConfig('h', 5432, 'db', 'u', 'p')
OK = {'status': 'success', 'error': None, 'description': '', 'result': [{'id': 1}]}
FAILED = {
    'status': 'error',
    'error': 'canceling statement due to statement timeout',
    'description': '',
    'result': [],
}


def _request() -> Request:
    request = Request(
        {
            'type': 'http',
            'method': 'POST',
            'path': '/',
            'headers': [],
            'query_string': b'',
        }
    )
    request.state.principal = user_principal('u', role_id='r', session_id='s')
    return request


@pytest.fixture
def plugin():
    with (
        # Handlers ask for an action; the default authorizer asks user_utils.
        patch.object(user_utils, 'check_is_admin', AsyncMock(return_value=True)),
        patch.object(legacy_resolver, '_flag_enabled', return_value=False),
        patch.object(
            datasource_controller,
            'get_datasource_config',
            AsyncMock(return_value=(DataSourceType.POSTGRES, PG_CONFIG)),
        ),
        patch.object(datasource_controller, 'DatasourcePlugin') as plugin_class,
    ):
        yield plugin_class.return_value


async def _execute(cache_manager):
    query_service = MagicMock()
    query_service.get_dynamic_yaml_query = AsyncMock(return_value=([{'id': 'q'}], None))
    return await datasource_controller.execute_dynamic_query(
        request=_request(),
        datasource_id='ds',
        query_id='q',
        filter=None,
        offset=0,
        limit=10,
        dynamic_query_params=None,
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=query_service,
        cache_manager=cache_manager,
        force_fetch=1,
    )


@pytest.mark.asyncio
async def test_successful_result_is_cached(plugin):
    plugin.execute_dynamic_query = AsyncMock(return_value={'a': OK, 'b': OK})
    cache_manager = MagicMock()

    response = await _execute(cache_manager)

    assert response.status_code == 200
    cache_manager.add.assert_called_once()


@pytest.mark.asyncio
async def test_result_with_a_failed_query_is_not_cached(plugin):
    plugin.execute_dynamic_query = AsyncMock(return_value={'a': OK, 'b': FAILED})
    cache_manager = MagicMock()

    response = await _execute(cache_manager)

    assert response.status_code == 200
    cache_manager.add.assert_not_called()


async def _export(cache_manager, query_service=None):
    if query_service is None:
        query_service = MagicMock()
        query_service.get_dynamic_yaml_query = AsyncMock(
            return_value=([{'id': 'q'}], None)
        )
    return await datasource_controller.export_dynamic_query_csv(
        request=_request(),
        datasource_id='ds',
        query_id='q',
        filter=None,
        offset=0,
        limit=10,
        dynamic_query_params=None,
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=query_service,
        cloud_storage_manager=MagicMock(),
        config={'storage': {'application_bucket': 'bucket'}},
        cache_manager=cache_manager,
        force_fetch=1,
    )


@pytest.mark.asyncio
async def test_busy_export_gives_the_rate_limit_slot_back(plugin):
    plugin.execute_dynamic_query = AsyncMock(side_effect=DatasourceBusyError('busy'))
    cache_manager = MagicMock()
    cache_manager.add.return_value = True

    with pytest.raises(DatasourceBusyError):
        await _export(cache_manager)

    cache_manager.remove.assert_called_once_with('dynamic_query_export_rate:u')


@pytest.mark.asyncio
async def test_failed_export_gives_the_rate_limit_slot_back(plugin):
    plugin.execute_dynamic_query = AsyncMock(return_value={'q': FAILED})
    cache_manager = MagicMock()
    cache_manager.add.return_value = True

    response = await _export(cache_manager)

    assert response.status_code == 500
    assert b'canceling statement' not in response.body  # driver text stays in logs
    cache_manager.remove.assert_called_once_with('dynamic_query_export_rate:u')


@pytest.mark.asyncio
async def test_busy_yaml_lookup_gives_the_rate_limit_slot_back(plugin):
    cache_manager = MagicMock()
    cache_manager.add.return_value = True
    query_service = MagicMock()
    query_service.get_dynamic_yaml_query = AsyncMock(
        side_effect=DatasourceBusyError('busy')
    )

    with pytest.raises(DatasourceBusyError):
        await _export(cache_manager, query_service)

    cache_manager.remove.assert_called_once_with('dynamic_query_export_rate:u')


def _data(key: str, value: str) -> Resource:
    return Resource(key=key, value=value, scope='data')


@pytest.fixture
def non_admin(plugin):
    """The caller is no admin; their DATA resources come from ``resources``."""
    resources = []
    with (
        patch.object(user_utils, 'check_is_admin', AsyncMock(return_value=False)),
        patch.object(
            legacy_resolver, '_data_resources', AsyncMock(return_value=resources)
        ),
    ):
        yield resources


@pytest.mark.asyncio
async def test_non_admin_queries_run_with_their_row_filter(plugin, non_admin):
    non_admin += [
        _data('region', 'north'),
        _data('branch', 'b1'),
        _data('region', 'south'),
    ]
    plugin.execute_dynamic_query = AsyncMock(return_value={'a': OK})

    response = await _execute(MagicMock())

    assert response.status_code == 200
    rls_filter = plugin.execute_dynamic_query.await_args.args[1]
    assert rls_filter == (
        "(region eq 'north')$or(region eq 'south') $and (branch eq 'b1')"
    )


@pytest.mark.asyncio
async def test_non_admin_without_data_resources_is_refused(plugin, non_admin):
    plugin.execute_dynamic_query = AsyncMock(return_value={'a': OK})

    response = await _execute(MagicMock())

    assert response.status_code == 403
    plugin.execute_dynamic_query.assert_not_called()
