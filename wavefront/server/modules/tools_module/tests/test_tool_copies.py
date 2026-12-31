"""Tools for resources that two namespaces have under one id.

``home`` has the original and ``a`` a copy.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from common_module.blocking_io import shutdown_blocking_io
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from tools_module.datasources.provider import DatasourceToolDetailsProvider
from tools_module.message_processor.provider import (
    MessageProcessorToolDetailsProvider,
)
from tools_module.utils.one_of_each import one_of_each

A, B = narrowed_to('a'), narrowed_to('b')
ID = uuid.uuid4()


@pytest.fixture(autouse=True)
def fresh_pools():
    yield
    shutdown_blocking_io()


@pytest.fixture
def add(test_session):
    async def insert(model, namespace, **values):
        async with test_session() as session:
            await insert_minimal_row(
                session, model.__table__, namespace=namespace, **values
            )
            await session.commit()

    return insert


def test_one_of_each_keeps_the_order_and_the_one_meant():
    rows = [
        SimpleNamespace(id=id, namespace_id=namespace, is_original=original)
        for id, namespace, original in (
            (1, 'a', False),
            (2, 'home', True),
            (1, 'home', True),
        )
    ]
    with use_scope(A):
        assert one_of_each(rows, 'id') == [rows[0], rows[1]]
    with use_scope(B):
        assert one_of_each(rows, 'id') == [rows[2], rows[1]]


async def test_one_datasource_tool_for_each_id(add, db_client):
    for namespace, original in (('home', True), ('a', False)):
        await add(
            Datasource,
            namespace,
            id=ID,
            is_original=original,
            name=namespace,
            type='postgres',
        )
    provider = DatasourceToolDetailsProvider(
        SQLAlchemyRepository(Datasource, db_client)
    )
    metadata = {
        'name': 'datasource_execute_query',
        'prefill_values': ['datasource_id'],
        'parameters': {},
        'description': 'x',
        'category': 'datasource',
    }

    for scope, names in ((A, ['a']), (B, ['home']), (whole_deployment(), ['home'])):
        with use_scope(scope):
            details = await provider.get_tool_details(metadata)
        assert [tool.resource_name for tool in details] == names


def function_yaml(description):
    return yaml.safe_dump(
        {
            'type': 'javascript',
            'description': description,
            'function': {'code': 'x'},
            'input_schema': {'properties': {}},
        }
    ).encode()


async def test_one_function_tool_with_the_copys_yaml(add, db_client):
    local = uuid.uuid4()
    for namespace, original, source in (
        ('home', True, 'original.yaml'),
        ('a', False, 'copy.yaml'),
    ):
        await add(
            MessageProcessors,
            namespace,
            id=ID,
            is_original=original,
            name='fn',
            source=source,
        )
    files = {
        'message_processors/v1/original.yaml': function_yaml('original'),
        'message_processors/v1/copy.yaml': function_yaml('copy'),
        'message_processors/v1/local.yaml': function_yaml('local'),
    }
    provider = MessageProcessorToolDetailsProvider(
        SQLAlchemyRepository(MessageProcessors, db_client),
        Mock(read_file=Mock(side_effect=lambda bucket, key: files[key])),
        'own',
    )

    async def offered(scope):
        with use_scope(scope):
            details = await provider.get_tool_details({})
        return [(tool.description, tool.prefilled_value) for tool in details]

    mine = {'message_processor_id': str(ID)}
    assert await offered(A) == [('copy', mine)]
    assert await offered(B) == [('original', mine)]

    # `b` gets a function of the same name: the tool there runs that one.
    await add(MessageProcessors, 'b', id=local, name='fn', source='local.yaml')
    assert await offered(B) == [('local', {'message_processor_id': str(local)})]
    assert await offered(A) == [('copy', mine)]
