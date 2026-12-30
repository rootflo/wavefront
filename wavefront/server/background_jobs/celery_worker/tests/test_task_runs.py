"""Agent / workflow task run paths with services mocked."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from authz_module.scope import (
    current_scope,
    narrowed_to,
    whole_deployment,
)
from common_module.errors import ResourceNotFound

from celery_worker.tasks import agent_task, workflow_task


@pytest.fixture(autouse=True)
def _result_cache_is_services_cache():
    # Tasks publish on get_result_cache(); route it to the mocked services'
    # cache, looked up at call time so each test's get_services patch applies.
    with (
        patch.object(
            agent_task, 'get_result_cache', lambda: agent_task.get_services().cache
        ),
        patch.object(
            workflow_task,
            'get_result_cache',
            lambda: workflow_task.get_services().cache,
        ),
    ):
        yield


def _services_mock():
    services = MagicMock()
    services.cache.namespace = 'floware'
    services.cache.xadd.return_value = '1-0'
    services.cloud_storage = MagicMock()
    services.agent_inference.perform_inference_v2 = AsyncMock(
        return_value=('agent-out', 0.5, 'ns')
    )
    services.workflow_inference.perform_inference_v2 = AsyncMock(
        return_value=('wf-out', 1.2, [])
    )
    services.workflow_inference.find_workflow = AsyncMock(
        return_value=SimpleNamespace(name='wf-now', namespace_id='moved-to')
    )
    return services


@pytest.mark.asyncio
async def test_agent_run_publishes_in_progress_then_completed():
    services = _services_mock()
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
        'output_json_enabled': True,
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(agent_task, 'save_json') as save_json,
    ):
        await agent_task._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'completed']
    assert save_json.call_count == 2


@pytest.mark.asyncio
async def test_agent_run_publishes_failed_and_reraises():
    services = _services_mock()
    services.agent_inference.perform_inference_v2 = AsyncMock(
        side_effect=RuntimeError('boom')
    )
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
    ):
        with pytest.raises(RuntimeError, match='boom'):
            await agent_task._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']
    assert services.cache.xadd.call_args_list[-1].args[1]['error'] == 'boom'


@pytest.mark.asyncio
async def test_agent_run_resolves_llm_config_by_id_from_floware():
    services = _services_mock()
    config_id = str(uuid4())
    services.llm_config_client.get_runtime_config = AsyncMock(
        return_value={'id': config_id, 'llm_model': 'gpt-4o', 'api_key': 'sk-live'}
    )
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
        'llm_inference_config_id': config_id,
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(agent_task, 'save_json'),
    ):
        await agent_task._run(MagicMock(), payload)

    services.llm_config_client.get_runtime_config.assert_awaited_once_with(config_id)
    llm_config = services.agent_inference.perform_inference_v2.await_args.kwargs[
        'llm_config'
    ]
    assert llm_config.llm_model == 'gpt-4o'
    assert llm_config.api_key == 'sk-live'


@pytest.mark.asyncio
async def test_agent_run_without_config_id_does_not_fetch():
    services = _services_mock()
    services.llm_config_client.get_runtime_config = AsyncMock()
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(agent_task, 'save_json'),
    ):
        await agent_task._run(MagicMock(), payload)

    services.llm_config_client.get_runtime_config.assert_not_called()
    kwargs = services.agent_inference.perform_inference_v2.await_args.kwargs
    assert kwargs['llm_config'] is None


@pytest.mark.asyncio
async def test_agent_run_fails_when_llm_config_is_missing():
    services = _services_mock()
    config_id = str(uuid4())
    services.llm_config_client.get_runtime_config = AsyncMock(return_value=None)
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
        'llm_inference_config_id': config_id,
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
    ):
        with pytest.raises(ValueError, match='LLM inference configuration not found'):
            await agent_task._run(MagicMock(), payload)

    services.agent_inference.perform_inference_v2.assert_not_called()
    assert services.cache.xadd.call_args_list[-1].args[1]['status'] == 'failed'


@pytest.mark.asyncio
async def test_workflow_run_publishes_completed():
    services = _services_mock()
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'workflow',
        'entity_id': str(uuid4()),
        'workflow_name': 'wf',
        'namespace': 'default',
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with (
        patch.object(workflow_task, 'get_services', return_value=services),
        patch.object(workflow_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(workflow_task, 'save_json'),
    ):
        await workflow_task._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'completed']
    # Where it is now, not where it was when the run was queued.
    run = services.workflow_inference.perform_inference_v2.await_args
    asked = str(run)
    assert "'name': 'wf-now'" in asked and "'namespace_id': 'moved-to'" in asked
    services.workflow_inference.find_workflow.assert_awaited_once_with(
        UUID(payload['entity_id'])
    )


@pytest.mark.asyncio
async def test_a_workflow_that_is_gone_is_not_looked_for_by_name():
    services = _services_mock()
    services.workflow_inference.find_workflow = AsyncMock(
        side_effect=ResourceNotFound('gone')
    )
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'workflow',
        'entity_id': str(uuid4()),
        'workflow_name': 'wf',
        'namespace': 'default',
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with patch.object(workflow_task, 'get_services', return_value=services):
        with pytest.raises(ResourceNotFound):
            await workflow_task._run(MagicMock(), payload)

    services.workflow_inference.perform_inference_v2.assert_not_called()
    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']


@pytest.mark.asyncio
async def test_workflow_run_publishes_failed_and_reraises():
    services = _services_mock()
    services.workflow_inference.perform_inference_v2 = AsyncMock(
        side_effect=RuntimeError('wf boom')
    )
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'workflow',
        'entity_id': str(uuid4()),
        'workflow_name': 'wf',
        'namespace': 'default',
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with (
        patch.object(workflow_task, 'get_services', return_value=services),
        patch.object(workflow_task, 'reconstruct_inputs', return_value='hello'),
    ):
        with pytest.raises(RuntimeError, match='wf boom'):
            await workflow_task._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']


@pytest.mark.asyncio
@pytest.mark.parametrize('task_module', [agent_task, workflow_task])
async def test_run_publishes_failed_when_services_setup_fails(task_module):
    cache = MagicMock()
    cache.namespace = 'floware'
    cache.xadd.return_value = '1-0'
    payload = {'execution_id': str(uuid4())}

    with (
        patch.object(
            task_module,
            'get_services',
            side_effect=ValueError('APPLICATION_BUCKET must be set'),
        ),
        patch.object(task_module, 'get_result_cache', return_value=cache),
    ):
        with pytest.raises(ValueError, match='APPLICATION_BUCKET'):
            await task_module._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']
    call = cache.xadd.call_args_list[-1]
    assert call.args[1]['execution_id'] == payload['execution_id']
    assert call.args[1]['error'] == 'APPLICATION_BUCKET must be set'


@pytest.mark.asyncio
@pytest.mark.parametrize('task_module', [agent_task, workflow_task])
async def test_cache_setup_failure_logs_execution_id_without_publishing(task_module):
    execution_id = str(uuid4())
    with (
        patch.object(
            task_module, 'get_result_cache', side_effect=ConnectionError('redis down')
        ),
        patch.object(task_module, 'publish_failure') as publish_failure,
        patch.object(task_module.logger, 'error') as log_error,
    ):
        with pytest.raises(ConnectionError, match='redis down'):
            await task_module._run(MagicMock(), {'execution_id': execution_id})

    publish_failure.assert_not_called()
    log_error.assert_called_once()
    assert execution_id in log_error.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('task_module', [agent_task, workflow_task])
async def test_run_skips_failed_publish_when_in_progress_publish_fails(
    task_module,
):
    services = _services_mock()
    services.cache.xadd.side_effect = ConnectionError('redis down')
    payload = {'execution_id': str(uuid4())}

    with patch.object(task_module, 'get_services', return_value=services):
        with pytest.raises(ConnectionError, match='redis down'):
            await task_module._run(MagicMock(), payload)

    # Redis already failed after its retries; no second round for 'failed'.
    statuses = [c.args[1]['status'] for c in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress']
    services.workflow_inference.perform_inference_v2.assert_not_called()
    services.agent_inference.perform_inference_v2.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('task_module', [agent_task, workflow_task])
async def test_failed_publish_error_does_not_replace_the_run_error(task_module):
    cache = MagicMock()
    cache.namespace = 'floware'
    cache.xadd.side_effect = ['1-0', ConnectionError('redis dropped')]
    payload = {'execution_id': str(uuid4())}

    with (
        patch.object(
            task_module,
            'get_services',
            side_effect=ValueError('APPLICATION_BUCKET must be set'),
        ),
        patch.object(task_module, 'get_result_cache', return_value=cache),
    ):
        with pytest.raises(ValueError, match='APPLICATION_BUCKET'):
            await task_module._run(MagicMock(), payload)

    statuses = [c.args[1]['status'] for c in cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']


@pytest.mark.asyncio
async def test_agent_run_list_result_uses_last_message_content():
    services = _services_mock()
    turn = MagicMock()
    turn.content = 'final-answer'
    services.agent_inference.perform_inference_v2 = AsyncMock(
        return_value=([turn], 0.1, 'ns')
    )
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(
            agent_task, 'serialize_conversation_trace', return_value=[{'n': 1}]
        ),
        patch.object(agent_task, 'save_json') as save_json,
        patch.object(agent_task, 'build_history', return_value={'ok': True}) as history,
    ):
        await agent_task._run(MagicMock(), payload)

    history.assert_called_once()
    assert history.call_args.args[1] == 'final-answer'
    assert history.call_args.args[3] == [{'n': 1}]
    assert save_json.call_count == 2


def test_execute_agent_task_uses_shared_event_loop():
    payload = {'execution_id': 'x'}
    loop = MagicMock()
    with (
        patch.object(agent_task, 'get_event_loop', return_value=loop) as get_loop,
        patch.object(agent_task, '_run', new_callable=AsyncMock),
    ):
        agent_task.execute_agent_task.run(payload)
        get_loop.assert_called_once()
        loop.run_until_complete.assert_called_once()
        assert loop.run_until_complete.call_args.args[0] is not None


def test_execute_workflow_task_uses_shared_event_loop():
    payload = {'execution_id': 'x'}
    loop = MagicMock()
    with (
        patch.object(workflow_task, 'get_event_loop', return_value=loop),
        patch.object(workflow_task, '_run', new_callable=AsyncMock),
    ):
        workflow_task.execute_workflow_task.run(payload)
        loop.run_until_complete.assert_called_once()


@pytest.mark.parametrize(
    'task_module, task_name',
    [
        (agent_task, 'execute_agent_task'),
        (workflow_task, 'execute_workflow_task'),
    ],
)
def test_a_task_runs_in_the_scope_of_its_payload(task_module, task_name):
    seen = []

    async def run(task, payload):
        seen.append(current_scope())

    task = getattr(task_module, task_name)
    with patch.object(task_module, '_run', run):
        task.run({'execution_id': 'x', 'namespace_id': 'acme'})
        # Queued before `namespace_id` existed
        task.run({'execution_id': 'x', 'namespace': 'acme'})

    assert seen == [narrowed_to('acme'), whole_deployment()]
    assert current_scope() is None


def test_the_llm_config_is_read_in_the_scope_of_the_run():
    services = _services_mock()
    seen = []

    async def get_runtime_config(config_id):
        seen.append(current_scope())
        return {'llm_model': 'gpt-4o', 'api_key': 'sk-live'}

    services.llm_config_client.get_runtime_config = get_runtime_config
    payload = {
        'execution_id': str(uuid4()),
        'entity_type': 'agent',
        'entity_id': str(uuid4()),
        'inputs': 'hello',
        'variables': {},
        'output_prefix': 'exec/',
        'execution_bucket': 'app-bucket',
        'llm_inference_config_id': str(uuid4()),
        'namespace_id': 'acme',
    }

    with (
        patch.object(agent_task, 'get_services', return_value=services),
        patch.object(agent_task, 'reconstruct_inputs', return_value='hello'),
        patch.object(agent_task, 'save_json'),
    ):
        agent_task.execute_agent_task.run(payload)

    assert seen == [narrowed_to('acme')]
