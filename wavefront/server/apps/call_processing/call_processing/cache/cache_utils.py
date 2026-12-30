"""Cache key generation utilities for voice agent configurations

The keys by id are hashes with a field per namespace, so that removing the key
forgets the id in every namespace. floware may share this Redis and prefix, so
the names differ from its own.
"""

from typing import Optional
from uuid import UUID


def get_voice_agent_cache_key(agent_id: UUID) -> str:
    """Hash of a voice agent, by the namespace that asked for it"""
    return f'voice_agent:ns:{agent_id}'


def get_llm_config_cache_key(config_id: UUID) -> str:
    """Hash of an LLM config, by the namespace of the agent using it"""
    return f'llm_inference_config:ns:{config_id}'


def get_tts_config_cache_key(config_id: UUID) -> str:
    """Hash of a TTS config, by the namespace of the agent using it"""
    return f'tts_config:ns:{config_id}'


def get_stt_config_cache_key(config_id: UUID) -> str:
    """Hash of an STT config, by the namespace of the agent using it"""
    return f'stt_config:ns:{config_id}'


def get_telephony_config_cache_key(config_id: UUID) -> str:
    """Hash of a telephony config, by the namespace of the agent using it"""
    return f'telephony_config:ns:{config_id}'


def get_tools_config_cache_key(agent_id: UUID) -> str:
    """Hash of voice agent tools, by the agent's namespace"""
    return f'voice_agent:ns:{agent_id}:tools'


def get_inbound_number_cache_key(phone_number: str) -> str:
    """Which agent, of which namespace, a number reaches"""
    return f'inbound_number:ns:{phone_number}'


def get_welcome_message_url_cache_key(
    agent_id: str, namespace_id: Optional[str]
) -> str:
    """A welcome message link; each copy of an agent has a file of its own"""
    return f'voice_agent_welcome_url:ns:{agent_id}:{namespace_id or ""}'
