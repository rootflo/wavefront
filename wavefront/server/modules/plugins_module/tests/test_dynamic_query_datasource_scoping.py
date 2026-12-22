"""Dynamic queries belong to one datasource: the same query name on two
datasources is two independent queries, and no endpoint reaches across."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from authz_module import user_principal
from sqlalchemy.dialects import postgresql
from starlette.requests import Request
from user_management_module.authorization import legacy_resolver
from user_management_module.utils import user_utils
from datasource import PostgresConfig
from datasource.types import DataSourceType

from common_module.response_formatter import ResponseFormatter
from plugins_module.controllers import datasource_controller
from plugins_module.services import dynamic_query_service
from plugins_module.services.dynamic_query_service import DynamicQueryService
from plugins_module.utils.helper import (
    generate_cache_key,
    generate_export_filename_hash,
)

YAML = b'name: Sales\nqueries:\n  - id: q1\n    query: SELECT 1\n'


async def _run_inline(fn, *args, **kwargs):
    return fn(*args, **kwargs)


@pytest.fixture(autouse=True)
def inline_blocking_io():
    """Storage calls run inline so tests see them without a thread pool."""
    with patch.object(dynamic_query_service, 'run_blocking', _run_inline):
        yield


def _service(repo=None, storage=None):
    return DynamicQueryService(
        cloud_storage_manager=storage or MagicMock(),
        dynamic_query_repo=repo or MagicMock(),
        bucket_name='bucket',
    )


# --- service: store ---------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_stores_the_file_under_its_datasource():
    repo = MagicMock(upsert=AsyncMock())
    storage = MagicMock()

    await _service(repo, storage).store_yaml_to_bucket({'id': 'sales'}, 'ds-a')

    assert storage.save_small_file.call_args.kwargs['key'] == (
        'dynamic_query/v2/ds-a/sales.yaml'
    )
    repo.upsert.assert_awaited_once_with(
        filters={'name': 'sales', 'datasource_id': 'ds-a'},
        file_path='dynamic_query/v2/ds-a/sales.yaml',
    )


@pytest.mark.asyncio
async def test_uploads_never_land_in_the_legacy_namespace():
    """Legacy files are dynamic_query/v1/<id>.yaml; even a query id shaped like
    '<datasource>/<name>' cannot produce one of their keys."""
    repo = MagicMock(upsert=AsyncMock())
    storage = MagicMock()

    await _service(repo, storage).store_yaml_to_bucket({'id': 'ds-a/sales'}, 'ds-a')

    key = storage.save_small_file.call_args.kwargs['key']
    assert key.startswith('dynamic_query/v2/ds-a/')
    assert not key.startswith('dynamic_query/v1/')


@pytest.mark.asyncio
async def test_same_query_name_on_two_datasources_does_not_overwrite():
    repo = MagicMock(upsert=AsyncMock())
    storage = MagicMock()
    service = _service(repo, storage)

    await service.store_yaml_to_bucket({'id': 'sales'}, 'ds-a')
    await service.store_yaml_to_bucket({'id': 'sales'}, 'ds-b')

    keys = [c.kwargs['key'] for c in storage.save_small_file.call_args_list]
    assert keys == [
        'dynamic_query/v2/ds-a/sales.yaml',
        'dynamic_query/v2/ds-b/sales.yaml',
    ]
    filters = [c.kwargs['filters'] for c in repo.upsert.await_args_list]
    assert filters == [
        {'name': 'sales', 'datasource_id': 'ds-a'},
        {'name': 'sales', 'datasource_id': 'ds-b'},
    ]


# --- service: read ----------------------------------------------------------


@pytest.mark.asyncio
async def test_read_looks_the_query_up_within_its_datasource():
    repo = MagicMock()
    repo.find_one = AsyncMock(
        return_value=MagicMock(file_path='dynamic_query/v2/ds-a/sales.yaml')
    )
    storage = MagicMock()
    storage.read_file.return_value = YAML

    queries, name = await _service(repo, storage).get_dynamic_yaml_query(
        'ds-a', 'sales'
    )

    repo.find_one.assert_awaited_once_with(name='sales', datasource_id='ds-a')
    storage.read_file.assert_called_once_with(
        'bucket', 'dynamic_query/v2/ds-a/sales.yaml'
    )
    assert name == 'Sales'
    assert queries == [{'id': 'q1', 'query': 'SELECT 1'}]


@pytest.mark.asyncio
async def test_query_of_another_datasource_is_not_found_and_storage_untouched():
    repo = MagicMock(find_one=AsyncMock(return_value=None))
    storage = MagicMock()

    result = await _service(repo, storage).get_dynamic_yaml_query('ds-b', 'sales')

    assert result == (None, None)
    storage.read_file.assert_not_called()


@pytest.mark.asyncio
async def test_query_uploaded_before_scoping_is_read_from_its_recorded_path():
    """Old rows point at dynamic_query/v1/<id>.yaml; the read follows the row."""
    repo = MagicMock()
    repo.find_one = AsyncMock(
        return_value=MagicMock(file_path='dynamic_query/v1/sales.yaml')
    )
    storage = MagicMock()
    storage.read_file.return_value = YAML

    await _service(repo, storage).get_dynamic_yaml_query('ds-a', 'sales')

    storage.read_file.assert_called_once_with('bucket', 'dynamic_query/v1/sales.yaml')


# --- service: delete --------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_is_scoped_to_its_datasource():
    repo = MagicMock(delete_all=AsyncMock())
    repo.find_one = AsyncMock(
        return_value=MagicMock(file_path='dynamic_query/v2/ds-a/sales.yaml')
    )
    storage = MagicMock()

    await _service(repo, storage).delete_dynamic_query('ds-a', 'sales')

    repo.find_one.assert_awaited_once_with(name='sales', datasource_id='ds-a')
    storage.delete_file.assert_called_once_with(
        'bucket', 'dynamic_query/v2/ds-a/sales.yaml'
    )
    repo.delete_all.assert_awaited_once_with(name='sales', datasource_id='ds-a')


@pytest.mark.asyncio
async def test_delete_of_a_query_on_another_datasource_removes_nothing():
    repo = MagicMock(delete_all=AsyncMock(), find_one=AsyncMock(return_value=None))
    storage = MagicMock()

    with pytest.raises(ValueError, match='not found'):
        await _service(repo, storage).delete_dynamic_query('ds-b', 'sales')

    storage.delete_file.assert_not_called()
    repo.delete_all.assert_not_awaited()


# --- service: list ----------------------------------------------------------


def _listing_repo(total, rows):
    session = MagicMock()
    session.scalar = AsyncMock(return_value=total)
    session.scalars = AsyncMock(return_value=MagicMock(all=lambda: rows))

    @asynccontextmanager
    async def open_session():
        yield session

    return MagicMock(session=open_session), session


def _compiled(statement):
    return statement.compile(
        dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}
    ).string


@pytest.mark.asyncio
async def test_list_returns_only_this_datasources_queries_with_paging():
    rows = [
        MagicMock(file_path='dynamic_query/v2/ds-a/sales.yaml'),
        MagicMock(file_path='dynamic_query/v2/ds-a/churn.yaml'),
    ]
    repo, session = _listing_repo(total=5, rows=rows)

    result = await _service(repo).retrive_dynamic_query_yaml('ds-a', limit=2, offset=1)

    count_sql = _compiled(session.scalar.await_args.args[0])
    page_sql = _compiled(session.scalars.await_args.args[0])
    for sql in (count_sql, page_sql):
        assert "dynamic_query_yaml.datasource_id = 'ds-a'" in sql
    assert 'LIMIT 2' in page_sql and 'OFFSET 1' in page_sql

    assert result['yamls'] == [
        {
            'version': 'v2',
            'file': 'sales.yaml',
            'full_path': 'dynamic_query/v2/ds-a/sales.yaml',
        },
        {
            'version': 'v2',
            'file': 'churn.yaml',
            'full_path': 'dynamic_query/v2/ds-a/churn.yaml',
        },
    ]
    assert result['total_count'] == 5
    assert result['limit'] == 2 and result['offset'] == 1
    assert result['has_more'] is True  # 1 + 2 < 5


@pytest.mark.asyncio
async def test_list_search_filters_the_count_and_the_page_by_escaped_file_name():
    repo, session = _listing_repo(total=0, rows=[])

    await _service(repo).retrive_dynamic_query_yaml('ds-a', search=' 100%_.yaml ')

    for call in (session.scalar.await_args, session.scalars.await_args):
        compiled = call.args[0].compile(dialect=postgresql.dialect())
        assert 'dynamic_query_yaml.name || ' in str(compiled)
        assert ' ILIKE ' in str(compiled)
        assert 'dynamic_query_yaml.datasource_id =' in str(compiled)
        assert '.yaml' in compiled.params.values()
        assert '%100\\%\\_.yaml%' in compiled.params.values()


@pytest.mark.asyncio
async def test_list_has_no_more_on_the_last_page():
    rows = [MagicMock(file_path='dynamic_query/v2/ds-a/sales.yaml')]
    repo, _ = _listing_repo(total=3, rows=rows)

    result = await _service(repo).retrive_dynamic_query_yaml('ds-a', limit=2, offset=2)

    assert result['has_more'] is False


@pytest.mark.asyncio
async def test_list_lists_queries_uploaded_before_scoping():
    rows = [MagicMock(file_path='dynamic_query/v1/sales.yaml')]
    repo, _ = _listing_repo(total=1, rows=rows)

    result = await _service(repo).retrive_dynamic_query_yaml('ds-a')

    assert result['yamls'][0]['file'] == 'sales.yaml'


# --- cache key --------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_returns_every_row_read_so_client_offsets_stay_aligned():
    """A row with an unexpected path is still listed: the client advances its
    offset by the entries returned, which must equal the rows the page read."""
    rows = [
        MagicMock(file_path='dynamic_query/v2/ds-a/sales.yaml'),
        MagicMock(file_path='odd.yaml'),
    ]
    repo, _ = _listing_repo(total=4, rows=rows)

    result = await _service(repo).retrive_dynamic_query_yaml('ds-a', limit=2, offset=0)

    assert [y['full_path'] for y in result['yamls']] == [
        'dynamic_query/v2/ds-a/sales.yaml',
        'odd.yaml',
    ]
    assert result['yamls'][1] == {
        'version': None,
        'file': 'odd.yaml',
        'full_path': 'odd.yaml',
    }
    assert result['has_more'] is True  # 0 + 2 < 4


def test_cache_key_differs_per_datasource():
    assert generate_cache_key('sales', 'ds-a') != generate_cache_key('sales', 'ds-b')
    assert generate_cache_key('sales', 'ds-a') == generate_cache_key('sales', 'ds-a')


OLD_SQL = [{'id': 'q', 'query': 'SELECT 1'}]
NEW_SQL = [{'id': 'q', 'query': 'SELECT 2'}]


def test_cache_key_changes_when_the_query_is_reuploaded():
    assert generate_cache_key(
        'sales', 'ds-a', query_content=OLD_SQL
    ) != generate_cache_key('sales', 'ds-a', query_content=NEW_SQL)


def test_export_hash_changes_when_the_query_is_reuploaded():
    assert generate_export_filename_hash(
        query_content=OLD_SQL
    ) != generate_export_filename_hash(query_content=NEW_SQL)


def test_keys_accept_yaml_values_json_cannot_encode():
    """yaml.safe_load turns bare dates into date objects."""
    from datetime import date

    content = [{'id': 'q', 'query': 'SELECT 1', 'since': date(2026, 1, 1)}]
    assert generate_cache_key('sales', 'ds-a', query_content=content)
    assert generate_export_filename_hash(query_content=content)


# --- controller -------------------------------------------------------------

PG_CONFIG = PostgresConfig('h', 5432, 'db', 'u', 'p')
OK = {'status': 'success', 'error': None, 'description': '', 'result': [{'id': 1}]}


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
        patch.object(user_utils, 'check_is_admin', AsyncMock(return_value=True)),
        patch.object(legacy_resolver, '_flag_enabled', return_value=False),
        patch.object(
            datasource_controller,
            'get_datasource_config',
            AsyncMock(return_value=(DataSourceType.POSTGRES, PG_CONFIG)),
        ),
        patch.object(datasource_controller, 'DatasourcePlugin') as plugin_class,
    ):
        plugin_class.return_value.execute_dynamic_query = AsyncMock(
            return_value={'q': OK}
        )
        yield plugin_class.return_value


def _query_service(found=True, content=None):
    service = MagicMock()
    service.get_dynamic_yaml_query = AsyncMock(
        return_value=(content or [{'id': 'q'}], 'Sales') if found else (None, None)
    )
    return service


@pytest.mark.asyncio
async def test_list_endpoint_passes_datasource_and_paging_to_the_service():
    service = MagicMock()
    service.retrive_dynamic_query_yaml = AsyncMock(return_value={'yamls': []})

    response = await datasource_controller.get_all_dynamic_query_yaml(
        request=_request(),
        datasource_id='ds-a',
        limit=25,
        offset=50,
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=service,
    )

    assert response.status_code == 200
    service.retrive_dynamic_query_yaml.assert_awaited_once_with('ds-a', 25, 50)


@pytest.mark.asyncio
async def test_list_endpoint_passes_a_trimmed_search_to_the_service():
    service = MagicMock()
    service.retrive_dynamic_query_yaml = AsyncMock(return_value={'yamls': []})

    await datasource_controller.get_all_dynamic_query_yaml(
        request=_request(),
        datasource_id='ds-a',
        limit=25,
        offset=0,
        search=' sales ',
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=service,
    )

    service.retrive_dynamic_query_yaml.assert_awaited_once_with(
        'ds-a', 25, 0, search='sales'
    )


@pytest.mark.asyncio
async def test_get_endpoint_404s_for_a_query_of_another_datasource():
    service = _query_service(found=False)

    response = await datasource_controller.get_dynamic_query(
        request=_request(),
        datasource_id='ds-b',
        query_id='sales',
        response_formatter=ResponseFormatter(),
        dynamic_query_service=service,
    )

    assert response.status_code == 404
    service.get_dynamic_yaml_query.assert_awaited_once_with('ds-b', 'sales')


async def _execute(datasource_id, service, cache_manager, force_fetch=1):
    return await datasource_controller.execute_dynamic_query(
        request=_request(),
        datasource_id=datasource_id,
        query_id='sales',
        filter=None,
        offset=0,
        limit=10,
        dynamic_query_params=None,
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=service,
        cache_manager=cache_manager,
        force_fetch=force_fetch,
    )


@pytest.mark.asyncio
async def test_execute_404s_for_a_query_of_another_datasource(plugin):
    service = _query_service(found=False)

    response = await _execute('ds-b', service, MagicMock())

    assert response.status_code == 404
    service.get_dynamic_yaml_query.assert_awaited_once_with('ds-b', 'sales')
    plugin.execute_dynamic_query.assert_not_called()


@pytest.mark.asyncio
async def test_execute_caches_results_per_datasource(plugin):
    cache_manager = MagicMock()

    await _execute('ds-a', _query_service(), cache_manager)
    await _execute('ds-b', _query_service(), cache_manager)

    keys = [c.args[0] for c in cache_manager.add.call_args_list]
    assert len(keys) == 2 and keys[0] != keys[1]


@pytest.mark.asyncio
async def test_execute_does_not_serve_another_datasources_cached_result(plugin):
    """A result cached for ds-a under the same query name never answers ds-b."""
    stored = {}
    cache_manager = MagicMock()
    cache_manager.add.side_effect = lambda key, value, **_: stored.__setitem__(
        key, value
    )
    cache_manager.get_str.side_effect = stored.get

    await _execute('ds-a', _query_service(), cache_manager, force_fetch=0)
    plugin.execute_dynamic_query.reset_mock()
    await _execute('ds-b', _query_service(), cache_manager, force_fetch=0)

    plugin.execute_dynamic_query.assert_awaited_once()


async def _export(datasource_id, service, storage, force_fetch=0):
    cache_manager = MagicMock()
    cache_manager.add.return_value = True
    return await datasource_controller.export_dynamic_query_csv(
        request=_request(),
        datasource_id=datasource_id,
        query_id='sales',
        filter=None,
        offset=0,
        limit=10,
        dynamic_query_params=None,
        response_formatter=ResponseFormatter(),
        dynamic_query_yaml_service=service,
        cloud_storage_manager=storage,
        config={'storage': {'application_bucket': 'bucket'}},
        cache_manager=cache_manager,
        force_fetch=force_fetch,
    )


@pytest.mark.asyncio
async def test_export_404s_for_a_query_of_another_datasource(plugin):
    service = _query_service(found=False)
    storage = MagicMock()

    response = await _export('ds-b', service, storage)

    assert response.status_code == 404
    service.get_dynamic_yaml_query.assert_awaited_once_with('ds-b', 'sales')
    storage.list_files.assert_not_called()


@pytest.mark.asyncio
async def test_export_files_are_kept_per_datasource(plugin):
    storage = MagicMock()
    storage.list_files.return_value = ([], False)
    storage.generate_presigned_url.return_value = 'https://signed'

    await _export('ds-a', _query_service(), storage)
    await _export('ds-b', _query_service(), storage)

    prefixes = [c.kwargs['prefix'] for c in storage.list_files.call_args_list]
    assert prefixes[0].startswith('dynamic_query_exports/ds-a/export_sales_')
    assert prefixes[1].startswith('dynamic_query_exports/ds-b/export_sales_')


@pytest.mark.asyncio
async def test_execute_does_not_serve_results_of_the_previous_upload(plugin):
    stored = {}
    cache_manager = MagicMock()
    cache_manager.add.side_effect = lambda key, value, **_: stored.__setitem__(
        key, value
    )
    cache_manager.get_str.side_effect = stored.get

    await _execute('ds-a', _query_service(content=OLD_SQL), cache_manager, 0)
    plugin.execute_dynamic_query.reset_mock()
    await _execute('ds-a', _query_service(content=NEW_SQL), cache_manager, 0)

    plugin.execute_dynamic_query.assert_awaited_once()
    assert plugin.execute_dynamic_query.await_args.args[0] == NEW_SQL


@pytest.mark.asyncio
async def test_execute_still_serves_the_cache_for_an_unchanged_query(plugin):
    stored = {}
    cache_manager = MagicMock()
    cache_manager.add.side_effect = lambda key, value, **_: stored.__setitem__(
        key, value
    )
    cache_manager.get_str.side_effect = stored.get

    await _execute('ds-a', _query_service(content=OLD_SQL), cache_manager, 0)
    plugin.execute_dynamic_query.reset_mock()
    await _execute('ds-a', _query_service(content=OLD_SQL), cache_manager, 0)

    plugin.execute_dynamic_query.assert_not_called()


@pytest.mark.asyncio
async def test_export_of_a_reuploaded_query_uses_a_new_file(plugin):
    storage = MagicMock()
    storage.list_files.return_value = ([], False)
    storage.generate_presigned_url.return_value = 'https://signed'

    await _export('ds-a', _query_service(content=OLD_SQL), storage)
    await _export('ds-a', _query_service(content=NEW_SQL), storage)

    prefixes = [c.kwargs['prefix'] for c in storage.list_files.call_args_list]
    assert prefixes[0] != prefixes[1]
