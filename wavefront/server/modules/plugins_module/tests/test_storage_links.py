"""Links to stored files, and files changed for someone else's things."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from authz_module import AccessDenied, enforcement, user_principal
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from common_module.common_container import CommonContainer
from common_module.errors import ResourceNotFound
from datasource import (
    AzureBlobStorageConfig,
    BigQueryConfig,
    GCSFileStorageConfig,
    PostgresConfig,
    S3FileStorageConfig,
)
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector import providers
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from flo_testing.db import insert_minimal_row
from namespaces_module.enforcement import start_enforcement
from plugins_module.controllers import cloud_storage_controller
from plugins_module.plugins_container import PluginsContainer
from plugins_module.services import datasource_services
from plugins_module.services.dynamic_query_service import DynamicQueryService
from plugins_module.services.message_processor_service import MessageProcessorService
from user_management_module.utils import user_utils

A = narrowed_to('a')
WHOLE = whole_deployment()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    start_enforcement('off')


@pytest.fixture
def storage():
    def split(url):
        bucket, _, key = url.removeprefix('s3://').partition('/')
        return bucket, key

    return Mock(
        get_bucket_key=Mock(side_effect=split),
        read_file=Mock(return_value=b'{"x": 1}'),
        generate_presigned_url=Mock(return_value='https://signed'),
    )


@pytest.fixture
def client(storage, db_client):
    common = CommonContainer()
    common.wire(modules=[cloud_storage_controller])
    plugins = PluginsContainer(db_client=providers.Object(db_client))
    plugins.config.from_dict({'storage': {'application_bucket': 'own'}})
    plugins.cloud_storage_manager.override(providers.Object(storage))
    plugins.wire(modules=[cloud_storage_controller])
    app = FastAPI()

    @app.middleware('http')
    async def session(request: Request, call_next):
        request.state.principal = user_principal('user', role_id='role')
        named = request.headers.get('X-Flo-Namespace')
        with use_scope(narrowed_to(named) if named else WHOLE):
            return await call_next(request)

    @app.exception_handler(AccessDenied)
    async def denied(_request, error):
        return JSONResponse({}, status_code=error.decision.status_code)

    app.include_router(cloud_storage_controller.cloud_storage_router)
    with patch.object(user_utils, 'check_is_admin', AsyncMock(return_value=True)):
        yield TestClient(app)
    plugins.unwire()
    common.unwire()


def get(client, route, url, namespace=None):
    headers = {'X-Flo-Namespace': namespace} if namespace else {}
    return client.get(
        f'/v1/storage/{route}', params={'resource_url': url}, headers=headers
    ).status_code


ROUTES = ['signed-url', 'read']


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize(
    'url, status',
    [
        ('s3://own/agents/a/x/1.yaml', 200),
        ('s3://own/agents/default/x/1.yaml', 404),
        ('s3://own/agents/b/x/1.yaml', 404),
        ('s3://own/agents/a/../b/x/1.yaml', 404),
        ('s3://own/anything', 404),
        ('s3://another/agents/a/x/1.yaml', 404),
    ],
)
def test_links_in_enforce(route, url, status, client, storage):
    enforcement.configure('enforce')
    assert get(client, route, url, 'a') == status
    if status == 404:
        storage.read_file.assert_not_called()
        storage.generate_presigned_url.assert_not_called()
    # The console may open anything, as before.
    assert get(client, route, url) == 200


@pytest.mark.parametrize('mode', ['off', 'report'])
@pytest.mark.parametrize('route', ROUTES)
def test_links_otherwise(route, mode, client):
    enforcement.configure(mode)
    assert get(client, route, 's3://another/x', 'a') == 200


AZURE = 'https://acct.blob.core.windows.net'
OWN = [
    S3FileStorageConfig(bucket_name='own'),
    GCSFileStorageConfig(bucket_name='own', base_path='safe/looking'),
    AzureBlobStorageConfig(container_name='own', account_url=AZURE),
]


@pytest.mark.parametrize('config', OWN)
@pytest.mark.parametrize('scope', [A, WHOLE])
def test_a_datasource_cannot_use_our_own_bucket(config, scope):
    with use_scope(scope):
        datasource_services.refuse_own_bucket(config, 'own')
        enforcement.configure('report')
        datasource_services.refuse_own_bucket(config, 'own')
        enforcement.configure('enforce')
        with pytest.raises(AccessDenied) as refused:
            datasource_services.refuse_own_bucket(config, 'own')
    assert refused.value.decision.status_code == 400


def test_other_datasources_are_fine():
    enforcement.configure('enforce')
    for config in (
        S3FileStorageConfig(bucket_name='customer'),
        PostgresConfig('h', 5432, 'db', 'u', 'p'),
    ):
        datasource_services.refuse_own_bucket(config, 'own')


async def test_nor_one_that_already_does():
    row = SimpleNamespace(type='aws_s3', config={'bucket_name': 'own'})
    arguments = {
        'datasource_id': str(uuid.uuid4()),
        'datasource_repository': Mock(find_one=AsyncMock(return_value=row)),
        'secret_cipher': Mock(areveal_fields=AsyncMock(return_value=row.config)),
        'application_bucket': 'own',
    }
    assert (await datasource_services.get_datasource_config(**arguments))[1]

    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(AccessDenied):
        await datasource_services.get_datasource_config(**arguments)


@pytest.fixture
async def places(test_session):
    """What the datasources of `b` open."""
    async with test_session() as session:
        for type, config in (
            ('aws_s3', {'bucket_name': 'b-files'}),
            ('aws_s3', {'bucket_name': 'common', 'base_path': 'teams/b'}),
            ('gcp_bigquery', {'project_id': 'p', 'dataset_id': 'b', 'location': 'x'}),
            ('azure_blob_storage', {'container_name': 'b', 'account_url': AZURE}),
        ):
            await insert_minimal_row(
                session,
                Datasource.__table__,
                id=uuid.uuid4(),
                namespace='b',
                type=type,
                config=config,
            )
        await session.commit()


KEYS = {'aws_access_key_id': 'k', 'aws_secret_access_key': 's'}
S3 = S3FileStorageConfig
OTHER_ACCOUNT = 'https://other.blob.core.windows.net'
KEY_FILE = {'location': 'x', 'credentials_path': '/key', 'credentials_json': {'k': 1}}


@pytest.mark.parametrize(
    'type, config, allowed',
    [
        ('aws_s3', S3('b-files'), False),
        ('aws_s3', S3('b-files', base_path='sub'), False),
        ('aws_s3', S3('b-files', **KEYS), True),
        ('aws_s3', S3('a-files'), True),
        ('gcs', GCSFileStorageConfig('b-files'), True),
        ('aws_s3', S3('common'), False),
        ('aws_s3', S3('common', base_path='teams'), False),
        ('aws_s3', S3('common', base_path='teams//b/reports'), False),
        ('aws_s3', S3('common', base_path='teams/bb'), True),
        ('azure_blob_storage', AzureBlobStorageConfig('b', AZURE), False),
        ('azure_blob_storage', AzureBlobStorageConfig('b', f'{AZURE}/'), False),
        ('azure_blob_storage', AzureBlobStorageConfig('b', OTHER_ACCOUNT), True),
        ('gcp_bigquery', BigQueryConfig('p', 'b', 'x'), False),
        ('gcp_bigquery', BigQueryConfig('p', 'a', 'x'), True),
        ('gcp_bigquery', BigQueryConfig('p', 'b', 'x', None, {'k': 1}), True),
        # The server's key file wins over the key.
        ('gcp_bigquery', BigQueryConfig('p', 'b', **KEY_FILE), False),
        ('postgres', PostgresConfig('h', 5432, 'db', 'u', 'p'), True),
    ],
)
async def test_the_servers_credentials_do_not_open_what_another_namespace_uses(
    places, db_client, type, config, allowed
):
    repository = SQLAlchemyRepository(Datasource, db_client)

    async def refused(scope, mode='enforce'):
        enforcement.configure(mode)
        with use_scope(scope):
            try:
                await datasource_services.refuse_anothers_place(
                    type, config, repository
                )
            except AccessDenied as denied:
                assert denied.decision.status_code == 400
                assert "'b'" not in str(denied) and '`b`' not in str(denied)
                return True
        return False

    assert await refused(A) is not allowed
    assert not await refused(A, 'report')
    assert not await refused(narrowed_to('b'))
    assert not await refused(WHOLE)


@pytest.mark.parametrize(
    'opened, folder, allowed',
    [
        ({'base_path': 'teams/b'}, 'teams/b', True),
        ({'base_path': 'teams/b'}, 'teams/b/reports', True),
        # Not the whole of what it opens already.
        ({'base_path': 'teams/b'}, 'teams', False),
        ({'base_path': 'teams/b/reports'}, 'teams/b', False),
        ({'base_path': 'teams/a'}, 'teams/b', False),
        ({}, 'teams/b', True),
        ({}, None, True),
        # That one opens it with a key, which this one does not have.
        (KEYS, 'teams/b', False),
        ({'bucket_name': 'another'}, 'teams/b', False),
    ],
)
@pytest.mark.parametrize('owner', ['a', 'default', 'c'])
async def test_after_a_copy_both_open_it(
    places, test_session, db_client, opened, folder, allowed, owner
):
    async with test_session() as session:
        await insert_minimal_row(
            session,
            Datasource.__table__,
            id=uuid.uuid4(),
            namespace=owner,
            type='aws_s3',
            config={'bucket_name': 'common', **opened},
        )
        await session.commit()
    repository = SQLAlchemyRepository(Datasource, db_client)
    config = S3('common', base_path=folder)

    enforcement.configure('enforce')
    with use_scope(A):
        if allowed and owner == 'a':
            await datasource_services.refuse_anothers_place(
                'aws_s3', config, repository
            )
            return
        with pytest.raises(AccessDenied):
            await datasource_services.refuse_anothers_place(
                'aws_s3', config, repository
            )


@pytest.mark.parametrize('nothing', ['null', ' ', {}])
def test_empty_credentials_are_the_servers(nothing):
    config = GCSFileStorageConfig('b-files', credentials_json=nothing)
    assert datasource_services._uses_the_servers_credentials(config)


@pytest.fixture
async def datasources(test_session):
    ids = {}
    async with test_session() as session:
        for name in ('a', 'b', 'default'):
            ids[name] = uuid.uuid4()
            await insert_minimal_row(
                session, Datasource.__table__, id=ids[name], namespace=name
            )
        await session.commit()
    return ids


@pytest.fixture
def queries(db_client):
    storage = Mock()
    repository = SQLAlchemyRepository(DynamicQueryYaml, db_client)
    service = DynamicQueryService(storage, repository, 'own')
    service.storage = storage
    return service


@pytest.mark.parametrize('owner', ['b', 'default'])
@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_a_query_of_a_datasource_that_is_not_in_the_named_namespace(
    mode, owner, queries, datasources
):
    datasource = str(datasources[owner])
    enforcement.configure(mode)
    with use_scope(A):
        for change in (
            queries.store_yaml_to_bucket({'id': 'q'}, datasource),
            queries.delete_dynamic_query(datasource, 'q'),
        ):
            with pytest.raises(ResourceNotFound):
                await change
    queries.storage.save_small_file.assert_not_called()
    queries.storage.delete_file.assert_not_called()


@pytest.mark.parametrize(
    'mode, scope, owner',
    [
        ('off', WHOLE, 'b'),
        ('report', WHOLE, 'b'),
        ('enforce', A, 'a'),
    ],
)
async def test_a_query_that_can_be_saved_and_deleted(
    mode, scope, owner, queries, datasources
):
    datasource = str(datasources[owner])
    enforcement.configure(mode)
    with use_scope(scope):
        await queries.store_yaml_to_bucket({'id': 'q'}, datasource)
        await queries.delete_dynamic_query(datasource, 'q')
    queries.storage.save_small_file.assert_called_once()
    queries.storage.delete_file.assert_called_once()


async def test_a_function_of_someone_else(test_session, db_client):
    id = uuid.uuid4()
    async with test_session() as session:
        await insert_minimal_row(
            session,
            MessageProcessors.__table__,
            id=id,
            namespace='b',
            name='x',
            source='x.yaml',
        )
        await session.commit()
    storage = Mock()
    rows = SQLAlchemyRepository(MessageProcessors, db_client)
    service = MessageProcessorService(storage, rows, 'http://hermes', 'own')

    start_enforcement('enforce')
    with use_scope(A):
        assert not await service.delete_message_processor(str(id))
    storage.delete_file.assert_not_called()
    with use_scope(narrowed_to('b')):
        assert await service.delete_message_processor(str(id))
    storage.delete_file.assert_called_once()
