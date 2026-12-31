"""Clear what is cached and still says where something was before it moved, or that
it has no copy.

Runs after that is saved, so nothing here may fail it: what could not be cleared is a
warning, and moving the same things to where they are clears them again.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Tuple

from sqlalchemy import select

from agents_module.utils.entity_model import (
    API_SERVICE,
    DATASOURCE,
    KNOWLEDGE_BASE,
    LLM_CONFIG,
    STT_CONFIG,
    TELEPHONY_CONFIG,
    TTS_CONFIG,
    VOICE_AGENT,
    VOICE_TOOL,
    Entity,
)
from api_services_module.core.proxy import ApiProxy
from common_module.call_processing_cache import CallProcessingCacheInvalidator
from common_module.log.logger import logger
from db_repo_module.cache.application_cache import (
    DATASOURCES_CACHE_KEY,
    KNOWLEDGE_BASES_CACHE_KEY,
)
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.voice_agent import VoiceAgent
from llm_inference_config_module.services.llm_inference_config_service import (
    LlmInferenceConfigService,
)
from voice_agents_module.services.stt_config_service import SttConfigService
from voice_agents_module.services.telephony_config_service import (
    TelephonyConfigService,
)
from voice_agents_module.services.tool_service import ToolService
from voice_agents_module.services.tts_config_service import TtsConfigService
from voice_agents_module.services.voice_agent_service import VoiceAgentService
from voice_agents_module.utils.cache_utils import get_inbound_number_cache_key

# Each call may wait ten seconds for a call_processing that does not answer.
CALLS_AT_ONCE = 8

# A kind of cached copy in call_processing, and which one.
Copy = Tuple[str, str]


class MovedCaches:
    def __init__(
        self,
        db_client: Any,
        cache_manager: CacheManager,
        cache_invalidator: CallProcessingCacheInvalidator,
        api_proxy: ApiProxy,
        llm_inference_config_service: LlmInferenceConfigService,
        voice_agent_service: VoiceAgentService,
        tool_service: ToolService,
        tts_config_service: TtsConfigService,
        stt_config_service: SttConfigService,
        telephony_config_service: TelephonyConfigService,
    ):
        self._db_client = db_client
        self._cache_manager = cache_manager
        self._cache_invalidator = cache_invalidator
        self._api_proxy = api_proxy
        self._voice_agent_service = voice_agent_service
        self._tool_service = tool_service
        # Kinds with one copy here and one in call_processing, by what that calls them.
        self._configs = {
            LLM_CONFIG: ('llm_inference_config', llm_inference_config_service),
            TTS_CONFIG: ('tts_config', tts_config_service),
            STT_CONFIG: ('stt_config', stt_config_service),
            TELEPHONY_CONFIG: ('telephony_config', telephony_config_service),
        }
        self._clear_kind: Dict[str, Callable[[str], Awaitable[Iterable[Copy]]]] = {
            VOICE_AGENT: self._voice_agent,
            VOICE_TOOL: self._voice_tool,
            DATASOURCE: self._datasource,
            KNOWLEDGE_BASE: self._knowledge_base,
            API_SERVICE: self._api_service,
        }

    async def clear(
        self,
        entities: Iterable[Entity],
        done: str = 'Moved',
        retry: str = 'Move the same things again to retry.',
    ) -> List[Dict[str, Any]]:
        """Clear what is cached of these. Answers with warnings, which say what was
        ``done`` and how to ``retry``.

        Everything here first: call_processing reloads from floware as soon as it
        is told, and would get the old copy back.
        """
        uncleared: List[str] = []
        copies: Dict[Copy, None] = {}
        for entity in entities:
            name = f"{entity.kind.replace('_', ' ')} '{entity.name}'"
            try:
                copies.update(dict.fromkeys(await self._clear_here(entity)))
            except Exception as exc:
                logger.exception(f'Could not clear what is cached of {name}')
                uncleared.append(f'{name}: {type(exc).__name__}')

        warnings = []
        if uncleared:
            warnings.append(
                {
                    'problem': 'cache_not_cleared',
                    'message': f'{done}, but floware may go on using what it has '
                    f'cached, and an API service its old secrets. {retry}',
                    'copies': uncleared,
                }
            )
        untold = await self._tell_call_processing(list(copies))
        if untold:
            warnings.append(
                {
                    'problem': 'call_processing_not_told',
                    'message': f'{done}, but call_processing may go on using what '
                    f'it has cached for up to 24 hours. {retry} Ignore this if the '
                    'deployment has no call_processing.',
                    'copies': [' '.join(copy) for copy in untold],
                }
            )
        return warnings

    async def _clear_here(self, entity: Entity) -> Iterable[Copy]:
        """What call_processing has to be told about afterwards."""
        if entity.kind in self._configs:
            name, service = self._configs[entity.kind]
            await service.clear_cache(uuid.UUID(entity.id))
            return [(name, entity.id)]
        if entity.kind in self._clear_kind:
            return await self._clear_kind[entity.kind](entity.id)
        # Nothing cached, or an agent or workflow, whose copies the move marks itself.
        return []

    async def _voice_agent(self, agent_id: str) -> Iterable[Copy]:
        id = uuid.UUID(agent_id)
        await self._voice_agent_service.clear_cache(id)
        self._tool_service.clear_agent_cache(id)
        async with self._db_client.session() as session:
            found = await session.scalars(
                select(VoiceAgent.inbound_numbers).where(VoiceAgent.id == id)
            )
            numbers = [number for of_a_copy in found for number in of_a_copy or ()]
        for number in numbers:
            await self._cache_manager.aremove(get_inbound_number_cache_key(number))
        return [
            ('voice_agent', agent_id),
            *(('inbound_number', number) for number in numbers),
        ]

    async def _voice_tool(self, tool_id: str) -> Iterable[Copy]:
        agent_ids = await self._tool_service.clear_cache(uuid.UUID(tool_id))
        return [('voice_agent', str(agent_id)) for agent_id in agent_ids]

    async def _datasource(self, _id: str) -> Iterable[Copy]:
        await self._cache_manager.aremove(DATASOURCES_CACHE_KEY)
        return []

    async def _knowledge_base(self, _id: str) -> Iterable[Copy]:
        await self._cache_manager.aremove(KNOWLEDGE_BASES_CACHE_KEY)
        return []

    async def _api_service(self, service_id: str) -> Iterable[Copy]:
        await self._api_proxy.reload_everywhere(service_id)
        return []

    async def _tell_call_processing(self, copies: List[Copy]) -> List[Copy]:
        """Answers with those it could not be told about."""
        limit = asyncio.Semaphore(CALLS_AT_ONCE)

        async def tell(copy: Copy) -> bool:
            async with limit:
                return await self._cache_invalidator.invalidate(*copy)

        told = await asyncio.gather(*(tell(copy) for copy in copies))
        return [copy for copy, done in zip(copies, told) if not done]
