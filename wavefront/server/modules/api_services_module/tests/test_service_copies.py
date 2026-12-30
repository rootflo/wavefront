"""One API service id and one secret id in two namespaces.

``ns-b`` has the originals and ``ns-a`` the copies, with other contents, so that
code that takes the original fails here. The other namespace is asked first
where something is kept, so that it is warm.
"""

import json
import uuid
from unittest.mock import Mock

import flo_lib.http as flo_http
import httpx
import pytest
import yaml
from api_services_module.config.registry import ServiceRegistry
from api_services_module.core import router as router_module
from api_services_module.core.manager import ApiServicesManager
from api_services_module.core.proxy import ApiProxy
from api_services_module.core.router import ProxyRouter
from api_services_module.pipeline.stages import RequestSenderStage
from api_services_module.secrets import secret_controller
from api_services_module.secrets.secret_store_service import (
    SecretNotFound,
    SecretStoreService,
)
from api_services_module.utils.api_change_processor import ApiChangeProcessor
from authz_module import enforcement
from authz_module.scope import narrowed_to, use_scope
from common_module.response_formatter import ResponseFormatter
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.secret import Secret
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from fastapi import FastAPI
from fastapi import HTTPException
from flo_testing import add_async_cache_methods
from starlette.routing import compile_path

A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
TOKEN_ID = uuid.uuid4()
ORIGINAL_FILE = 'api_services/crm.yaml'
COPY_FILE = 'namespaces/ns-a/api_services/crm.yaml'


def definition(host, apis):
    return yaml.safe_dump(
        {
            'service': {
                'id': 'crm',
                'base_url': f'https://{host}.test',
                'auth': {'id': 'x', 'type': 'bearer', 'token': '${secrets.TOKEN}'},
                'apis': [
                    {'id': id, 'path': path, 'backend_path': back, 'method': 'GET'}
                    for id, path, back in apis
                ],
            }
        }
    )


OF_B = definition(
    'b',
    [
        ('fetch-user', '/users/{id}', '/b/users/{id}'),
        ('me', '/users/me', '/b/me'),
        ('report', '/reports', '/b/reports'),
    ],
)
OF_A = definition('a', [('get-user', '/users/{user}', '/a/users/{user}')])


class Storage:
    def __init__(self):
        self.files = {}

    def save_small_file(self, file_content, bucket_name, key, content_type):
        self.files[key] = file_content

    def read_file(self, bucket_name, file_path):
        return self.files[file_path]

    def delete_file(self, bucket_name, file_path):
        del self.files[file_path]


def cache():
    kept = {}
    manager = Mock()
    manager.get_str.side_effect = kept.get
    manager.add.side_effect = lambda key, value, *_: kept.update({key: value})
    manager.remove.side_effect = lambda key: kept.pop(key, None)
    return add_async_cache_methods(manager)


class Rows(SQLAlchemyRepository):
    """Fills in the namespace, as the database guard of a server does."""

    async def create(self, **values):
        values.setdefault('namespace_id', enforcement.namespace_of_new_row())
        return await super().create(**values)


class Deployment:
    """What the pods share: database, storage and cache."""

    def __init__(self, db_client):
        self.rows = Rows(ApiServices, db_client)
        self.secret_rows = Rows(Secret, db_client)
        self.storage = Storage()
        self.cache = cache()

    def pod(self):
        manager = ApiServicesManager(
            self.rows,
            self.storage,
            self.cache,
            {'storage': {'application_bucket': 'bucket'}},
        )
        secrets = SecretStoreService(self.secret_rows, SecretCipher(enabled=False))
        registry = ServiceRegistry(manager, secrets)
        return ApiProxy(registry, manager, Mock(), secrets)

    async def add_service(self, namespace_id, is_original, content):
        path = ORIGINAL_FILE if is_original else COPY_FILE
        self.storage.files[path] = content.encode()
        await self.rows.create(
            id='crm',
            namespace_id=namespace_id,
            is_original=is_original,
            service_def_path=path,
        )

    async def add_secret(self, namespace_id, is_original, value):
        await self.secret_rows.create(
            id=TOKEN_ID,
            name='TOKEN',
            value=value,
            namespace_id=namespace_id,
            is_original=is_original,
        )


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.fixture
def backend(monkeypatch):
    sent = []

    async def send(_stage, request):
        sent.append(request)
        return flo_http.Response(200, json={})

    monkeypatch.setattr(RequestSenderStage, '_send_with_retry', send)
    return sent


@pytest.fixture
async def deployment(db_client, test_session):
    async with test_session() as session:
        session.add_all(
            [Namespace(id='ns-a', name='a'), Namespace(id='ns-b', name='b')]
        )
        await session.commit()
    deployment = Deployment(db_client)
    await deployment.add_secret('ns-b', True, 'b-value')
    await deployment.add_secret('ns-a', False, 'a-value')
    return deployment


@pytest.fixture
async def both(deployment):
    await deployment.add_service('ns-b', True, OF_B)
    await deployment.add_service('ns-a', False, OF_A)
    proxy = deployment.pod()
    await proxy.service_registry.load_from_db()
    # In a server the proxy is made after the load, and this happens then.
    proxy._initialize_auth_manager()
    return deployment, proxy


async def call(proxy, scope, api_id, backend):
    with use_scope(scope):
        await proxy.process_request('crm', api_id, path_params={'id': '1', 'user': '1'})
    request = backend[-1]
    return request['url'], request['headers']['Authorization']


def client(proxy):
    router = ProxyRouter(proxy, proxy.service_registry, ResponseFormatter())
    app = FastAPI()
    app.include_router(router.get_router())
    # So that routes which are removed or added later are the app's too.
    router.set_app(app, prefix='')
    return router, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://floware'
    )


async def post(http, scope, path):
    with use_scope(scope):
        return await http.post(f'/v1/api-services/crm/apis/v1{path}')


async def test_each_namespace_is_served_by_its_own_copy(both, backend):
    _, proxy = both
    of_b = ('https://b.test/b/users/1', 'Bearer b-value')

    assert await call(proxy, B, 'fetch-user', backend) == of_b
    assert await call(proxy, A, 'get-user', backend) == (
        'https://a.test/a/users/1',
        'Bearer a-value',
    )
    # Without a namespace it is the original.
    assert await call(proxy, None, 'fetch-user', backend) == of_b
    with use_scope(A):
        assert proxy.get_service_info('crm')['namespace_id'] == 'ns-a'
        listed = proxy.get_all_services_info()['services']
    assert {info['namespace_id'] for info in listed} == {'ns-a', 'ns-b'}


async def test_the_apis_are_those_of_the_callers_copy(both, backend):
    _, proxy = both
    _, http = client(proxy)

    assert (await post(http, B, '/users/me')).status_code == 200
    assert backend[-1]['url'] == 'https://b.test/b/me'

    # Only B has the route, but A's own `/users/{user}` matches it.
    assert (await post(http, A, '/users/me')).status_code == 200
    assert backend[-1]['url'] == 'https://a.test/a/users/me'

    hidden = await post(http, A, '/reports')
    missing = await post(http, A, '/nothing')
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()


async def test_a_path_is_compiled_once(both, backend, monkeypatch):
    _, proxy = both
    _, http = client(proxy)
    compiled = []

    def counted(pattern):
        compiled.append(pattern)
        return compile_path(pattern)

    monkeypatch.setattr(router_module, 'compile_path', counted)
    router_module._path_regex.cache_clear()

    for _ in range(3):
        assert (await post(http, B, '/reports')).status_code == 200

    assert len(compiled) == len(set(compiled)) > 0


async def test_asking_for_another_namespaces_service_disturbs_nothing(
    deployment, backend
):
    await deployment.add_service('ns-b', True, OF_B)
    proxy = deployment.pod()
    await proxy.service_registry.load_from_db()
    enforcement.configure('enforce')
    await call(proxy, B, 'fetch-user', backend)
    kept = proxy.pipeline_cache.get_pipeline('crm', 'fetch-user', 'v1', 'ns-b')
    assert kept is not None

    with use_scope(A), pytest.raises(HTTPException) as hidden:
        await proxy.process_request('crm', 'fetch-user', path_params={'id': '1'})

    assert hidden.value.status_code == 404
    again = proxy.pipeline_cache.get_pipeline('crm', 'fetch-user', 'v1', 'ns-b')
    assert again is kept


async def test_a_copy_this_pod_has_not_heard_of_is_found(deployment, backend):
    await deployment.add_service('ns-b', True, OF_B)
    proxy = deployment.pod()
    await proxy.service_registry.load_from_db()
    await deployment.add_service('ns-a', False, OF_A)
    enforcement.configure('enforce')

    assert await call(proxy, A, 'get-user', backend) == (
        'https://a.test/a/users/1',
        'Bearer a-value',
    )


async def test_updating_the_copy_leaves_the_original(both, backend):
    deployment, proxy = both
    await call(proxy, B, 'fetch-user', backend)
    changed = definition('a2', [('get-user', '/users/{user}', '/a/users/{user}')])

    with use_scope(A):
        await proxy.update_api_services('crm', changed)

    assert deployment.storage.files[COPY_FILE] == changed.encode()
    assert deployment.storage.files[ORIGINAL_FILE] == OF_B.encode()
    url, _ = await call(proxy, A, 'get-user', backend)
    assert url == 'https://a2.test/a/users/1'
    url, _ = await call(proxy, B, 'fetch-user', backend)
    assert url == 'https://b.test/b/users/1'
    message = proxy.api_change_publisher.publish_message.call_args.args[0]
    assert message.metadata == {'namespace_id': 'ns-a'}


async def test_deleting_the_copy_twice_leaves_the_original(both, backend):
    deployment, proxy = both
    router, http = client(proxy)

    with use_scope(A):
        await proxy.delete_api_services('crm')
        router.reload_service_routes('crm')
        with pytest.raises(HTTPException) as again:
            await proxy.delete_api_services('crm')

    assert again.value.status_code == 404
    assert deployment.storage.files == {ORIGINAL_FILE: OF_B.encode()}
    [left] = await deployment.rows.find_copies('crm')
    assert left.namespace_id == 'ns-b'
    assert (await post(http, B, '/reports')).status_code == 200


async def test_the_last_copy_takes_its_routes_with_it(both):
    _, proxy = both
    router, http = client(proxy)

    for scope in (A, B):
        with use_scope(scope):
            await proxy.delete_api_services('crm')
            router.reload_service_routes('crm')

    for routes in (router.router.routes, router.app.router.routes):
        names = [getattr(route, 'name', '') for route in routes]
        assert not [name for name in names if name.startswith('proxy_')]
    assert (await post(http, B, '/reports')).status_code == 404


async def test_a_new_copy_is_seen_while_the_id_is_cached(deployment, backend):
    await deployment.add_secret('default', False, 'original-value')
    await deployment.add_service('default', True, OF_B)
    proxy, other_pod = deployment.pod(), deployment.pod()
    for pod in (proxy, other_pod):
        await pod.service_registry.load_from_db()
        url, _ = await call(pod, A, 'fetch-user', backend)
        assert url == 'https://b.test/b/users/1'

    enforcement.configure('enforce')
    with use_scope(A):
        await proxy.create_api_services(OF_A)
    message = proxy.api_change_publisher.publish_message.call_args.args[0]
    processor = ApiChangeProcessor(client(other_pod)[0])
    await processor.process_message(
        json.dumps(
            {
                'service_id': message.service_id,
                'operation': message.operation,
                'metadata': message.metadata,
            }
        )
    )

    for pod in (proxy, other_pod):
        url, _ = await call(pod, A, 'get-user', backend)
        assert url == 'https://a.test/a/users/1'
    original, new = sorted(
        await deployment.rows.find_copies('crm'), key=lambda row: not row.is_original
    )
    assert (new.namespace_id, new.is_original) == ('ns-a', False)
    assert deployment.storage.files[ORIGINAL_FILE] == OF_B.encode()


async def test_a_deletion_that_names_no_namespace_keeps_what_has_a_row(both):
    deployment, proxy = both
    router, _ = client(proxy)
    await deployment.rows.delete_all(id='crm', namespace_id='ns-a')

    await ApiChangeProcessor(router).process_message(
        json.dumps({'service_id': 'crm', 'operation': 'delete', 'metadata': {}})
    )

    [copy] = proxy.service_registry.copies_of('crm')
    assert copy.namespace_id == 'ns-b'


async def test_a_copy_that_was_moved_leaves_its_old_namespace(both):
    deployment, proxy = both
    await deployment.rows.delete_all(id='crm', namespace_id='ns-a')

    await proxy.reload_everywhere('crm')

    assert [c.namespace_id for c in proxy.service_registry.copies_of('crm')] == ['ns-b']


async def test_a_broken_copy_does_not_get_the_originals(deployment, backend):
    await deployment.add_service('ns-b', True, OF_B)
    await deployment.add_service('ns-a', False, 'service:\n  id: crm\n')
    proxy = deployment.pod()
    await proxy.service_registry.load_from_db()

    with use_scope(A):
        assert proxy.service_registry.get_service('crm') is None
        response = await proxy.process_request(
            'crm', 'fetch-user', path_params={'id': '1'}
        )

    assert response.http_status_code == 500
    assert backend == []
    url, _ = await call(proxy, B, 'fetch-user', backend)
    assert url == 'https://b.test/b/users/1'


async def test_a_secret_means_only_the_services_of_its_namespace(both):
    _, proxy = both
    store, registry = proxy.secret_store, proxy.service_registry
    with use_scope(B):
        of_b = await store.get(TOKEN_ID)
    with use_scope(A):
        of_a = await store.get(TOKEN_ID)

    for secret, namespace in ((of_b, 'ns-b'), (of_a, 'ns-a')):
        assert secret['namespace_id'] == namespace
        assert await secret_controller._services_using(secret, registry, store) == [
            (namespace, 'crm')
        ]


async def test_a_secret_copy_is_changed_and_deleted_alone(deployment):
    proxy = deployment.pod()
    store = proxy.secret_store

    with use_scope(A):
        await store.update(TOKEN_ID, value='new')
    values = {s.namespace_id: s.value for s in await deployment.secret_rows.find()}
    assert values == {'ns-a': 'new', 'ns-b': 'b-value'}

    with use_scope(A):
        await store.delete(TOKEN_ID)
        with pytest.raises(SecretNotFound):
            await store.delete(TOKEN_ID)
    [left] = await deployment.secret_rows.find_copies(TOKEN_ID)
    assert left.namespace_id == 'ns-b'


async def test_a_secret_name_is_taken_per_namespace(deployment):
    enforcement.configure('enforce')
    store = deployment.pod().secret_store
    with use_scope(B):
        await store.create('OTHER', 'b')

    with use_scope(A):
        assert (await store.create('OTHER', 'a'))['namespace_id'] == 'ns-a'
        with pytest.raises(ValueError, match='already exists'):
            await store.create('OTHER', 'a')
