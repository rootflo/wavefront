"""Creating a badly named namespace is a 400, whether asked for directly or by
creating an agent, workflow or chatbot in it. Creating one of those in a namespace that
does not exist is a 404 in `enforce`.

Tested here because the handler that answers it is registered by floware.
"""

import importlib.util
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from agents_module.agents_container import AgentsContainer
from agents_module.controllers import agent_controller, workflow_controller
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.workflow_crud_service import WorkflowCrudService
from chatbots_module.chatbots_container import ChatbotsContainer
from chatbots_module.controllers import chatbot_controller
from chatbots_module.services.chatbot_service import ChatbotService
from common_module.common_container import CommonContainer
from dependency_injector import providers
from fastapi import FastAPI
from fastapi.testclient import TestClient
from namespaces_module.controllers import namespace_controller
from namespaces_module.errors import NamespaceNotFoundError
from namespaces_module.namespaces_container import NamespacesContainer
from namespaces_module.services.namespace_service import NamespaceService

# Load the module from its file: importing the floware.app package builds the DI
# container, which needs the full deployment environment.
_spec = importlib.util.spec_from_file_location(
    'floware_exception_handlers_for_namespaces',
    Path(__file__).resolve().parents[1] / 'floware' / 'app' / 'exception_handlers.py',
)
_handlers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_handlers)

CONTROLLERS = [
    agent_controller,
    workflow_controller,
    chatbot_controller,
    namespace_controller,
]


def crud_service(service_class, namespace_service):
    """A real create flow up to the namespace step, past YAML validation."""
    service = object.__new__(service_class)
    service._validate_yaml_content = AsyncMock()
    service.namespace_service = namespace_service
    service.agent_repository = service.workflow_repository = Mock()
    return service


@pytest.fixture
def namespace_repository():
    return Mock(
        find_one=AsyncMock(return_value=None),
        create=AsyncMock(),
        session=lambda: nullcontext(AsyncMock()),
    )


@pytest.fixture
def client(namespace_repository, patch_is_admin, made_up_namespaces):
    patch_is_admin()
    namespaces = NamespaceService(namespace_repository)
    namespaces_container = NamespacesContainer()
    namespaces_container.namespace_service.override(providers.Object(namespaces))

    agents = AgentsContainer()
    agents.tool_loader.override(providers.Object(Mock()))
    agents.agent_crud_service.override(
        providers.Object(crud_service(AgentCrudService, namespaces))
    )
    agents.workflow_crud_service.override(
        providers.Object(crud_service(WorkflowCrudService, namespaces))
    )
    chatbots = ChatbotsContainer()
    chatbots.chatbot_service.override(
        providers.Object(
            ChatbotService(
                chatbot_repository=Mock(),
                namespace_service=namespaces,
                llm_inference_config_service=Mock(
                    get_config=AsyncMock(return_value={'id': 'llm'})
                ),
            )
        )
    )

    wired = [agents, chatbots, namespaces_container, CommonContainer()]
    for container in wired:
        container.wire(modules=CONTROLLERS)

    app = FastAPI()
    _handlers.register_exception_handlers(app, is_dev=False)
    app.include_router(agent_controller.agents_router)
    app.include_router(workflow_controller.workflows_router)
    app.include_router(chatbot_controller.chatbot_router)
    app.include_router(namespace_controller.namespace_router)
    yield TestClient(app, raise_server_exceptions=False)

    for container in wired:
        container.unwire()


def create_agent(client, namespace):
    return client.post(
        '/v1/agent-management/agents/a1',
        params={'namespace': namespace},
        content='agent: {}',
    )


def create_workflow(client, namespace):
    return client.post(
        '/v1/workflow-management/workflows/w1',
        params={'namespace': namespace},
        content='arium: {}',
    )


def create_chatbot(client, namespace):
    return client.post(
        '/v1/chatbots',
        json={
            'name': 'bot',
            'namespace': namespace,
            'system_prompt': 'Be helpful',
            'llm_config_id': str(uuid.uuid4()),
        },
    )


def create_namespace(client, namespace):
    return client.post('/v1/namespaces', json={'name': namespace})


@pytest.mark.parametrize(
    'create', [create_agent, create_workflow, create_chatbot, create_namespace]
)
def test_a_bad_new_namespace_is_a_400_with_the_reason(
    client, namespace_repository, create
):
    response = create(client, 'my ns')

    assert response.status_code == 400
    assert 'Invalid namespace name' in response.json()['meta']['error']
    namespace_repository.create.assert_not_awaited()


@pytest.mark.parametrize('create', [create_agent, create_workflow, create_chatbot])
def test_a_namespace_that_does_not_exist_is_a_404(client, monkeypatch, create):
    missing = AsyncMock(side_effect=NamespaceNotFoundError('suport'))
    monkeypatch.setattr(NamespaceService, 'get_or_create_namespace', missing)

    response = create(client, 'suport')

    assert response.status_code == 404
    assert "'suport' does not exist" in response.json()['meta']['error']
