"""A trigger of an id that two namespaces have means the one in its own.

``ns-a`` has the original and ``ns-b`` a copy with another name.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from db_repo_module.models.agent import Agent
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.workflow import Workflow
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from triggers_module.models.trigger_schemas import CreateTriggerRequest
from triggers_module.services.trigger_crud_service import TriggerCrudService
from triggers_module.services.trigger_event_processor import TriggerEventProcessor

ID = uuid4()


@pytest.fixture
async def repositories(test_session, db_client):
    async with test_session() as session:
        session.add_all([Namespace(id=f'ns-{n}', name=n) for n in ('a', 'b')])
        await session.commit()
    async with test_session() as session:
        for model in (Agent, Workflow):
            for namespace, is_original in (('ns-a', True), ('ns-b', False)):
                await insert_minimal_row(
                    session,
                    model.__table__,
                    id=ID,
                    namespace=namespace,
                    is_original=is_original,
                    name=f'in-{namespace}',
                    current_version=1,
                )
        await session.commit()
    return {
        'agent': SQLAlchemyRepository(Agent, db_client),
        'workflow': SQLAlchemyRepository(Workflow, db_client),
    }


@pytest.mark.parametrize('entity_type', ['agent', 'workflow'])
@pytest.mark.parametrize('named, meant', [('b', 'ns-b'), (None, 'ns-a')])
async def test_it_lives_where_the_named_copy_is(
    entity_type, named, meant, repositories, test_session
):
    trigger = Mock(id=uuid4(), status='active')
    triggers = Mock(
        create=AsyncMock(return_value=trigger),
        find_one_and_update=AsyncMock(return_value=trigger),
        session=test_session,
    )
    connection = Mock(id=uuid4(), provider='gmail', mailbox_email='a@example.com')
    service = TriggerCrudService(
        trigger_repository=triggers,
        agent_repository=repositories['agent'],
        workflow_repository=repositories['workflow'],
        email_connection_service=Mock(
            require_active=AsyncMock(return_value=connection)
        ),
        gmail_watch_config=Mock(),
    )
    service._start_watch = AsyncMock(return_value={})

    await service.create_trigger(
        CreateTriggerRequest(
            name='on mail',
            provider='gmail',
            entity_type=entity_type,
            entity_id=ID,
            connection_id=uuid4(),
            namespace=named,
        )
    )

    assert triggers.create.call_args.kwargs['namespace_id'] == meant


@pytest.mark.parametrize('namespace', ['ns-a', 'ns-b'])
async def test_an_event_runs_the_workflow_of_the_triggers_namespace(
    namespace, repositories
):
    processor = object.__new__(TriggerEventProcessor)
    processor._workflows = repositories['workflow']
    processor._async_exec = Mock(create_and_enqueue_workflow=AsyncMock())
    trigger = SimpleNamespace(
        id=uuid4(),
        name='on mail',
        entity_type='workflow',
        entity_id=ID,
        namespace_id=namespace,
    )

    await processor._dispatch_inference(
        trigger, SimpleNamespace(subject='s', sender='a@example.com'), []
    )

    enqueued = processor._async_exec.create_and_enqueue_workflow.call_args.kwargs
    assert enqueued['workflow_name'] == f'in-{namespace}'
    assert enqueued['namespace'] == namespace
