"""Chatbots create their namespace through the shared namespace service."""

import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from chatbots_module.chatbots_container import ChatbotsContainer
from chatbots_module.services.chatbot_service import (
    ChatbotService,
    ChatbotValidationError,
)
from db_repo_module.models.namespace import Namespace
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector import providers
from namespaces_module.errors import NamespaceNotFoundError
from namespaces_module.services.namespace_service import NamespaceService
from sqlalchemy.exc import IntegrityError


async def test_a_namespace_created_through_a_chatbot_is_listed_at_once(db_client):
    # The console's list, served by its own instance of the service.
    listing = NamespaceService(
        SQLAlchemyRepository(model=Namespace, db_client=db_client)
    )
    (default,) = await listing.list_namespaces()

    container = ChatbotsContainer(
        db_client=db_client,
        cache_manager=Mock(),
        llm_inference_config_service=Mock(
            get_config=AsyncMock(return_value={'id': 'llm'})
        ),
    )
    # Only the namespace matters here; a real chatbot row needs an LLM config row.
    chatbots = Mock(create=AsyncMock(return_value=Mock()))
    container.chatbot_repository.override(providers.Object(chatbots))

    await container.chatbot_service().create_chatbot(
        name='bot',
        namespace='support',
        system_prompt='Be helpful',
        llm_config_id=uuid.uuid4(),
    )

    (namespace,) = [n for n in await listing.list_namespaces() if n != default]
    assert namespace['name'] == 'support'
    assert chatbots.create.await_args.kwargs['namespace_id'] == namespace['id']
    assert namespace['id'] != 'support'


@pytest.mark.parametrize(
    'namespace_check, reason',
    [
        (NamespaceNotFoundError('support'), "Namespace 'support' does not exist"),
        (None, "'bot' already exists in namespace 'support'"),
    ],
    ids=['namespace-deleted-meanwhile', 'name-taken'],
)
async def test_a_refused_insert_says_why(namespace_check, reason):
    service = ChatbotService(
        chatbot_repository=Mock(
            create=AsyncMock(side_effect=IntegrityError('INSERT', {}, Exception()))
        ),
        namespace_service=Mock(
            id_of=AsyncMock(return_value='ns-support'),
            get_or_create_namespace=AsyncMock(return_value={'id': 'ns-support'}),
            require_namespace=AsyncMock(side_effect=namespace_check),
        ),
        llm_inference_config_service=Mock(
            get_config=AsyncMock(return_value={'id': 'llm'})
        ),
    )

    with pytest.raises(ChatbotValidationError, match=reason):
        await service.create_chatbot(
            name='bot',
            namespace='support',
            system_prompt='Be helpful',
            llm_config_id=uuid.uuid4(),
        )
