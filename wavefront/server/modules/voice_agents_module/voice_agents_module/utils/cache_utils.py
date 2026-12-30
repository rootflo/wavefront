from uuid import UUID


def get_telephony_config_cache_key(config_id: UUID) -> str:
    """Generate cache key for a telephony config"""
    return f'telephony_config:copies:{config_id}'


def get_telephony_configs_list_cache_key() -> str:
    """Generate cache key for telephony configs list"""
    return 'telephony_configs:list:v2'


def get_tts_config_cache_key(config_id: UUID) -> str:
    """Generate cache key for a TTS config"""
    return f'tts_config:copies:{config_id}'


def get_tts_configs_list_cache_key() -> str:
    """Generate cache key for TTS configs list"""
    return 'tts_configs:list:v2'


def get_stt_config_cache_key(config_id: UUID) -> str:
    """Generate cache key for an STT config"""
    return f'stt_config:copies:{config_id}'


def get_stt_configs_list_cache_key() -> str:
    """Generate cache key for STT configs list"""
    return 'stt_configs:list:v2'


def get_voice_agent_cache_key(agent_id: UUID) -> str:
    """Generate cache key for a voice agent"""
    return f'voice_agent:copies:{agent_id}'


def get_voice_agents_list_cache_key() -> str:
    """Generate cache key for voice agents list (summary fields only)."""
    return 'voice_agents:list:v2'


def get_welcome_message_url_cache_key(agent_id: UUID, namespace_id: str) -> str:
    """Generate cache key for a voice agent's welcome message presigned URL"""
    return f'voice_agent_welcome_url:{agent_id}:{namespace_id}'


def get_inbound_number_cache_key(phone_number: str) -> str:
    """Generate cache key for which agent, of which namespace, a number reaches"""
    return f'inbound_number:copies:{phone_number}'
