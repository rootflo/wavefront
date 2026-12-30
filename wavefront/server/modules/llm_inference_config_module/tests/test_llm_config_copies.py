"""One id in two namespaces: ``ns-b`` has the original, ``ns-a`` a copy of it."""

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module.scope import narrowed_to, use_scope
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.namespace import Namespace
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)

A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
ID = uuid.uuid4()


class FakeCache:
    def __init__(self):
        self.values = {}

    async def read_through(self, key, load, ttl=None):
        if key not in self.values:
            value = await load()
            if value is None:
                return None
            self.values[key] = value
        return self.values[key]

    @asynccontextmanager
    async def invalidating(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        yield


@pytest.fixture
async def repository(test_session, db_client):
    async with test_session() as session:
        for name in 'ab':
            session.add(Namespace(id=f'ns-{name}', name=name))
        await session.flush()
        for name, original in (('b', True), ('a', False)):
            await insert_minimal_row(
                session,
                LlmInferenceConfig.__table__,
                id=ID,
                namespace=f'ns-{name}',
                is_original=original,
                display_name='original' if original else 'copy',
                api_key=f'key-{name}',
            )
        await session.commit()
    return SQLAlchemyRepository(LlmInferenceConfig, db_client)


@pytest.fixture
def service(repository):
    invalidator = Mock(invalidate=AsyncMock(return_value=True))
    return LlmInferenceConfigService(
        repository, FakeCache(), invalidator, SecretCipher(enabled=False)
    )


async def test_each_namespace_gets_its_own_from_one_cache_entry(service):
    for scope, name in ((B, 'b'), (A, 'a'), (B, 'b')):
        with use_scope(scope):
            runtime = await service.get_runtime_config(ID)
        assert runtime['api_key'] == f'key-{name}'
        # The shape a worker rebuilds the model from stays as it was.
        assert 'namespace_id' not in runtime
        assert 'is_original' not in runtime


async def test_changing_and_deleting_twice_leave_the_original(service, repository):
    with use_scope(B):
        await service.get_config(ID)
    with use_scope(A):
        await service.update_config(ID, display_name='changed')
        assert (await service.get_config(ID))['display_name'] == 'changed'
        service.cache_invalidator.invalidate.assert_awaited_with(
            'llm_inference_config', ID, 'update', namespace_id='ns-a'
        )

        assert await service.delete_config(ID) is True
        assert await service.delete_config(ID) is False
        assert await service.get_config(ID) is None

    with use_scope(B):
        assert (await service.get_config(ID))['display_name'] == 'original'
    found = {row.namespace_id: row for row in await repository.find_copies(ID)}
    assert found['ns-b'].is_deleted is False
    assert found['ns-a'].is_deleted is True
