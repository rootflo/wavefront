"""A configuration needs an existing namespace: a missing one is a 400, and it
is not created on the way (unlike agents and chatbots). Reading a cached one does
not ask the database which namespace a name means."""

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module.enforcement import configure
from authz_module.scope import narrowed_to, use_scope
from common_module.response_formatter import ResponseFormatter
from namespaces_module.services.namespace_service import NamespaceService
from plugins_module.controllers.configuration_controller import (
    CreateConfigurationPayload,
    UpsertConfigurationPayload,
    create_configuration,
    upsert_configuration,
)
from plugins_module.services.configuration_service import ConfigurationService

pytestmark = pytest.mark.usefixtures('made_up_namespaces')


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    configure('off')


@pytest.fixture
def namespace_repository():
    return Mock(
        find_one=AsyncMock(return_value=None), create=AsyncMock(), session=nullcontext
    )


@pytest.fixture
def configuration_repository():
    return Mock(
        find_one=AsyncMock(return_value=None), create=AsyncMock(), upsert=AsyncMock()
    )


@pytest.fixture
def service(namespace_repository, configuration_repository):
    return ConfigurationService(
        configuration_repository=configuration_repository,
        namespace_service=NamespaceService(namespace_repository),
        cache_manager=Mock(),
    )


async def test_create_in_a_missing_namespace_is_a_400(
    service, namespace_repository, configuration_repository
):
    response = await create_configuration(
        payload=CreateConfigurationPayload(namespace='missing', key='k', value=1),
        response_formatter=ResponseFormatter(),
        configuration_service=service,
    )

    assert response.status_code == 400
    assert "'missing' does not exist" in json.loads(response.body)['meta']['error']
    namespace_repository.create.assert_not_awaited()
    configuration_repository.create.assert_not_awaited()


async def test_upsert_in_a_missing_namespace_is_a_400(
    service, namespace_repository, configuration_repository
):
    response = await upsert_configuration(
        namespace='missing',
        key='k',
        payload=UpsertConfigurationPayload(value=1),
        response_formatter=ResponseFormatter(),
        configuration_service=service,
    )

    assert response.status_code == 400
    namespace_repository.create.assert_not_awaited()
    configuration_repository.upsert.assert_not_awaited()


@pytest.fixture
def ids():
    """What each namespace is called now."""
    return {'acme': 'id-1'}


@pytest.fixture
def stored():
    return {('id-1', 'limit'): 10}


@pytest.fixture
def reading(ids, stored):
    cache = {}

    async def find_one(namespace_id, key):
        if (namespace_id, key) in stored:
            return SimpleNamespace(value=stored[namespace_id, key])

    return ConfigurationService(
        configuration_repository=Mock(find_one=AsyncMock(side_effect=find_one)),
        namespace_service=Mock(
            id_of=AsyncMock(side_effect=lambda name: ids.get(name, name))
        ),
        cache_manager=Mock(
            get_str=cache.get,
            add=lambda key, value, expiry: cache.update({key: value}),
            remove=lambda key: cache.pop(key, None),
        ),
    )


async def test_a_cached_one_needs_no_database(reading):
    assert await reading.get_value('acme', 'limit') == 10
    reading.namespace_service.id_of.reset_mock()
    reading.configuration_repository.find_one.reset_mock()

    assert await reading.get_value('acme', 'limit') == 10
    assert await reading.get_value('acme', 'limit') == 10

    reading.namespace_service.id_of.assert_not_awaited()
    reading.configuration_repository.find_one.assert_not_awaited()


async def test_a_new_namespace_with_the_name_of_a_deleted_one(reading, ids, stored):
    assert await reading.get_value('acme', 'limit') == 10
    # It had to be empty to be deleted.
    del stored['id-1', 'limit']
    reading._invalidate('id-1', 'limit')
    ids['acme'] = 'id-2'
    assert await reading.get_value('acme', 'limit') is None

    stored['id-2', 'limit'] = 20
    assert await reading.get_value('acme', 'limit') == 20


async def test_a_namespace_made_after_it_was_asked_for(reading, ids, stored):
    assert await reading.get_value('late', 'limit') is None
    ids['late'], stored['id-3', 'limit'] = 'id-3', 30

    assert await reading.get_value('late', 'limit') == 30


async def test_a_remembered_namespace_is_still_checked(reading):
    configure('enforce')
    with use_scope(narrowed_to('id-1')):
        assert await reading.get_value('acme', 'limit') == 10
    with use_scope(narrowed_to('other')):
        assert await reading.get_value('acme', 'limit') is None
    with use_scope(narrowed_to('id-1')):
        assert await reading.get_value('acme', 'limit') == 10
