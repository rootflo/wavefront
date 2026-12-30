"""The document list is raw SQL, so its route checks the knowledge base first."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from authz_module import enforcement
from common_module.response_formatter import ResponseFormatter
from knowledge_base_module.controllers.knowledge_base_document_controller import (
    get_documents,
)


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.mark.parametrize('mode, queried', [('off', True), ('enforce', False)])
async def test_a_hidden_knowledge_base_lists_like_a_missing_one(mode, queried):
    enforcement.configure(mode)
    documents = SimpleNamespace(execute_query=AsyncMock(return_value=[]))

    response = await get_documents(
        kb_id=uuid.uuid4(),
        file_type=None,
        query_filter=None,
        offset=0,
        limit=10,
        response_formatter=ResponseFormatter(),
        knowledge_base_repository=SimpleNamespace(
            find_one=AsyncMock(return_value=None)
        ),
        knowledge_base_documents_repository=documents,
    )

    assert response.status_code == 200
    assert json.loads(response.body)['data'] == {'resources': []}
    assert bool(documents.execute_query.await_count) == queried
