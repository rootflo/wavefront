"""Tests for workflow listing pagination and search on controller and service."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from common_module.response_formatter import ResponseFormatter
from flo_testing import add_async_cache_methods

from agents_module.controllers.workflow_controller import list_workflows
from agents_module.services.workflow_crud_service import WorkflowCrudService


def _decode(response):
    return json.loads(response.body)


def _workflow_row(wf_id: str, name: str, namespace: str = 'default'):
    payload = {
        'id': wf_id,
        'name': name,
        'namespace': namespace,
        'current_version': 1,
        'created_at': '2026-01-01T00:00:00',
        'updated_at': '2026-01-01T00:00:00',
    }
    return SimpleNamespace(to_dict=lambda: payload)


def _make_service(rows, total=None):
    session = MagicMock()
    session.scalar = AsyncMock(return_value=len(rows) if total is None else total)
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)

    service = object.__new__(WorkflowCrudService)
    service.workflow_repository = Mock(session=MagicMock(return_value=session_cm))
    service.cache_manager = add_async_cache_methods(
        Mock(get_str=Mock(return_value=None))
    )
    return service, session


@pytest.fixture
def formatter():
    return ResponseFormatter()


async def test_controller_unpaginated_reuses_list_workflows(formatter):
    items = [_workflow_row('wf-1', 'alpha').to_dict()]
    crud = SimpleNamespace(
        list_workflows=AsyncMock(return_value=items),
        list_workflows_page=AsyncMock(),
    )

    response = await list_workflows(
        namespace='support',
        search=None,
        limit=None,
        offset=0,
        workflow_crud_service=crud,
        response_formatter=formatter,
    )

    assert response.status_code == 200
    body = _decode(response)['data']['data']
    assert body == {
        'workflows': items,
        'count': 1,
        'total': 1,
        'offset': 0,
    }
    crud.list_workflows.assert_awaited_once_with(namespace='support')
    crud.list_workflows_page.assert_not_awaited()


async def test_controller_paginated_returns_slice_and_total(formatter):
    items = [_workflow_row('wf-2', 'beta').to_dict()]
    crud = SimpleNamespace(
        list_workflows=AsyncMock(),
        list_workflows_page=AsyncMock(return_value=(items, 25)),
    )

    response = await list_workflows(
        namespace='default',
        search='bet',
        limit=12,
        offset=12,
        workflow_crud_service=crud,
        response_formatter=formatter,
    )

    assert response.status_code == 200
    body = _decode(response)['data']['data']
    assert body == {
        'workflows': items,
        'count': 1,
        'total': 25,
        'offset': 12,
        'limit': 12,
    }
    crud.list_workflows_page.assert_awaited_once_with(
        namespace='default',
        search='bet',
        limit=12,
        offset=12,
    )
    crud.list_workflows.assert_not_awaited()


async def test_service_list_workflows_page_unpaginated_uses_cache():
    rows = [_workflow_row('wf-1', 'alpha'), _workflow_row('wf-2', 'beta')]
    service, session = _make_service(rows)

    items, total = await service.list_workflows_page(namespace='default')

    assert total == 2
    assert [item['name'] for item in items] == ['alpha', 'beta']
    service.cache_manager.read_through.assert_awaited_once()
    session.scalars.assert_awaited_once()


async def test_service_list_workflows_page_queries_with_limit_offset_and_escaped_search():
    rows = [_workflow_row('wf-13', '100%_flow')]
    service, session = _make_service(rows, total=15)

    items, total = await service.list_workflows_page(
        namespace='default',
        search='100%_',
        limit=12,
        offset=12,
    )

    assert total == 15
    assert len(items) == 1
    assert items[0]['name'] == '100%_flow'

    count_stmt = session.scalar.call_args[0][0]
    list_stmt = session.scalars.call_args[0][0]
    count_sql = str(count_stmt.compile())
    list_sql = str(list_stmt.compile())

    assert 'count(*)' in count_sql.lower()
    assert 'workflows.namespace =' in count_sql
    assert 'LIMIT' in list_sql
    assert 'OFFSET' in list_sql
    assert 'ORDER BY lower(workflows.name) ASC' in list_sql

    compiled_params = list_stmt.compile().params
    assert any(
        isinstance(value, str) and r'100\%\_' in value
        for value in compiled_params.values()
    )
