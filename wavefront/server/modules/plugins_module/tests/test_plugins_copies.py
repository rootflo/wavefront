"""One id in two namespaces, in datasources, functions and OAuth apps.

``home`` has the original and ``a`` a copy with different content.
"""

import contextlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from authz_module import enforcement, user_principal
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
)
from common_module.blocking_io import shutdown_blocking_io
from common_module.errors import ResourceNotFound
from common_module.response_formatter import ResponseFormatter
from common_module.security.secret_cipher import SecretCipher
from datasource import PostgresConfig
from datasource.types import DataSourceType
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.datasource_audit_log import DatasourceAuditLog
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.oauth_app import OAuthApp
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from plugins_module.controllers import datasource_audit_controller
from plugins_module.controllers import datasource_controller
from plugins_module.services import datasource_services
from plugins_module.services.datasource_audit_service import DatasourceAuditService
from plugins_module.services.dynamic_query_service import DynamicQueryService
from plugins_module.services.email_connection_service import EmailConnectionService
from plugins_module.services.message_processor_service import MessageProcessorService
from plugins_module.services.oauth_app_service import (
    OAuthAppNotFound,
    OAuthAppService,
)
from plugins_module.utils.helper import generate_cache_key
from sqlalchemy import select
from starlette.datastructures import QueryParams
from starlette.requests import Request
from user_management_module.authorization import legacy_resolver
from user_management_module.utils import user_utils

A, HOME, B = (narrowed_to(name) for name in ('a', 'home', 'b'))
ID = uuid.uuid4()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')
    shutdown_blocking_io()


@pytest.fixture(autouse=True)
async def namespaces(test_session):
    async with test_session() as session:
        for name in ('home', 'a', 'b'):
            await insert_minimal_row(session, Namespace.__table__, id=name, name=name)
        await session.commit()


@pytest.fixture
def add(test_session):
    async def insert(model, namespace, **values):
        async with test_session() as session:
            await insert_minimal_row(
                session, model.__table__, namespace=namespace, **values
            )
            await session.commit()

    return insert


@pytest.fixture
def rows(test_session):
    async def of(model, **filters):
        async with test_session() as session:
            found = await session.scalars(select(model).filter_by(**filters))
            return {row.namespace_id: row for row in found}

    return of


class Storage:
    def __init__(self):
        self.files = {}

    def save_small_file(self, file_content, bucket_name, key, disable_cache=False):
        self.files[key] = file_content

    def read_file(self, bucket, key):
        return self.files[key]

    def delete_file(self, bucket, key):
        del self.files[key]


class Cache:
    """As much of CacheManager as the function YAML cache uses."""

    def __init__(self):
        self.values = {}

    async def read_through(self, key, load, *, ttl):
        if key not in self.values:
            self.values[key] = await load()
        return self.values[key]

    @contextlib.asynccontextmanager
    async def invalidating(self, key):
        self.values.pop(key, None)
        yield


# --- Datasources ----------------------------------------------------------------


def datasource(add, namespace, is_original, host):
    config = {
        'host': host,
        'port': 5432,
        'database': 'db',
        'user': 'u',
        'password': 'p',
    }
    return add(
        Datasource,
        namespace,
        id=ID,
        is_original=is_original,
        name=host,
        type='postgres',
        config=config,
    )


@pytest.fixture
async def datasources(add):
    await datasource(add, 'home', True, 'original')
    await datasource(add, 'a', False, 'copy')


@pytest.fixture
def repository(db_client):
    return SQLAlchemyRepository(Datasource, db_client)


def request():
    return SimpleNamespace(state=SimpleNamespace(session=SimpleNamespace(role_id='r')))


async def test_updating_a_copy_leaves_the_original(datasources, repository, rows):
    with (
        use_scope(A),
        patch.object(datasource_controller, 'invalidate_datasources_cache'),
        # The names of the namespaces come from a container that is not wired here.
        patch.object(
            datasource_controller, 'with_namespace_name', AsyncMock(return_value={})
        ),
    ):
        response = await datasource_controller.update_datasource(
            request(),
            str(ID),
            datasource_controller.UpdateDatasourcePayload(name='renamed'),
            response_formatter=ResponseFormatter(),
            datasource_repository=repository,
            cache_manager=None,
            secret_cipher=SecretCipher(enabled=False),
        )
    assert response.status_code == 200
    names = {ns: row.name for ns, row in (await rows(Datasource, id=ID)).items()}
    assert names == {'home': 'original', 'a': 'renamed'}


async def test_deleting_a_copy_twice_leaves_the_original(datasources, repository, rows):
    async def delete():
        response = await datasource_controller.delete_datasource(
            request(),
            str(ID),
            response_formatter=ResponseFormatter(),
            datasource_repository=repository,
            cache_manager=None,
        )
        return response.status_code

    with (
        use_scope(A),
        patch.object(datasource_controller, 'invalidate_datasources_cache'),
    ):
        assert [await delete(), await delete()] == [200, 404]
    assert set(await rows(Datasource, id=ID)) == {'home'}


async def test_the_result_cache_is_per_copy(add, repository):
    async def cache_key():
        loaded = []
        _, config = await datasource_services.get_datasource_config(
            str(ID),
            datasource_repository=repository,
            secret_cipher=SecretCipher(enabled=False),
            application_bucket='own',
            on_loaded=loaded.append,
        )
        return config.host, generate_cache_key(
            'q', str(ID), namespace_id=loaded[0].namespace_id
        )

    await datasource(add, 'home', True, 'original')
    with use_scope(A):
        before = await cache_key()
        await datasource(add, 'a', False, 'copy')
        after = await cache_key()
    assert (before[0], after[0]) == ('original', 'copy')
    assert before[1] != after[1]


@pytest.fixture
def plugin():
    """The query routes, on a datasource that is ``home``'s original unless the
    scope is ``a``, which has a copy."""

    async def config(datasource_id, on_loaded):
        copied = current_scope().active == 'a'
        on_loaded(
            SimpleNamespace(
                namespace_id='a' if copied else 'home', is_original=not copied
            )
        )
        return DataSourceType.POSTGRES, PostgresConfig('h', 5432, 'db', 'u', 'p')

    result = {'q': {'status': 'success', 'error': None, 'result': [{'n': 1}]}}
    with (
        patch.object(user_utils, 'check_is_admin', AsyncMock(return_value=True)),
        patch.object(legacy_resolver, '_flag_enabled', return_value=False),
        patch.object(datasource_controller, 'get_datasource_config', config),
        patch.object(datasource_controller, 'DatasourcePlugin') as plugin_class,
    ):
        plugin_class.return_value.execute_dynamic_query = AsyncMock(return_value=result)
        yield plugin_class.return_value


def query_arguments(cache_manager):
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
    return {
        'request': request,
        'datasource_id': str(ID),
        'query_id': 'q',
        'filter': None,
        'offset': 0,
        'limit': 10,
        'dynamic_query_params': None,
        'response_formatter': ResponseFormatter(),
        'dynamic_query_yaml_service': Mock(
            get_dynamic_yaml_query=AsyncMock(return_value=([{'id': 'q'}], 'q'))
        ),
        'cache_manager': cache_manager,
        'force_fetch': 0,
    }


async def test_a_copy_is_not_served_the_originals_cached_result(plugin):
    cached = {}
    cache_manager = Mock(
        get_str=Mock(side_effect=cached.get),
        add=Mock(side_effect=lambda key, value, **_: cached.update({key: value})),
    )

    for scope, runs in ((HOME, 1), (HOME, 1), (A, 2)):
        with use_scope(scope):
            await datasource_controller.execute_dynamic_query(
                **query_arguments(cache_manager)
            )
        assert plugin.execute_dynamic_query.await_count == runs


async def test_a_copys_export_is_in_its_namespaces_folder(plugin):
    storage = Mock(
        list_files=Mock(return_value=([], None)),
        generate_presigned_url=Mock(return_value='https://signed'),
        open_text_writer=Mock(return_value=contextlib.nullcontext(Mock())),
    )
    cache_manager = Mock(add=Mock(return_value=True))

    for scope, folder in (
        (HOME, f'dynamic_query_exports/{ID}/'),
        (A, f'namespaces/a/dynamic_query_exports/{ID}/'),
    ):
        with use_scope(scope):
            response = await datasource_controller.export_dynamic_query_csv(
                **query_arguments(cache_manager),
                cloud_storage_manager=storage,
                config={'storage': {'application_bucket': 'own'}},
            )
        assert response.status_code == 200
        key = storage.open_text_writer.call_args.kwargs['key']
        assert key.startswith(folder)


# --- Dynamic queries ------------------------------------------------------------


@pytest.fixture
def queries(db_client):
    return DynamicQueryService(
        Storage(), SQLAlchemyRepository(DynamicQueryYaml, db_client), 'own'
    )


def yaml_query(text):
    return {'id': 'q', 'name': text, 'queries': [{'id': '1', 'query': text}]}


async def read(queries, scope):
    with use_scope(scope):
        return (await queries.get_dynamic_yaml_query(str(ID), 'q'))[1]


@pytest.fixture
async def stored(datasources, queries):
    for scope, text in ((HOME, 'original'), (A, 'copy')):
        with use_scope(scope):
            await queries.store_yaml_to_bucket(yaml_query(text), str(ID))


async def test_each_copy_has_its_own_queries(stored, queries):
    assert await read(queries, A) == 'copy'
    assert await read(queries, HOME) == 'original'
    assert await read(queries, B) == 'original'
    assert sorted(queries.cloud_storage_manager.files) == [
        f'dynamic_query/v2/{ID}/q.yaml',
        f'namespaces/a/dynamic_query/v2/{ID}/q.yaml',
    ]
    with use_scope(A):
        listed = await queries.retrive_dynamic_query_yaml(str(ID))
    assert listed['total_count'] == 1
    assert listed['yamls'][0]['version'] == 'v2'
    assert listed['yamls'][0]['full_path'].startswith('namespaces/a/')


async def test_deleting_a_copys_query_twice_leaves_the_originals(stored, queries, rows):
    with use_scope(A):
        await queries.delete_dynamic_query(str(ID), 'q')
        with pytest.raises(ResourceNotFound):
            await queries.delete_dynamic_query(str(ID), 'q')
    assert set(await rows(DynamicQueryYaml, name='q')) == {'home'}
    assert await read(queries, HOME) == 'original'


async def test_a_namespace_without_a_copy_cannot_change_the_original(stored, queries):
    with use_scope(B):
        with pytest.raises(ResourceNotFound):
            await queries.delete_dynamic_query(str(ID), 'q')
        with pytest.raises(ResourceNotFound):
            await queries.store_yaml_to_bucket(yaml_query('b'), str(ID))
    assert await read(queries, HOME) == 'original'


# --- Audit logs -----------------------------------------------------------------


@pytest.fixture
def audit_logs(db_client):
    return SQLAlchemyRepository(DatasourceAuditLog, db_client)


async def listed(audit_logs, scope):
    with use_scope(scope):
        response = await datasource_audit_controller.list_datasource_audit_logs(
            request=SimpleNamespace(query_params=QueryParams('')),
            datasource_id=str(ID),
            batch_id=None,
            table_name=None,
            operation=None,
            user_id=None,
            request_id=None,
            filter=None,
            from_date=None,
            to_date=None,
            offset=0,
            limit=50,
            response_formatter=ResponseFormatter(),
            audit_log_repository=audit_logs,
        )
    logs = json.loads(response.body)['data']['logs']
    return sorted(log['user_id'] for log in logs)


async def test_the_audit_trail_of_a_copy_is_its_own(datasources, add, audit_logs):
    for user, namespace in (('old', None), ('at-home', 'home'), ('in-a', 'a')):
        await add(DatasourceAuditLog, namespace, datasource_id=ID, user_id=user)

    assert await listed(audit_logs, A) == ['in-a']
    assert await listed(audit_logs, whole_deployment()) == ['at-home', 'old']


async def test_a_change_is_recorded_for_the_copy_that_was_meant(
    datasources, audit_logs
):
    service = DatasourceAuditService(audit_logs)
    for scope, namespace in ((A, 'a'), (B, 'home'), (whole_deployment(), 'home')):
        with use_scope(scope):
            assert await service._namespace_of(ID) == namespace


# --- Functions ------------------------------------------------------------------


@pytest.fixture
def functions(db_client):
    storage = Storage()
    storage.files = {
        f'message_processors/v1/{ID}.yaml': b'original',
        f'message_processors/v1/{ID}-a.yaml': b'copy',
    }
    return MessageProcessorService(
        storage,
        SQLAlchemyRepository(MessageProcessors, db_client),
        'http://hermes',
        'own',
        cache_manager=Cache(),
    )


def function(add, namespace, is_original, source):
    return add(
        MessageProcessors,
        namespace,
        id=ID,
        is_original=is_original,
        name='fn',
        source=source,
    )


async def yaml_of(functions, scope):
    with use_scope(scope):
        processor = await functions.get_message_processor(id=ID)
        return await functions.get_message_processor_yaml_content(processor)


async def test_a_function_copied_while_its_yaml_is_cached(add, functions):
    await function(add, 'home', True, f'{ID}.yaml')
    assert await yaml_of(functions, A) == 'original'
    await function(add, 'a', False, f'{ID}-a.yaml')
    assert await yaml_of(functions, A) == 'copy'
    assert await yaml_of(functions, HOME) == 'original'


async def test_changing_a_copy_of_a_function_leaves_the_original(add, functions, rows):
    await function(add, 'home', True, f'{ID}.yaml')
    await function(add, 'a', False, f'{ID}-a.yaml')
    files = functions.cloud_storage_manager.files

    with use_scope(A):
        processor = await functions.get_message_processor(id=ID, changing=True)
        await functions.update_message_processor(processor, {'description': 'new'})
        assert await functions.delete_message_processor(ID)
        assert not await functions.delete_message_processor(ID)

    left = await rows(MessageProcessors, id=ID)
    assert set(left) == {'home'} and left['home'].description is None
    assert list(files) == [f'message_processors/v1/{ID}.yaml']


# --- OAuth apps -----------------------------------------------------------------


class Providers:
    """As the mailer factory: the first one built for a key is the one kept."""

    def __init__(self):
        self.cached = {}

    def get_provider(self, key, provider_type, config):
        return self.cached.setdefault(key, config['client_secret'])

    def update_provider(self, key, provider_type, config):
        self.cached[key] = config['client_secret']

    def remove_provider(self, key):
        self.cached.pop(key, None)


@pytest.fixture
def apps(db_client):
    cipher = Mock(
        encrypt_for_storage=Mock(side_effect=lambda value: value),
        decrypt_from_storage=Mock(side_effect=lambda value: value),
    )
    service = OAuthAppService(SQLAlchemyRepository(OAuthApp, db_client), cipher)
    service._factory = Providers()
    return service


def oauth_app(add, namespace, is_original, secret):
    return add(
        OAuthApp,
        namespace,
        id=ID,
        is_original=is_original,
        name='mail',
        provider='gmail',
        config={'client_id': 'c', 'redirect_uri': 'https://r'},
        encrypted_client_secret=secret,
    )


async def provider_of(apps, scope):
    with use_scope(scope):
        app = await apps._require_app(ID)
        return await apps.get_provider_for_app(app)


async def test_a_copy_of_an_app_has_its_own_provider(add, apps):
    await oauth_app(add, 'home', True, 'original')
    assert await provider_of(apps, A) == 'original'
    await oauth_app(add, 'a', False, 'copy')
    assert await provider_of(apps, A) == 'copy'
    assert await provider_of(apps, HOME) == 'original'


async def test_changing_a_copy_of_an_app_leaves_the_original(add, apps, rows):
    await oauth_app(add, 'home', True, 'original')
    await oauth_app(add, 'a', False, 'copy')
    assert await provider_of(apps, HOME) == 'original'

    with use_scope(A):
        await apps.update_app(ID, description='new')
        await apps.set_enabled(ID, False)
        await apps.delete_app(ID)
        with pytest.raises(OAuthAppNotFound):
            await apps.delete_app(ID)

    left = await rows(OAuthApp, id=ID)
    assert left['a'].is_deleted and left['a'].description == 'new'
    original = left['home']
    assert (original.name, original.description) == ('mail', None)
    assert original.is_enabled and not original.is_deleted
    assert list(apps._factory.cached.values()) == ['original']


async def test_the_app_of_a_connection_is_the_one_in_its_namespace(add, db_client):
    await oauth_app(add, 'home', True, 'original')
    await oauth_app(add, 'a', False, 'copy')
    service = object.__new__(EmailConnectionService)
    service._apps = SQLAlchemyRepository(OAuthApp, db_client)

    # Whoever asks: a callback or a renewal has no namespace of its own.
    with use_scope(whole_deployment()):
        for namespace, secret in (('a', 'copy'), ('home', 'original')):
            connection = SimpleNamespace(oauth_app_id=ID, namespace_id=namespace)
            app = await service._require_app(connection)
            assert app.encrypted_client_secret == secret

    enforcement.configure('enforce')
    with use_scope(A):
        app = await service._resolve_app_for_provider('gmail', ID)
        assert app.encrypted_client_secret == 'copy'


async def test_an_app_name_is_taken_only_in_its_namespace(add, apps):
    config = {'client_id': 'c', 'client_secret': 's', 'redirect_uri': 'https://r'}
    await oauth_app(add, 'home', True, 'original')

    # With enforcement off, a new app goes to `default`.
    with use_scope(whole_deployment()):
        await apps.create_app('mail', 'gmail', config)
        with pytest.raises(ValueError, match='already exists'):
            await apps.create_app('mail', 'gmail', config)


async def test_a_function_name_is_looked_up_in_one_namespace(add, db_client):
    functions = MessageProcessorService(
        Mock(read_file=AsyncMock()),
        SQLAlchemyRepository(MessageProcessors, db_client),
        'http://hermes',
        'own',
    )
    await function(add, 'home', True, f'{ID}.yaml')
    assert await functions.get_message_processor(name='fn', namespace_id='home')
    assert not await functions.get_message_processor(name='fn', namespace_id='a')
