"""A configuration needs an existing namespace: a missing one is a 400, and it
is not created on the way (unlike agents and chatbots)."""

import json
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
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
