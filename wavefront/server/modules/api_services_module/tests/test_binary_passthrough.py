"""Backend files reach the caller byte for byte; JSON/text/XML keep the envelope."""

import gzip
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import flo_lib.http as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_services_module.config.registry import ServiceRegistry
from api_services_module.core.proxy import ApiProxy
from api_services_module.core.router import ProxyRouter
from api_services_module.models.service import (
    ApiConfig,
    AuthConfig,
    AuthType,
    HttpMethod,
    ServiceDefinition,
)
from api_services_module.pipeline import stages
from api_services_module.pipeline.stages import RequestSenderStage

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
# Every byte value, so any text decoding along the way would show up
ALL_BYTES = bytes(range(256)) * 64


class TestClassification:
    @pytest.mark.parametrize(
        'headers',
        [
            {'content-type': XLSX},
            {'content-type': 'application/vnd.ms-excel'},
            {'content-type': 'application/msword'},
            {
                'content-type': 'application/vnd.openxmlformats-officedocument'
                '.wordprocessingml.document'
            },
            {
                'content-type': 'text/csv',
                'content-disposition': 'attachment; filename="a.csv"',
            },
            {'content-type': 'text/plain', 'content-disposition': 'attachment'},
            {'content-type': 'application/json', 'content-disposition': 'attachment'},
            {'content-disposition': 'attachment; filename="a.bin"'},
            {'content-type': 'application/pdf'},
            {'content-type': 'image/png'},
            {'content-type': 'Application/VND.MS-EXCEL; charset=binary'},
            {'content-type': 'application/octet-stream'},
        ],
    )
    def test_raw(self, headers):
        assert RequestSenderStage._is_raw_response(headers) is True

    @pytest.mark.parametrize(
        'headers',
        [
            {'content-type': 'text/plain'},
            {'content-type': 'text/csv'},
            {'content-type': 'application/json'},
            {'content-type': 'application/json; charset=utf-8'},
            {'content-type': 'application/problem+json'},
            {'content-type': 'application/xml'},
            {'content-type': 'text/xml'},
            {'content-type': 'application/atom+xml'},
            {'content-type': 'application/json', 'content-disposition': 'inline'},
            {},
            {'content-type': ''},
        ],
    )
    def test_envelope(self, headers):
        assert RequestSenderStage._is_raw_response(headers) is False

    @pytest.mark.parametrize(
        'content_type, raw',
        [
            ('text/csv', False),
            ('application/json', False),
            ('application/xml', False),
            (XLSX, True),
            ('application/pdf', True),
        ],
    )
    def test_wrapping_text_attachments_keeps_binary_raw(self, content_type, raw):
        headers = {'content-type': content_type, 'content-disposition': 'attachment'}

        assert RequestSenderStage._is_raw_response(headers, True) is raw

    def test_header_names_are_case_insensitive(self):
        headers = httpx.Response(
            200,
            headers={
                'Content-Type': 'text/csv',
                'Content-Disposition': 'ATTACHMENT; x=1',
            },
        ).headers

        assert RequestSenderStage._is_raw_response(headers) is True


class StubBackend:
    """Answers every backend request with ``reply``, through a real httpx transport."""

    def __init__(self):
        self.reply = {'status_code': 200}
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        return httpx.Response(**self.reply)


@pytest.fixture
def backend():
    backend = StubBackend()
    real_client = httpx.AsyncClient

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(backend.handle), **kwargs)

    with patch('flo_lib.http.AsyncClient', client):
        yield backend


def make_client(response_formatter, auth_headers=None, **api_options):
    service = ServiceDefinition(
        id='docs',
        base_url='https://docs.test',
        auth=AuthConfig(
            id='docs-auth',
            type=AuthType.BEARER,
            token='t',
            additional_headers=auth_headers or {},
        ),
        apis=[
            ApiConfig(
                id='download',
                path='/documents/{document_id}/download',
                backend_path='/documents/{document_id}/download',
                method=HttpMethod.GET,
                **api_options,
            )
        ],
    )
    registry = ServiceRegistry()
    registry.register_service(service)
    router = ProxyRouter(ApiProxy(registry), registry, response_formatter)
    app = FastAPI()
    app.include_router(router.get_router())
    return TestClient(app)


@pytest.fixture
def client(backend, mock_response_formatter):
    return make_client(mock_response_formatter)


ROUTES = ['dynamic', 'dynamic_trace', 'execute']


def call_route(client, route):
    if route == 'execute':
        return client.post(
            '/v1/api-services/docs/execute',
            json={'api_id': 'download', 'path_params': {'document_id': 'doc-1'}},
        )
    query = '?trace=1' if route == 'dynamic_trace' else ''
    return client.post(f'/v1/api-services/docs/apis/v1/documents/doc-1/download{query}')


def sha256(content):
    return hashlib.sha256(content).hexdigest()


FILES = {
    'xlsx': (XLSX, 'report.xlsx', b'PK\x03\x04' + ALL_BYTES),
    # Latin-1 csv: é and ü are invalid UTF-8
    'csv': ('text/csv', 'a.csv', b'name,city\nJos\xe9,M\xfcnchen\n' * 500),
    'jpg': ('image/jpeg', 'photo.jpg', b'\xff\xd8\xff\xe0' + ALL_BYTES),
    'pdf': ('application/pdf', 'doc.pdf', b'%PDF-1.7\n' + ALL_BYTES),
    'bin': ('application/octet-stream', 'blob.bin', b'\x00\x01' + ALL_BYTES),
}


# /execute wraps text attachments for its callers; see the test below
@pytest.mark.parametrize(
    'kind, route',
    [(k, r) for k in FILES for r in ROUTES if (k, r) != ('csv', 'execute')],
)
def test_files_come_back_byte_identical(client, backend, route, kind):
    content_type, filename, body = FILES[kind]
    disposition = f'attachment; filename="{filename}"'
    backend.reply = {
        'status_code': 200,
        'headers': {'content-type': content_type, 'content-disposition': disposition},
        'content': body,
    }

    response = call_route(client, route)

    assert response.status_code == 200
    assert response.headers['content-type'] == content_type
    assert response.headers['content-disposition'] == disposition
    assert response.headers['content-length'] == str(len(body))
    assert sha256(response.content) == sha256(body)
    assert backend.requests[0].method == 'GET'
    assert backend.requests[0].url.path == '/documents/doc-1/download'


def test_execute_wraps_a_text_attachment_in_the_envelope(client, backend):
    backend.reply = {
        'status_code': 200,
        'headers': {
            'content-type': 'text/csv; charset=utf-8',
            'content-disposition': 'attachment; filename="a.csv"',
        },
        'content': b'name,city\nAda,London\n',
    }

    response = call_route(client, 'execute')

    assert response.status_code == 200
    assert response.json()['meta']['status'] == 'success'
    assert response.json()['data'] == 'name,city\nAda,London\n'
    assert response.json()['http_status_code'] == 200


def test_execute_maps_a_json_attachment_while_the_dynamic_route_keeps_it_raw(
    backend, mock_response_formatter
):
    client = make_client(
        mock_response_formatter,
        output_mapper_enabled=True,
        output_mapper={'id': 'document_id'},
    )
    content = b'{"id": 7, "owner": "x"}'
    disposition = 'attachment; filename="d.json"'
    backend.reply = {
        'status_code': 200,
        'headers': {
            'content-type': 'application/json',
            'content-disposition': disposition,
        },
        'content': content,
    }

    execute = call_route(client, 'execute')
    dynamic = call_route(client, 'dynamic')

    assert execute.status_code == 200
    assert execute.json()['data'] == {'document_id': 7}
    assert dynamic.headers['content-disposition'] == disposition
    assert dynamic.content == content


def test_a_binary_typed_204_is_raw_on_the_dynamic_route_and_an_envelope_on_execute(
    client, backend
):
    backend.reply = {
        'status_code': 204,
        'headers': {'content-type': 'application/octet-stream'},
    }

    dynamic = call_route(client, 'dynamic')
    execute = call_route(client, 'execute')

    assert dynamic.status_code == 204
    assert dynamic.content == b''
    assert execute.status_code == 200
    assert execute.json()['data'] is None


def test_a_gzipped_file_comes_back_decoded_with_its_own_length(client, backend):
    _, _, body = FILES['csv']
    backend.reply = {
        'status_code': 200,
        'headers': {
            'content-type': 'text/csv',
            'content-disposition': 'attachment; filename="a.csv"',
            'content-encoding': 'gzip',
        },
        'content': gzip.compress(body),
    }

    response = call_route(client, 'dynamic')

    assert 'content-encoding' not in response.headers
    assert response.headers['content-length'] == str(len(body))
    assert sha256(response.content) == sha256(body)


@pytest.mark.parametrize(
    'caller_headers, auth_headers, api_options',
    [
        ({'Accept-Encoding': 'gzip, deflate, br, zstd'}, None, {}),
        ({}, None, {'additional_headers': {'Accept-Encoding': 'br'}}),
        ({}, {'Accept-Encoding': 'br'}, {}),
    ],
    ids=['caller', 'api_additional_headers', 'auth_additional_headers'],
)
def test_the_backend_is_offered_only_encodings_the_proxy_can_decode(
    backend, mock_response_formatter, caller_headers, auth_headers, api_options
):
    client = make_client(mock_response_formatter, auth_headers, **api_options)
    _, _, body = FILES['csv']
    offered = []

    def handle(request):
        accept = request.headers.get('accept-encoding', '')
        offered.append(accept)
        # Like a real server: brotli when offered, which httpx can't decode here
        encoding = 'br' if 'br' in accept else 'gzip'
        content = (
            b'\x8b\x03\x80not-really-brotli'
            if encoding == 'br'
            else gzip.compress(body)
        )
        return httpx.Response(
            200,
            headers={
                'content-type': 'text/csv',
                'content-disposition': 'attachment; filename="a.csv"',
                'content-encoding': encoding,
            },
            content=content,
        )

    backend.handle = handle

    response = client.post(
        '/v1/api-services/docs/apis/v1/documents/doc-1/download',
        headers=caller_headers,
    )

    assert 'br' not in offered[0]
    assert 'content-encoding' not in response.headers
    assert sha256(response.content) == sha256(body)


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize(
    'status_code, content_type',
    [(404, 'application/pdf'), (403, 'image/png'), (400, XLSX)],
)
def test_a_binary_4xx_passes_its_status_through(
    client, backend, route, status_code, content_type
):
    backend.reply = {
        'status_code': status_code,
        'headers': {'content-type': content_type},
        'content': b'\xde\xad\xbe\xef',
    }

    response = call_route(client, route)

    assert response.status_code == status_code
    assert response.headers['content-type'] == content_type
    assert response.content == b'\xde\xad\xbe\xef'


@pytest.mark.parametrize('route', ROUTES)
def test_a_binary_5xx_is_retried_then_becomes_the_502_envelope(client, backend, route):
    backend.reply = {
        'status_code': 500,
        'headers': {'content-type': 'image/png'},
        'content': b'\x89PNG',
    }
    sleep = AsyncMock()

    with patch.object(stages, 'asyncio', SimpleNamespace(sleep=sleep)):
        response = call_route(client, route)

    assert response.status_code == 502
    body = response.json()
    assert body['meta']['status'] == 'api_pipeline_error'
    assert body['data'] is None
    assert body['http_status_code'] == 502
    assert len(backend.requests) == 3
    assert sleep.await_args_list == [call(1), call(2)]


@pytest.mark.parametrize('route', ['dynamic', 'execute'])
@pytest.mark.parametrize('status_code', [200, 201])
def test_a_json_reply_keeps_the_envelope(client, backend, route, status_code):
    backend.reply = {'status_code': status_code, 'json': {'id': 1, 'name': 'Ada'}}

    response = call_route(client, route)

    assert response.status_code == status_code
    assert response.json() == {
        'meta': {
            'status': 'success',
            'message': 'Request processed successfully',
            'trace': None,
        },
        'data': {'id': 1, 'name': 'Ada'},
        'http_status_code': status_code,
    }


def test_a_json_reply_with_trace_carries_the_trace(client, backend):
    backend.reply = {'status_code': 200, 'json': {'id': 1}}

    response = call_route(client, 'dynamic_trace')

    assert response.json()['data'] == {'id': 1}
    assert response.json()['meta']['trace']


def test_plain_text_without_an_attachment_keeps_the_envelope(client, backend):
    backend.reply = {
        'status_code': 200,
        'headers': {'content-type': 'text/plain'},
        'content': b'hello',
    }

    response = call_route(client, 'dynamic')

    assert response.status_code == 200
    assert response.json()['data'] == 'hello'
    assert response.json()['http_status_code'] == 200
