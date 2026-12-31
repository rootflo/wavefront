"""A trigger lives in the namespace of what it runs."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from triggers_module.models.trigger_schemas import CreateTriggerRequest
from triggers_module.services.trigger_crud_service import (
    InvalidTriggerState,
    TriggerCrudService,
)
from triggers_module.services.trigger_event_processor import TriggerEventProcessor

pytestmark = pytest.mark.usefixtures('made_up_namespaces')


@pytest.fixture
def triggers():
    trigger = Mock(id=uuid4(), status='active')
    return Mock(
        create=AsyncMock(return_value=trigger),
        find_one_and_update=AsyncMock(return_value=trigger),
        session=nullcontext,
    )


@pytest.fixture
def service(triggers):
    connection = Mock(id=uuid4(), provider='gmail', mailbox_email='a@example.com')
    connections = Mock(require_active=AsyncMock(return_value=connection))
    service = TriggerCrudService(
        trigger_repository=triggers,
        agent_repository=Mock(
            find_one=AsyncMock(return_value=Mock(namespace_id='ns-a'))
        ),
        workflow_repository=Mock(
            find_one=AsyncMock(return_value=Mock(namespace_id='ns-b'))
        ),
        email_connection_service=connections,
        gmail_watch_config=Mock(),
    )
    service._start_watch = AsyncMock(return_value={})
    return service


def request(entity_type, namespace=None):
    return CreateTriggerRequest(
        name='on mail',
        provider='gmail',
        entity_type=entity_type,
        entity_id=uuid4(),
        connection_id=uuid4(),
        namespace=namespace,
    )


@pytest.mark.parametrize('entity_type, target_in', [('agent', 'a'), ('workflow', 'b')])
@pytest.mark.parametrize('named', [True, False])
async def test_it_takes_its_targets_namespace(
    service, triggers, entity_type, target_in, named
):
    await service.create_trigger(
        request(entity_type, namespace=target_in if named else None)
    )

    assert triggers.create.call_args.kwargs['namespace_id'] == f'ns-{target_in}'


async def test_any_other_namespace_is_refused(service, triggers):
    with pytest.raises(InvalidTriggerState, match="is not in namespace 'b'"):
        await service.create_trigger(request('agent', namespace='b'))

    triggers.create.assert_not_awaited()


async def test_an_agent_run_gets_the_triggers_namespace():
    processor = object.__new__(TriggerEventProcessor)
    processor._async_exec = Mock(create_and_enqueue_agent=AsyncMock())
    trigger = SimpleNamespace(
        id=uuid4(),
        name='on mail',
        entity_type='agent',
        entity_id=uuid4(),
        namespace_id='ns-a',
    )

    await processor._dispatch_inference(trigger, Mock(subject='s', sender='x'), [])

    kwargs = processor._async_exec.create_and_enqueue_agent.call_args.kwargs
    assert kwargs['namespace'] == 'ns-a'
