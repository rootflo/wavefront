"""All of floware, with an in-memory outside world, for ``test_routes_*``.

The real routers, middlewares, services and database checks. Replaced: Redis, the
bucket, KMS, queues, customers' datasources and everything reached over HTTP. Those
fakes say whose credentials and hosts they were called with, so a call that uses
another namespace's things shows up in ``Outside.calls``.
"""

import asyncio
import io
import json
import os
import re
import uuid
from contextlib import ExitStack, asynccontextmanager, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import flo_lib.http as httpx
import httpx2
from authz_module import AuthzProvider, Decision, service_principal, user_principal
from authz_module import provider as authz_provider
from authz_module.authn.secret_access import grant_secret_access
from authz_module.default import DefaultAuthorizer
from authz_module.scope import system_scope
from authz_module.testing import StaticAuthenticator
from datasource.types import DataSourceABC
from dependency_injector import providers
from fastapi import FastAPI
from flo_cloud._types import FolderListing, StorageObject
from flo_cloud.exceptions import CloudStorageFileNotFoundError
from flo_cloud.postgres import RowMutationResult
from flo_testing.authz import SERVICE_IMPORT_ENV
from namespace_seeds import BUCKET, ROLE_ID, SESSION_ID, USER_ID, seal

ENV = {
    **SERVICE_IMPORT_ENV,
    'APPLICATION_BUCKET': BUCKET,
    'CALL_PROCESSING_BASE_URL': 'https://calls.example',
    'CELERY_MAX_QUEUE_DEPTH': '0',  # no queue to measure
    'DATASOURCE_AUDIT_ENABLED_FLAG': 'true',
    'DATASOURCE_CHANGE_NOTIFICATION_FLAG': 'true',
    'EXOTEL_APP_ID': 'exotel',
    'FLOWARE_BASE_URL': 'https://floware.example',
    'HERMES_URL': 'https://hermes.example',
    'INFERENCE_SERVICE_URL': 'https://inference.example',
    'WEBRTC_SIGNALING_VIA_FLOWARE': 'true',
    'WEB_URL': 'https://web.example',
}

USER = user_principal(USER_ID, role_id=ROLE_ID, session_id=SESSION_ID)
SERVICE = service_principal('passthrough')


class Cache:
    """Redis as the app sees it: keeps everything, for everyone."""

    def __init__(self):
        self.values = {}
        self.published = []

    def add(self, key, value, expiry=3600, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = value if isinstance(value, (str, bytes)) else str(value)
        return True

    def get_str(self, key, default=None):
        return self.values.get(key, default)

    def get_int(self, key, default=0):
        return int(self.values.get(key, default))

    def pop_str(self, key, default=None):
        return self.values.pop(key, default)

    def incr_with_expiry(self, key, expiry):
        self.values[key] = str(self.get_int(key) + 1)
        return int(self.values[key])

    def remove(self, key):
        return self.values.pop(key, None) is not None

    def invalidate_query(self, pattern):
        found = [
            key
            for key in self.values
            if re.fullmatch(re.escape(pattern).replace(r'\*', '.*'), key)
        ]
        for key in found:
            del self.values[key]
        return len(found)

    def publish(self, channel, message):
        self.published.append((channel, message))
        return 1

    async def aget_str(self, key, default=None, **_):
        return self.get_str(key, default)

    async def aadd(self, key, value, expiry=3600, nx=False, **_):
        return self.add(key, value, expiry, nx)

    async def aremove(self, key, **_):
        return self.remove(key)

    try_aget_str, try_aadd, try_aremove = aget_str, aadd, aremove

    async def read_through(self, key, loader, *, ttl):
        if key not in self.values:
            value = await loader()
            if value is None:
                return None
            self.values[key] = value
        return self.values[key]

    @asynccontextmanager
    async def invalidating(self, *keys):
        for key in keys:
            self.remove(key)
        yield
        for key in keys:
            self.remove(key)


class Bucket:
    """Object storage. One for the whole test: every bucket is in ``files``."""

    def __init__(self, files):
        self.files = files

    def __call__(self, *_, **__):
        # Stands in for the class too, for datasources that bring their own bucket.
        return self

    def read_file(self, bucket_name, file_path):
        try:
            return self.files[bucket_name, file_path]
        except KeyError:
            raise CloudStorageFileNotFoundError(bucket_name, file_path) from None

    def read_file_with_content_type(self, bucket_name, file_path):
        return self.read_file(bucket_name, file_path), None

    def download_to_file(self, bucket_name, file_path, dest):
        dest.write(self.read_file(bucket_name, file_path))

    def save_small_file(self, file_content, bucket_name, key, *_, **__):
        self.files[bucket_name, key] = file_content

    @contextmanager
    def open_text_writer(self, bucket_name, key, content_type=None):
        written = io.StringIO()
        yield written
        self.files[bucket_name, key] = written.getvalue().encode()

    def delete_file(self, bucket_name, file_path):
        self.files.pop((bucket_name, file_path), None)

    def list_files(self, bucket_name, prefix='', page_size=50, page_number=1):
        keys = [k for b, k in self.files if b == bucket_name and k.startswith(prefix)]
        return keys, False

    def list_folder(self, bucket_name, prefix='', page_size=100, page_token=None):
        rest = [k[len(prefix) :] for k in self.list_files(bucket_name, prefix)[0]]
        folders = sorted({f'{prefix}{r.split("/")[0]}/' for r in rest if '/' in r})
        files = [StorageObject(prefix + r) for r in rest if r and '/' not in r]
        return FolderListing(folders=folders, files=files, next_page_token=None)

    def generate_presigned_url(self, bucket_name, key, *_, **__):
        return f'https://signed.example/{bucket_name}/{key}'

    def file_protocol(self):
        return 's3'

    def get_bucket_key(self, value):
        bucket, _, key = value.split('://', 1)[1].partition('/')
        return bucket, key


class Kms:
    def encrypt(self, plaintext):
        return seal(plaintext).encode()

    def decrypt(self, ciphertext):
        return self.decrypt_from_storage(ciphertext.decode()).encode()

    def encrypt_for_storage(self, plaintext):
        return None if plaintext is None else seal(plaintext)

    def decrypt_from_storage(self, stored):
        return None if stored is None else stored.removeprefix('sealed:')[::-1]


class Who(StaticAuthenticator):
    """A user, or a service of ours, which may read secrets."""

    async def authenticate(self, conn):
        if self.principal is SERVICE:
            grant_secret_access(conn)
        return self.principal


class Admin(DefaultAuthorizer):
    """The real rules, for an admin. Without ``all_namespaces`` they may still call
    every route, but only for one namespace at a time, and with ``only`` just for
    those. That is what a provider such as flo-iam decides, by id."""

    all_namespaces = True
    only = None

    async def authorize(self, principal, action, resource, ctx):
        if action == 'namespaces:UseAllNamespaces' and not self.all_namespaces:
            return Decision.deny()
        if action == 'namespaces:UseNamespace' and self.only is not None:
            return Decision(resource.id in self.only)
        return await super().authorize(principal, action, resource, ctx)


class Outside:
    """Everything that leaves the app, as text."""

    def __init__(self):
        self.calls = []
        # What the model answers first, when not with plain text.
        self.tool_calls = []
        # floware itself, which agents' tools call over HTTP.
        self.floware = None

    def log(self, *what):
        self.calls.append(' '.join(map(str, what)))

    # Over HTTP

    def answer(self, request, body):
        """Answers what the callers need, and names the host that was called."""
        url, host = str(request.url), request.url.host
        self.log(request.method, url, dict(request.headers), body)
        if url.endswith('/chat/completions'):
            text = json.dumps({'answer': f'from {host}'})
            if '"tools"' in body:
                # Without these words an agent with tools asks forever.
                text = 'Final Answer: ' + text
            message = {'role': 'assistant', 'content': text}
            if self.tool_calls:
                name, arguments = self.tool_calls.pop(0)
                call = {'name': name, 'arguments': json.dumps(arguments)}
                message = {
                    'role': 'assistant',
                    'content': None,
                    'tool_calls': [{'id': '1', 'type': 'function', 'function': call}],
                }
            if '"stream":true' in body.replace(' ', ''):
                chunk = {
                    'id': 'x',
                    'object': 'chat.completion.chunk',
                    'created': 1,
                    'model': 'm',
                    'choices': [
                        {'index': 0, 'delta': message, 'finish_reason': 'stop'}
                    ],
                }
                return httpx.Response(
                    200,
                    headers={'content-type': 'text/event-stream'},
                    text=f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n',
                )
            return httpx.Response(
                200,
                json={
                    'id': 'x',
                    'object': 'chat.completion',
                    'created': 1,
                    'model': 'm',
                    'choices': [
                        {'index': 0, 'message': message, 'finish_reason': 'stop'}
                    ],
                    'usage': {
                        'prompt_tokens': 1,
                        'completion_tokens': 1,
                        'total_tokens': 2,
                    },
                },
            )
        if url.endswith('/api/webrtc/rooms'):
            return httpx.Response(201, json={'room_id': 'room', 'asked': body})
        return httpx.Response(200, json={'from': host})

    async def handle_async(self, request):
        if request.url.host == 'floware.example':
            return await self.floware.handle_async_request(request)
        body = (await request.aread()).decode(errors='replace')
        return self._for(request, body)

    def handle_sync(self, request):
        return self._for(request, request.read().decode(errors='replace'))

    def _for(self, request, body):
        response = self.answer(request, body)
        response.request = request
        return response

    # Without HTTP

    def add_message(self, message_body):
        self.log('queue', message_body)
        return 'message-1'

    def send_task(self, name, **kwargs):
        self.log('celery', name, kwargs)

    def search(self, _, asked, kb_id_or_url, kb_id=None, *__, namespace_id):
        # The test database has no pgvector. Text and pictures are searched with
        # (query, kb) and (picture, service, kb).
        found = kb_id if isinstance(kb_id, uuid.UUID) else kb_id_or_url
        self.log('vector search', found, namespace_id)
        return [{'kb_id': str(found)}]

    def gmail(self, _, access_token, mailbox, message):
        self.log('gmail', access_token, mailbox, message)

    def remove_queued_task(self, _, task_id, __):
        self.log('celery', 'remove', task_id)
        return True

    def twilio(self, *credentials):
        def create(**kwargs):
            self.log('twilio', credentials, kwargs)
            return SimpleNamespace(
                sid='call-1',
                status='queued',
                to=kwargs.get('to'),
                from_=kwargs.get('from_'),
                direction='outbound-api',
                date_created=None,
                price=None,
                price_unit=None,
            )

        return SimpleNamespace(calls=SimpleNamespace(create=create))


def customer_database(outside):
    """A customer's database: its rows say which one it is."""

    class CustomerDatabase(DataSourceABC):
        def __init__(self, config):
            self.host = config.host

        def _row(self, *call):
            outside.log('datasource', self.host, *call)
            return {'id': 1, 'from': self.host}

        async def test_connection(self):
            return bool(self._row('test'))

        def get_schema(self):
            return self._row('schema')

        def get_table_names(self, **kwargs):
            return [self._row('tables')['from']]

        def fetch_data(self, **kwargs):
            return [self._row('fetch', kwargs)]

        def insert_rows_json(self, table_name, data):
            self._row('insert', table_name, data)

        def insert_rows_json_multi(self, inserts):
            self._row('insert', inserts)

        def _changed(self, *call):
            return RowMutationResult(rows_affected=1, rows=[self._row(*call)])

        def update_rows_json(self, *args):
            return self._changed('update', *args)

        def update_rows_json_multi(self, updates, *_):
            return [self._changed('update', update) for update in updates]

        def delete_rows_json(self, *args):
            return self._changed('delete', *args)

        async def execute_query(self, query, **_):
            return [self._row('query', query)]

        async def execute_dynamic_query(self, query, **kwargs):
            return {
                each['id']: {'status': 'success', 'result': [self._row('query', each)]}
                for each in query
            }

    return CustomerDatabase


class DbClient:
    """Whichever database the current test uses. Repositories keep ``session``."""

    def __init__(self):
        self.engine = None
        self.factory = None

    def session(self, **kwargs):
        return self.factory(**kwargs)


# Logging, telemetry and error reporting belong to the whole test run.
NOT_STARTED = (
    'common_module.log.logger.configure_logging',
    'common_module.telemetry.configure_telemetry_providers',
    'common_module.error_reporting.configure_error_reporting',
    'guardrails_module.bootstrap.start_presidio_regex_timeout',
)


@contextmanager
def floware():
    """The app's container, wired; and unwired, for the tests after this one."""
    with ExitStack() as stack:
        # Importing floware.di builds the container from these settings. Nothing
        # reads .env: only server.py does, and it is not imported.
        stack.enter_context(patch.dict(os.environ, ENV))
        os.environ.pop('AUTHZ_PROVIDER', None)
        for target in NOT_STARTED:
            stack.enter_context(patch(target))
        from floware.di import application_container as container
        from floware.di.wiring import wire_containers
        from floware.router.setup import include_routers

    db_client = DbClient()
    container.db.db_client.override(providers.Object(db_client))
    container.db.ingestion_db_client.override(providers.Object(db_client))
    for sealed in (container.common.kms_cipher, container.common.kms_signer):
        sealed.override(providers.Object(Kms()))
    wire_containers()

    # Reading 240 routes takes a while: once for all tests.
    routes = FastAPI()
    include_routers(routes)
    previous = authz_provider.installed()
    try:
        yield SimpleNamespace(
            container=container, db_client=db_client, routes=list(routes.router.routes)
        )
    finally:
        authz_provider.install(previous)
        for wired in (container, *_children(container)):
            wired.unwire()


def _children(container):
    return [
        provider()
        for provider in container.providers.values()
        if isinstance(provider, providers.Container)
    ]


@asynccontextmanager
async def running(floware, session_factory, files):
    """The app over one database and one bucket, with nothing cached yet."""
    from floware.app.exception_handlers import register_exception_handlers
    from floware.middleware.setup import add_middlewares

    container, outside, cache = floware.container, Outside(), Cache()
    floware.db_client.factory = session_factory
    bucket = Bucket(files)
    fakes = {
        container.db.cache_manager: cache,
        container.common.cloud_storage_manager: bucket,
        container.common.rag_queue: outside,
        container.agents.celery_client: outside,
    }
    for provider, fake in fakes.items():
        provider.override(providers.Object(fake))
    container.reset_singletons()

    who = Who(USER)
    admin = Admin(_resolver())
    provider = AuthzProvider(authenticator=who, authorizer=admin, name='routes')

    async def search(*args, **kwargs):
        return outside.search(*args, **kwargs)

    app = FastAPI()
    app.router.routes[:] = floware.routes
    runtime = container.common.runtime_settings()
    add_middlewares(app, runtime=runtime, hmac_routes=(), mtls_allowed_namespaces=())
    register_exception_handlers(app, is_dev=False)

    with (
        patch('floware.authorization.middleware.load_provider', lambda **_: provider),
        patch.object(
            httpx2.AsyncHTTPTransport,
            'handle_async_request',
            lambda _, request: outside.handle_async(request),
        ),
        patch.object(
            httpx2.HTTPTransport,
            'handle_request',
            lambda _, request: outside.handle_sync(request),
        ),
        patch('datasource.PostgresPlugin', customer_database(outside)),
        patch('datasource.file_storage.CloudStorageManager', bucket),
        patch(
            'agents_module.services.async_agentic_execution_service'
            '.remove_queued_task',
            outside.remove_queued_task,
        ),
        patch(
            'knowledge_base_module.services.kb_rag_retrieve'
            '.KBRagResponse.retrieve_documents',
            search,
        ),
        patch(
            'knowledge_base_module.services.image_rag_retrieve'
            '.ImageRagRetrieve.retrieve_images',
            search,
        ),
        patch(
            'mailer.gmail.provider.GmailProvider._send_message_sync',
            lambda *args: outside.gmail(*args),
        ),
        patch('socket.getaddrinfo', _no_network),
        patch(
            'voice_agents_module.services.twilio_service.TwilioClient', outside.twilio
        ),
    ):
        app.middleware_stack = app.build_middleware_stack()

        # What lifespan does for API services.
        services = container.api_services
        with system_scope('load API services'):
            await services.initialized_service_registry().load_from_db()
        services.proxy_router().reload_routes()
        services.initialized_proxy()
        app.include_router(services.router(), prefix='/floware')
        services.proxy_router().set_app(app, prefix='/floware')

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        outside.floware = transport
        async with httpx.AsyncClient(
            transport=transport, base_url='http://floware'
        ) as client:
            yield SimpleNamespace(
                app=app,
                who=who,
                admin=admin,
                client=client,
                cache=cache,
                files=files,
                outside=outside,
            )


def _no_network(host, *_, **__):
    raise OSError(f'A test tried to reach {host}')


def _resolver():
    from user_management_module.authorization.legacy_resolver import (
        FlowareLegacyResolver,
    )

    return FlowareLegacyResolver()


async def settle():
    """Let work that a request left behind finish."""
    waiting = asyncio.all_tasks() - {asyncio.current_task()}
    if waiting:
        await asyncio.wait(waiting, timeout=2)
