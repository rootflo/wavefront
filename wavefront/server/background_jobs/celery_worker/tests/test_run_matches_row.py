"""A job may only run what floware wrote down when it queued it."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from authz_module import AccessDenied, enforcement
from authz_module.scope import current_scope, narrowed_to, whole_deployment
from db_repo_module.models.namespace import Namespace
from dependency_injector import providers

from celery_worker.services import ApplicationContainer
from celery_worker.tasks import agent_task, workflow_task
from celery_worker.tasks.helpers import (
    checked_run_scope,
    payload_scope,
    reconstruct_inputs,
)

RUN_ID, AGENT_ID = str(uuid4()), str(uuid4())


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def job(**changes):
    return {
        'execution_id': RUN_ID,
        'entity_id': AGENT_ID,
        'namespace_id': 'a',
        'inputs': 'hello',
        'output_prefix': 'exec/',
        'execution_bucket': 'bucket',
        **changes,
    }


def executions(**changes):
    row = SimpleNamespace(
        **{
            'entity_type': 'agent',
            'entity_id': AGENT_ID,
            'namespace_id': 'a',
            **changes,
        }
    )
    return SimpleNamespace(find_one=AsyncMock(return_value=row))


@pytest.mark.parametrize(
    'payload, rows',
    [
        (job(namespace_id='b'), executions()),
        (job(entity_id=str(uuid4())), executions()),
        (job(), executions(entity_type='workflow')),
        (job(), SimpleNamespace(find_one=AsyncMock(return_value=None))),
    ],
)
async def test_a_job_that_does_not_match(payload, rows, caplog):
    enforcement.configure('enforce')
    with payload_scope(payload), pytest.raises(AccessDenied):
        await checked_run_scope(rows, payload, 'agent')

    enforcement.configure('report')
    caplog.clear()
    with payload_scope(payload):
        await checked_run_scope(rows, payload, 'agent')
    assert 'namespace_would_refuse' in caplog.text


@pytest.mark.parametrize(
    'named, recorded, scope',
    [
        ('a', 'a', narrowed_to('a')),
        # From before runs had one
        ('a', None, narrowed_to('a')),
        (None, 'a', narrowed_to('a')),
        (None, None, whole_deployment()),
    ],
)
async def test_the_scope_a_job_runs_in(named, recorded, scope):
    enforcement.configure('enforce')
    payload = job(namespace_id=named)
    with payload_scope(payload):
        rows = executions(namespace_id=recorded)
        with await checked_run_scope(rows, payload, 'agent'):
            assert current_scope() == scope


async def test_the_row_is_not_read_when_off():
    rows = executions()
    with await checked_run_scope(rows, job(namespace_id='b'), 'agent'):
        pass
    rows.find_one.assert_not_awaited()


@pytest.mark.parametrize('task', [agent_task, workflow_task])
async def test_a_refused_job_runs_nothing_and_is_reported_as_failed(task, monkeypatch):
    enforcement.configure('enforce')
    services = MagicMock(executions=executions(namespace_id='b'))
    services.cache.namespace = 'floware'
    monkeypatch.setattr(task, 'get_services', lambda: services)
    monkeypatch.setattr(task, 'get_result_cache', lambda: services.cache)

    with pytest.raises(AccessDenied):
        await task._run(MagicMock(), job(workflow_name='w', namespace='a'))

    statuses = [call.args[1]['status'] for call in services.cache.xadd.call_args_list]
    assert statuses == ['in_progress', 'failed']
    services.agent_inference.perform_inference_v2.assert_not_called()
    services.workflow_inference.perform_inference_v2.assert_not_called()


def test_an_address_the_caller_was_allowed_to_give_still_works_in_the_run():
    enforcement.configure('enforce')
    content = {'document_url': 'gs://x/y.pdf', 'mime_type': 'application/pdf'}
    payload = job(inputs=[{'role': 'user', 'content': content}])
    with payload_scope(payload):
        (message,) = reconstruct_inputs(payload, MagicMock())
    assert message.content.url == 'gs://x/y.pdf'


def test_the_real_container_can_look_a_namespace_up():
    """A workflow names the namespaces of what it uses, so runs need it when off."""
    container = ApplicationContainer()
    container.db_client.override(providers.Object(MagicMock()))

    for service in (
        container.agents.workflow_inference_service,
        container.agents.agent_crud_service,
    ):
        namespaces = service.kwargs['namespace_service']()
        assert namespaces.namespace_repository.model is Namespace
