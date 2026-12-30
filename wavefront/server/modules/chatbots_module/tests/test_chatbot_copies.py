"""A chatbot and its copy have the same id. ``ns-b`` has the original and ``ns-a``
the copy, with other content."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from authz_module.scope import narrowed_to, use_scope, working_namespace
from chatbots_module.services.chat_inference_service import (
    ChatInferenceError,
    ChatInferenceService,
)
from chatbots_module.services.chat_session_service import ChatSessionService
from chatbots_module.services.chatbot_service import (
    ChatbotNotFoundError,
    ChatbotService,
)
from db_repo_module.models.chat_message import ChatMessage
from db_repo_module.models.chat_session import ChatSession
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.user import User
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from sqlalchemy import select

A, B = narrowed_to('ns-a'), narrowed_to('ns-b')
BOT = uuid.uuid4()
USER = uuid.uuid4()


@pytest.fixture
async def bots(test_session):
    async with test_session() as session:
        session.add_all(
            [Namespace(id='ns-a', name='a'), Namespace(id='ns-b', name='b')]
        )
        await session.flush()
        for namespace, original in (('ns-b', True), ('ns-a', False)):
            session.add(
                Chatbot(
                    id=BOT,
                    namespace_id=namespace,
                    is_original=original,
                    name='bot',
                    system_prompt=f'of {namespace}',
                    llm_config_id=uuid.uuid4(),
                    enabled=True,
                )
            )
        await session.commit()
    async with test_session() as session:
        await insert_minimal_row(session, User.__table__, id=USER)
        await session.commit()


def service(db_client, **llm):
    return ChatbotService(
        SQLAlchemyRepository(model=Chatbot, db_client=db_client),
        Mock(),
        Mock(**llm),
    )


def sessions(db_client):
    return ChatSessionService(
        SQLAlchemyRepository(model=ChatSession, db_client=db_client),
        SQLAlchemyRepository(model=ChatMessage, db_client=db_client),
    )


async def rows(test_session):
    async with test_session() as session:
        return {row.namespace_id: row for row in await session.scalars(select(Chatbot))}


async def test_reading_and_updating_take_the_copy(bots, db_client, test_session):
    chatbots = service(db_client)
    assert (await chatbots.get_chatbot(BOT)).system_prompt == 'of ns-b'
    with use_scope(A):
        assert (await chatbots.get_chatbot(BOT)).system_prompt == 'of ns-a'
        await chatbots.update_chatbot(BOT, system_prompt='new')

    found = await rows(test_session)
    assert found['ns-a'].system_prompt == 'new'
    assert found['ns-b'].system_prompt == 'of ns-b'


async def test_deleting_the_copy_twice_keeps_the_original(
    bots, db_client, test_session
):
    chatbots = service(db_client)
    with use_scope(A):
        await chatbots.delete_chatbot(BOT)
        with pytest.raises(ChatbotNotFoundError):
            await chatbots.delete_chatbot(BOT)
        # A deleted copy does not lead to the original.
        with pytest.raises(ChatbotNotFoundError):
            await chatbots.get_chatbot(BOT)

    found = await rows(test_session)
    assert (found['ns-a'].is_deleted, found['ns-b'].is_deleted) == (True, False)


async def test_a_session_stays_with_the_copy_it_was_opened_on(bots, db_client):
    chatbots, chat = service(db_client), sessions(db_client)
    with use_scope(B):
        await chat.create_session(await chatbots.get_chatbot(BOT), USER)
    with use_scope(A):
        session = await chat.create_session(await chatbots.get_chatbot(BOT), USER)
        listed = await chat.list_sessions(USER, chatbot_id=BOT)

    assert session.namespace_id == 'ns-a'
    assert [found.id for found in listed] == [session.id]
    # From anywhere, the session leads to its own chatbot.
    with use_scope(B):
        chatbot = await chatbots.get_chatbot(session.chatbot_id, session.namespace_id)
    assert chatbot.system_prompt == 'of ns-a'


async def test_the_llm_config_is_looked_up_from_the_chatbots_namespace(bots, db_client):
    looked_from = []

    async def config(_config_id):
        looked_from.append(working_namespace())
        return None

    chatbots = service(db_client, get_config=config)
    inference = ChatInferenceService(SimpleNamespace(get_runtime_config=config))
    with use_scope(A):
        chatbot = await chatbots.get_chatbot(BOT)

    with use_scope(B):
        with pytest.raises(ChatInferenceError):
            await inference.resolve_llm(chatbot)
    # Whoever asks.
    with use_scope(A):
        other = SimpleNamespace(
            namespace_id='default', llm_config_id=uuid.uuid4(), config=None
        )
        with pytest.raises(ChatInferenceError):
            await inference.resolve_llm(other)

    assert looked_from == ['ns-a', 'default']


async def test_an_update_checks_the_llm_config_from_the_copy(bots, db_client):
    looked_from = []

    async def config(_config_id):
        looked_from.append(working_namespace())
        return {'id': 'llm'}

    chatbots = service(db_client, get_config=AsyncMock(side_effect=config))
    with use_scope(A):
        await chatbots.update_chatbot(BOT, llm_config_id=uuid.uuid4())

    assert looked_from == ['ns-a']
