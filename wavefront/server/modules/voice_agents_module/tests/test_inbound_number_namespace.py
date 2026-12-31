"""A phone number reaches one agent in the whole deployment."""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from authz_module import enforcement
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
)
from voice_agents_module.services.voice_agent_service import VoiceAgentService

NUMBER = '+14155550100'


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.mark.parametrize(
    'mode, owner, named',
    [('off', 'b', True), ('enforce', 'a', True), ('enforce', 'b', False)],
)
async def test_a_taken_number_does_not_name_a_hidden_agent(mode, owner, named):
    agent = SimpleNamespace(id=uuid.uuid4(), name='their agent', namespace_id=owner)

    async def scalars(query):
        assert current_scope() == whole_deployment()
        return SimpleNamespace(all=lambda: [agent])

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(scalars=scalars)

    service = object.__new__(VoiceAgentService)
    service.voice_agent_repository = SimpleNamespace(session=session)
    enforcement.configure(mode)

    with use_scope(narrowed_to('a')):
        valid, message = await service._validate_language_and_phone_config(
            inbound_numbers=[NUMBER],
            outbound_numbers=[],
            supported_languages=['en'],
            default_language='en',
            tts_config_id=uuid.uuid4(),
            stt_config_id=uuid.uuid4(),
        )

    assert not valid
    assert NUMBER in message
    assert ('their agent' in message) == named
