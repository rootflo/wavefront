"""Tests for datasource and function (message processor) list pagination and search."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from common_module.response_formatter import ResponseFormatter

from plugins_module.controllers import (
    datasource_controller,
    message_processor_controller,
)
from plugins_module.services.message_processor_service import MessageProcessorService


def _decode(response):
    return json.loads(response.body)


def _session_repo(rows, total=None):
    session = MagicMock()
    session.scalar = AsyncMock(return_value=len(rows) if total is None else total)
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)

    repo = Mock(
        find=AsyncMock(return_value=rows),
        session=MagicMock(return_value=session_cm),
    )
    return repo, session


@pytest.fixture
def formatter():
    return ResponseFormatter()


@pytest.fixture
def admin_request():
    return SimpleNamespace(
        state=SimpleNamespace(session=SimpleNamespace(role_id='admin'))
    )


async def test_get_datasources_unpaginated_uses_find(
    admin_request, formatter, monkeypatch
):
    row = SimpleNamespace(id='ds-1', name='orders', type='postgres')
    monkeypatch.setattr(
        datasource_controller,
        '_datasource_response',
        lambda ds: {'id': ds.id, 'name': ds.name, 'type': ds.type, 'config': {}},
    )
    repo, session = _session_repo([row])

    response = await datasource_controller.get_datasources(
        request=admin_request,
        response_formatter=formatter,
        datasource_repository=repo,
    )

    assert response.status_code == 200
    body = _decode(response)['data']
    assert body['count'] == 1
    assert body['total'] == 1
    assert body['offset'] == 0
    assert 'limit' not in body
    repo.find.assert_awaited_once()
    session.scalars.assert_not_awaited()


async def test_get_datasources_paginated_queries_with_limit_offset_and_search(
    admin_request, formatter, monkeypatch
):
    row = SimpleNamespace(id='ds-13', name='100%_warehouse', type='postgres')
    monkeypatch.setattr(
        datasource_controller,
        '_datasource_response',
        lambda ds: {'id': ds.id, 'name': ds.name, 'type': ds.type, 'config': {}},
    )
    repo, session = _session_repo([row], total=15)

    response = await datasource_controller.get_datasources(
        request=admin_request,
        search='100%_',
        limit=12,
        offset=12,
        response_formatter=formatter,
        datasource_repository=repo,
    )

    assert response.status_code == 200
    body = _decode(response)['data']
    assert body['count'] == 1
    assert body['total'] == 15
    assert body['offset'] == 12
    assert body['limit'] == 12
    repo.find.assert_not_awaited()

    count_stmt = session.scalar.call_args[0][0]
    list_stmt = session.scalars.call_args[0][0]
    assert 'count(*)' in str(count_stmt.compile()).lower()
    list_sql = str(list_stmt.compile())
    assert 'LIMIT' in list_sql
    assert 'OFFSET' in list_sql
    assert 'ORDER BY lower(datasource.name) ASC' in list_sql
    assert any(
        isinstance(value, str) and r'100\%\_' in value
        for value in list_stmt.compile().params.values()
    )


async def test_list_message_processors_controller_unpaginated_and_paginated(formatter):
    item = SimpleNamespace(to_dict=lambda: {'id': 'fn-1', 'name': 'parse'})
    service = SimpleNamespace(
        list_message_processors=AsyncMock(return_value=[item]),
        list_message_processors_page=AsyncMock(return_value=([item], 20)),
    )

    unpaginated = await message_processor_controller.list_message_processors(
        response_formatter=formatter,
        processor_service=service,
    )
    assert unpaginated.status_code == 200
    assert _decode(unpaginated)['data'] == {
        'processors': [{'id': 'fn-1', 'name': 'parse'}],
        'count': 1,
        'total': 1,
        'offset': 0,
    }
    service.list_message_processors.assert_awaited_once()
    service.list_message_processors_page.assert_not_awaited()

    paginated = await message_processor_controller.list_message_processors(
        search='par',
        limit=12,
        offset=12,
        response_formatter=formatter,
        processor_service=service,
    )
    assert paginated.status_code == 200
    assert _decode(paginated)['data'] == {
        'processors': [{'id': 'fn-1', 'name': 'parse'}],
        'count': 1,
        'total': 20,
        'offset': 12,
        'limit': 12,
    }
    service.list_message_processors_page.assert_awaited_once_with(
        search='par',
        limit=12,
        offset=12,
    )


async def test_message_processor_service_list_page_builds_sql_query():
    row = SimpleNamespace(id='fn-13', name='100%_fn', description='desc')
    repo, session = _session_repo([row], total=15)
    service = object.__new__(MessageProcessorService)
    service.message_processor_repository = repo

    rows, total = await service.list_message_processors_page(
        search='100%_',
        limit=12,
        offset=12,
    )

    assert total == 15
    assert len(rows) == 1
    list_stmt = session.scalars.call_args[0][0]
    list_sql = str(list_stmt.compile())
    assert 'LIMIT' in list_sql
    assert 'OFFSET' in list_sql
    assert 'ORDER BY lower(message_processors.name) ASC' in list_sql
    assert any(
        isinstance(value, str) and r'100\%\_' in value
        for value in list_stmt.compile().params.values()
    )
