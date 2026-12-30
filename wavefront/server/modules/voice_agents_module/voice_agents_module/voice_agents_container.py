from dependency_injector import containers, providers

from db_repo_module.models.telephony_config import TelephonyConfig
from db_repo_module.models.tts_config import TtsConfig
from db_repo_module.models.stt_config import SttConfig
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.voice_agent_tool import VoiceAgentTool
from db_repo_module.models.voice_agent_tool_association import VoiceAgentToolAssociation
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from voice_agents_module.services.telephony_config_service import TelephonyConfigService
from voice_agents_module.services.tts_config_service import TtsConfigService
from voice_agents_module.services.stt_config_service import SttConfigService
from voice_agents_module.services.voice_agent_service import VoiceAgentService
from voice_agents_module.services.twilio_service import TwilioService
from voice_agents_module.services.exotel_service import ExotelService
from voice_agents_module.services.smartflo_service import SmartfloService
from voice_agents_module.services.tts_generator_service import TTSGeneratorService
from voice_agents_module.services.tool_service import ToolService
from voice_agents_module.services.webrtc_room_client import WebRTCRoomClient
from voice_agents_module.services.call_prepare_client import CallPrepareClient
from common_module.config_loader import is_truthy


class VoiceAgentsContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    # External dependencies
    db_client = providers.Dependency()
    cache_manager = providers.Dependency()
    cloud_storage_manager = providers.Dependency()
    call_processing_cache_invalidator = providers.Dependency()
    secret_cipher = providers.Dependency()

    # Repositories
    telephony_config_repository = providers.Singleton(
        SQLAlchemyRepository[TelephonyConfig],
        model=TelephonyConfig,
        db_client=db_client,
    )

    tts_config_repository = providers.Singleton(
        SQLAlchemyRepository[TtsConfig],
        model=TtsConfig,
        db_client=db_client,
    )

    stt_config_repository = providers.Singleton(
        SQLAlchemyRepository[SttConfig],
        model=SttConfig,
        db_client=db_client,
    )

    llm_config_repository = providers.Singleton(
        SQLAlchemyRepository[LlmInferenceConfig],
        model=LlmInferenceConfig,
        db_client=db_client,
    )

    voice_agent_repository = providers.Singleton(
        SQLAlchemyRepository[VoiceAgent],
        model=VoiceAgent,
        db_client=db_client,
    )

    tool_repository = providers.Singleton(
        SQLAlchemyRepository[VoiceAgentTool],
        model=VoiceAgentTool,
        db_client=db_client,
    )

    tool_association_repository = providers.Singleton(
        SQLAlchemyRepository[VoiceAgentToolAssociation],
        model=VoiceAgentToolAssociation,
        db_client=db_client,
    )

    # Services
    telephony_config_service = providers.Singleton(
        TelephonyConfigService,
        telephony_config_repository=telephony_config_repository,
        cache_manager=cache_manager,
        cache_invalidator=call_processing_cache_invalidator,
        secret_cipher=secret_cipher,
    )

    tts_config_service = providers.Singleton(
        TtsConfigService,
        tts_config_repository=tts_config_repository,
        cache_manager=cache_manager,
        cache_invalidator=call_processing_cache_invalidator,
        secret_cipher=secret_cipher,
    )

    stt_config_service = providers.Singleton(
        SttConfigService,
        stt_config_repository=stt_config_repository,
        cache_manager=cache_manager,
        cache_invalidator=call_processing_cache_invalidator,
        secret_cipher=secret_cipher,
    )

    tts_generator_service = providers.Singleton(
        TTSGeneratorService,
    )

    voice_agent_service = providers.Singleton(
        VoiceAgentService,
        voice_agent_repository=voice_agent_repository,
        telephony_config_service=telephony_config_service,
        tts_config_service=tts_config_service,
        stt_config_service=stt_config_service,
        llm_config_repository=llm_config_repository,
        cache_manager=cache_manager,
        tts_generator_service=tts_generator_service,
        cloud_storage_manager=cloud_storage_manager,
        voice_agent_bucket=config.storage.application_bucket,
        cache_invalidator=call_processing_cache_invalidator,
    )

    twilio_service = providers.Singleton(
        TwilioService,
        call_processing_base_url=config.voice_agents.call_processing_base_url,
    )

    exotel_service = providers.Singleton(
        ExotelService,
        call_processing_base_url=config.voice_agents.call_processing_base_url,
        exotel_app_id=config.voice_agents.exotel_app_id,
    )

    smartflo_service = providers.Singleton(
        SmartfloService,
        call_processing_base_url=config.voice_agents.call_processing_base_url,
    )

    # Outbound calls: hands the ringing call's context to call_processing
    call_prepare_client = providers.Singleton(
        CallPrepareClient,
        call_processing_base_url=config.voice_agents.call_processing_base_url,
        passthrough_secret=config.env_config.passthrough_secret,
    )

    webrtc_room_client = providers.Singleton(
        WebRTCRoomClient,
        call_processing_base_url=config.voice_agents.call_processing_base_url,
        passthrough_secret=config.env_config.passthrough_secret,
        signaling_via_floware=providers.Callable(
            is_truthy, config.voice_agents.webrtc_signaling_via_floware
        ),
    )

    tool_service = providers.Singleton(
        ToolService,
        tool_repository=tool_repository,
        tool_association_repository=tool_association_repository,
        cache_manager=cache_manager,
        cache_invalidator=call_processing_cache_invalidator,
        voice_agent_repository=voice_agent_repository,
    )
