"""Floware's namespace header and its internal secret stop at floware."""

from unittest.mock import AsyncMock

import flo_lib.http as httpx
import pytest

from api_services_module.models.pipeline import PipelineContext
from api_services_module.models.service import (
    ApiConfig,
    AuthConfig,
    AuthType,
    HttpMethod,
    ServiceDefinition,
)
from api_services_module.pipeline.builder import PipelineBuilder
from api_services_module.pipeline.stages import (
    RequestHeadersForwarderStage,
    RequestSenderStage,
)


@pytest.mark.parametrize(
    'name',
    [
        'X-Flo-Namespace',
        'x-flo-namespace',
        'X-Passthrough',
        'x-passthrough',
    ],
)
async def test_the_backend_never_gets_the_callers(name):
    context = PipelineContext(headers={name: 'acme', 'X-Tenant': 't1'})

    await RequestHeadersForwarderStage().execute(context)

    assert context.backend_headers == {'X-Tenant': 't1'}


@pytest.mark.parametrize(
    # A name written as !!binary in the YAML is bytes.
    'name',
    ['X-Flo-Namespace', 'x-flo-namespace', b'X-Flo-Namespace'],
)
async def test_a_definition_cannot_name_one_either(name, monkeypatch):
    stage = RequestSenderStage()
    send = AsyncMock(return_value=httpx.Response(200, json={}))
    monkeypatch.setattr(stage, '_send_with_retry', send)
    context = PipelineContext(
        backend_url='https://floware.example',
        backend_path='/floware/v1/secrets',
        backend_headers={name: '*', 'X-Tenant': 't1'},
    )

    await stage.execute(context)

    assert send.await_args.args[0]['headers'] == {'X-Tenant': 't1'}


async def test_nor_as_the_header_of_its_api_key(monkeypatch):
    """floware lets its own services in only with this header, so a definition must
    not be able to send it in any way."""
    send = AsyncMock(return_value=httpx.Response(200, json={}))
    monkeypatch.setattr(RequestSenderStage, '_send_with_retry', send)
    api = ApiConfig(id='run', path='/run', backend_path='/run', method=HttpMethod.POST)
    service = ServiceDefinition(
        id='itself',
        base_url='https://floware.example',
        auth=AuthConfig(
            id='key',
            type=AuthType.API_KEY,
            api_key='*',
            api_key_header='x-FLO-namespace',
        ),
        apis=[api],
    )

    pipeline = PipelineBuilder.build_service_pipeline(service, api)
    await pipeline.execute(PipelineContext(service_id='itself', api_id='run'))

    sent = {name.lower() for name in send.await_args.args[0]['headers']}
    assert 'x-flo-namespace' not in sent
