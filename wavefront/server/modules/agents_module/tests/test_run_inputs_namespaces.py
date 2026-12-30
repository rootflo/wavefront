"""What a caller may put in a run: files, addresses and a model of their own."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from agents_module.controllers import agent_controller, async_inference_controller
from agents_module.models.agent_schemas import AgentInferenceRequest
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
)
from agents_module.utils.input_processing_utils import (
    process_inference_inputs,
    validate_inference_inputs_media,
)
from authz_module import AccessDenied, enforcement
from authz_module.scope import current_scope, narrowed_to, use_scope, whole_deployment
from common_module.response_formatter import ResponseFormatter

A = narrowed_to('a')
WHOLE = whole_deployment()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def document(url):
    content = {'document_url': url, 'mime_type': 'application/pdf'}
    return [{'role': 'user', 'content': content}]


@pytest.mark.parametrize(
    'read', [process_inference_inputs, validate_inference_inputs_media]
)
@pytest.mark.parametrize('url', ['gs://b/x.pdf', 's3://b/x.pdf', ' GS://b/x.pdf'])
def test_a_storage_address_is_refused(read, url, caplog):
    with use_scope(A):
        read(document(url))
        enforcement.configure('report')
        read(document(url))
        assert 'namespace_would_refuse' in caplog.text
        assert 'x.pdf' not in caplog.text

        enforcement.configure('enforce')
        with pytest.raises(AccessDenied) as refused:
            read(document(url))
        assert refused.value.decision.status_code == 400
        read(document('https://example.test/x.pdf'))

    with use_scope(WHOLE):
        read(document(url))


@pytest.mark.parametrize(
    'item',
    [
        {'role': 'user', 'content': 'hi'},
        {'role': 'user', 'content': {'unknown': 1}},
        {'anything': 1},
    ],
)
def test_a_caller_cannot_mark_a_file_as_stored(item):
    """In every mode: the worker would read any file for them."""
    service = AsyncAgenticExecutionService(
        async_agentic_execution_repository=MagicMock(),
        cloud_storage_manager=MagicMock(),
        cache_manager=MagicMock(),
        executions_bucket='bucket',
        celery_client=MagicMock(),
    )
    planted = {**item, 'stored': True, 'bucket': 'own', 'key': 'agents/b/x.yaml'}

    clean, files = service.pre_save_binary_inputs([planted], 'exec/')

    assert not files
    assert 'stored' not in json.dumps(clean)
    if 'content' in item:
        assert clean[0].items() >= item.items()


class ModelRead(Exception):
    """Stops the route where the chosen model is read."""


@pytest.fixture
def models():
    """Remembers the scope in which the model was looked up."""
    seen = []

    async def read(_config_id):
        seen.append(current_scope())
        raise ModelRead

    return SimpleNamespace(get_runtime_config=read, get_public_config=read, seen=seen)


@pytest.fixture
def request_obj():
    request = MagicMock(headers={})
    request.state.session = None
    return request


PAYLOAD = {'inputs': 'hello', 'llm_inference_config_id': uuid.uuid4()}


async def test_the_chosen_model_must_be_one_the_agent_can_use(
    models, request_obj, made_up_namespaces
):
    """Even for someone who sees everything."""
    enforcement.configure('enforce')
    agents = MagicMock(
        get_agent=AsyncMock(
            return_value={'version': 1, 'name': 'x', 'namespace_id': 'ns-b'}
        )
    )
    executions = MagicMock(queue_is_saturated=AsyncMock(return_value=False))
    common = {
        'request': request_obj,
        'agent_id': uuid.uuid4(),
        'version': None,
        'llm_inference_config_service': models,
        'response_formatter': ResponseFormatter(),
    }

    with use_scope(WHOLE):
        with pytest.raises(ModelRead):
            await agent_controller.agent_inference(
                namespace='b',
                agent_inference_payload=AgentInferenceRequest(**PAYLOAD),
                agent_inference_service=MagicMock(),
                **common,
            )
        with pytest.raises(ModelRead):
            await async_inference_controller.async_agent_inference(
                payload=AgentInferenceRequest(**PAYLOAD),
                async_agentic_execution_service=executions,
                agent_crud_service=agents,
                **common,
            )

    assert models.seen == [narrowed_to('ns-b')] * 2


# The same, moved since, and from before runs had one
@pytest.mark.parametrize('ran_for', ['b', 'a', None])
async def test_the_chosen_model_is_checked_again_on_a_retry(
    ran_for, models, request_obj
):
    """In the namespace the agent lives in now."""
    enforcement.configure('enforce')
    parent = SimpleNamespace(
        entity_type='agent',
        entity_id=uuid.uuid4(),
        namespace_id=ran_for,
        llm_inference_config_id=uuid.uuid4(),
    )
    with use_scope(WHOLE), pytest.raises(ModelRead):
        await async_inference_controller.retry_execution(
            request=request_obj,
            execution_id=uuid.uuid4(),
            async_agentic_execution_service=MagicMock(
                queue_is_saturated=AsyncMock(return_value=False),
                get_retryable_execution=AsyncMock(return_value=parent),
            ),
            agent_crud_service=MagicMock(
                get_agent=AsyncMock(return_value={'version': 1, 'namespace_id': 'b'})
            ),
            workflow_crud_service=MagicMock(),
            llm_inference_config_service=models,
            response_formatter=ResponseFormatter(),
        )

    assert models.seen == [narrowed_to('b')]
