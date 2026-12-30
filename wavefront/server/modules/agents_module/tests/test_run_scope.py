"""A run works for the namespace of its agent or workflow, whoever started it."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
)

from agents_module.services import agent_inference_service as agent_module
from agents_module.services import async_agentic_execution_service as queue_module
from agents_module.services.agent_inference_service import AgentInferenceService
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
)
from agents_module.services.workflow_inference_service import WorkflowInferenceService

CALLERS = [whole_deployment(), narrowed_to('acme'), narrowed_to('other')]


class Seen(dict):
    """The scope at each point of a run, by name."""

    def at(self, point, result=None):
        async def record(*args, **kwargs):
            self[point] = current_scope()
            return result

        return record


@pytest.fixture
def seen():
    return Seen()


def _agent_service(seen, namespace='acme'):
    service = object.__new__(AgentInferenceService)
    agent = SimpleNamespace(run=seen.at('run', [SimpleNamespace(content='hi')]))
    data = {'namespace_id': namespace, 'name': 'a', 'yaml_content': 'yaml'}
    service.agent_crud_service = SimpleNamespace(get_agent=seen.at('load', data))
    service.create_agent_from_yaml = seen.at('build', agent)
    return service, agent


def _workflow_service(seen):
    service = object.__new__(WorkflowInferenceService)
    service.fetch_workflow_yaml = seen.at('load', 'yaml')
    service.create_workflow_from_yaml = seen.at('build')
    service.run_workflow_inference = seen.at('run', ('out', 0.1, []))
    return service


def _assert_run(seen, caller, expected='acme'):
    assert seen['load'] == caller
    assert seen['build'] == narrowed_to(expected)
    assert seen['run'] == narrowed_to(expected)
    assert current_scope() == caller


@pytest.mark.parametrize('caller', CALLERS)
async def test_agent_run(seen, caller):
    service, _ = _agent_service(seen)

    with use_scope(caller):
        await service.perform_inference_v2(uuid.uuid4(), {}, 'hello')
        _assert_run(seen, caller)


async def test_agent_run_by_id_and_namespace(seen):
    service, _ = _agent_service(seen)
    service.agent_crud_service.get_agent_yaml_from_bucket = seen.at('load', 'yaml')

    with use_scope(whole_deployment()):
        await service.perform_inference('a1', 'acme', 'ns-acme', {}, 'hello')
        _assert_run(seen, whole_deployment(), 'ns-acme')


@pytest.mark.parametrize('caller', CALLERS)
async def test_workflow_run(seen, caller):
    service = _workflow_service(seen)

    with use_scope(caller):
        await service.perform_inference_v2(
            {'id': 'w1', 'namespace_id': 'acme', 'name': 'wf'}, {}, 'hello'
        )
        _assert_run(seen, caller)


async def test_workflow_run_by_name(seen):
    service = _workflow_service(seen)
    service.namespace_service = MagicMock(id_of=AsyncMock(return_value='ns-acme'))

    with use_scope(whole_deployment()):
        await service.perform_inference('wf', 'acme', {}, 'hello')
        _assert_run(seen, whole_deployment(), 'ns-acme')


@pytest.fixture
def untapped():
    """Streaming without the parts that need a real agent."""
    with (
        patch.object(agent_module, 'can_stream', return_value=False),
        patch.object(agent_module, 'instrument_tools'),
    ):
        yield


@pytest.mark.parametrize('caller', CALLERS)
async def test_streamed_agent_run(untapped, seen, caller):
    service, agent = _agent_service(seen)

    with use_scope(caller):
        stream = service.stream_agent_inference(
            agent, 'hello', {}, 'a', 'its name', 'acme', 'id'
        )
        async for _ in stream:
            # The reader's own scope is never touched.
            assert current_scope() == caller

    assert seen['run'] == narrowed_to('acme')


async def test_a_stream_can_be_closed_early_from_another_task(untapped, seen):
    service, agent = _agent_service(seen)
    started = asyncio.Event()

    async def run_forever(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    agent.run = run_forever
    stream = service.stream_agent_inference(
        agent, 'hello', {}, 'a', 'its name', 'acme', 'id'
    )
    await stream.__anext__()
    await started.wait()

    await asyncio.create_task(stream.aclose())

    assert current_scope() is None


async def test_concurrent_runs_keep_their_own_namespace():
    both_running = asyncio.Barrier(2)

    async def run_in(namespace):
        service, agent = _agent_service(Seen(), namespace)

        async def run(*args, **kwargs):
            await both_running.wait()
            return current_scope().active

        agent.run = run
        result, _, _ = await service.perform_inference_v2(uuid.uuid4(), {}, 'hello')
        return result

    assert await asyncio.gather(run_in('one'), run_in('two')) == ['one', 'two']


@pytest.fixture
def queue():
    service = AsyncAgenticExecutionService(
        async_agentic_execution_repository=MagicMock(
            create=AsyncMock(), find_one_and_update=AsyncMock()
        ),
        cloud_storage_manager=MagicMock(),
        cache_manager=MagicMock(),
        celery_client=MagicMock(),
        executions_bucket='bucket',
    )
    with patch.object(queue_module, 'ensure_queue_capacity', AsyncMock()):
        yield service


async def _enqueue(queue, kind):
    common = dict(
        namespace='acme',
        inputs='hello',
        variables=None,
        output_json_enabled=False,
        access_token=None,
        app_key=None,
    )
    if kind == 'agent':
        await queue.create_and_enqueue_agent(agent_id=uuid.uuid4(), **common)
    else:
        await queue.create_and_enqueue_workflow(
            workflow_id=uuid.uuid4(), workflow_name='wf', **common
        )


@pytest.mark.parametrize('caller', CALLERS)
@pytest.mark.parametrize('kind', ['agent', 'workflow'])
async def test_queued_run(queue, kind, caller):
    with use_scope(caller):
        await _enqueue(queue, kind)

    payload = queue.celery.send_task.call_args.kwargs['kwargs']['payload']
    assert queue.repo.create.call_args.kwargs['namespace_id'] == 'acme'
    assert payload['namespace_id'] == 'acme'
    # A worker from before `namespace_id` finds the workflow's file with this one.
    assert payload.get('namespace') == ('acme' if kind == 'workflow' else None)
