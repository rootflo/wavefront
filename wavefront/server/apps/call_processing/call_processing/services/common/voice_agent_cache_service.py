"""Voice agent cache service for fetching configs from Redis"""

import asyncio
import copy
import json
from typing import Dict, Any, List, Tuple, Optional
from uuid import UUID

from call_processing.cache.cache_manager import CacheManager
from call_processing.cache.cache_utils import (
    get_inbound_number_cache_key,
    get_voice_agent_cache_key,
    get_welcome_message_url_cache_key,
    get_llm_config_cache_key,
    get_tts_config_cache_key,
    get_stt_config_cache_key,
    get_telephony_config_cache_key,
    get_tools_config_cache_key,
)
from call_processing.log.logger import logger
from call_processing.services.common.floware_http_client import FlowareHttpClient
from call_processing.services.common.secret_memo import SecretMemo
from call_processing.services.common.tools.namespace_header import (
    with_floware_namespace,
)
from fastapi import HTTPException

CONFIG_CACHE_KEY_FUNCS = {
    'voice_agent': get_voice_agent_cache_key,
    'llm_inference_config': get_llm_config_cache_key,
    'tts_config': get_tts_config_cache_key,
    'stt_config': get_stt_config_cache_key,
    'telephony_config': get_telephony_config_cache_key,
    'tools': get_tools_config_cache_key,
}

# The secret-bearing key of each config type. Its value never goes to Redis;
# it is kept in the process-local memo only.
SECRET_KEYS: Dict[str, str] = {
    'llm_inference_config': 'api_key',
    'tts_config': 'api_key',
    'stt_config': 'api_key',
    'telephony_config': 'credentials',
}


def _split_secrets(
    config_type: str, config: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(public, secrets) of a config; telephony credentials come back as a dict"""
    public = dict(config)
    secret_key = SECRET_KEYS.get(config_type)
    if secret_key is None or secret_key not in public:
        return public, {}
    value = public.pop(secret_key)
    if secret_key == 'credentials' and isinstance(value, str):
        value = json.loads(value)
    return public, {secret_key: value}


class VoiceAgentCacheService:
    """Service for fetching voice agent configurations from Redis cache

    Redis holds configs without their secrets. The secrets (fetched in
    plaintext from floware) live only in a process-local memo, tagged with the
    config's `updated_at`; a mismatch with Redis means the config changed, so
    it is fetched again.
    """

    def __init__(
        self,
        cache_manager: CacheManager,
        floware_http_client: Optional[FlowareHttpClient] = None,
    ):
        self.cache_manager = cache_manager
        self.floware_http_client = floware_http_client
        self.cache_ttl = 3600 * 24
        # Staleness is caught by the updated_at check, so the memo can live as long
        # as the Redis entries it pairs with
        self._secret_memo = SecretMemo(max_entries=4096, ttl_seconds=self.cache_ttl)

    async def _fetch_missing_configs_from_api(
        self, missing_configs: List[Tuple[str, UUID]], namespace: Optional[str]
    ) -> Dict[str, Any]:
        """
        Fetch missing configs from floware API in parallel

        Args:
            missing_configs: List of (config_type, config_id) tuples
                            For 'tools', config_id is the agent_id
            namespace: The voice agent's; None for one cached without it

        Returns:
            Dict mapping config_type to fetched config data

        Raises:
            HTTPException: If any API call fails
        """
        if not self.floware_http_client:
            raise HTTPException(
                status_code=500,
                detail='Floware HTTP client not configured for API fallback',
            )

        # Create parallel fetch tasks
        tasks = []
        for config_type, config_id in missing_configs:
            if config_type == 'tools':
                # Tools are fetched by agent_id
                tasks.append(
                    self.floware_http_client.get_agent_tools(config_id, namespace)
                )
            else:
                # Other configs are fetched by config_id
                tasks.append(
                    self.floware_http_client.fetch_config(
                        config_type, config_id, namespace
                    )
                )

        try:
            # Execute all fetches in parallel
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Check for errors
            configs = {}
            errors = []

            for (config_type, config_id), result in zip(missing_configs, results):
                if isinstance(result, Exception):
                    error_msg = f'{config_type} {config_id}: {str(result)}'
                    errors.append(error_msg)
                    logger.error(f'Failed to fetch {error_msg}')
                elif result is None:
                    error_msg = f'{config_type} {config_id} not found (404)'
                    errors.append(error_msg)
                    logger.error(f'Config not found: {error_msg}')
                else:
                    configs[config_type] = result
                    logger.info(
                        f'Successfully fetched {config_type} {config_id} from API'
                    )

            if errors:
                raise HTTPException(
                    status_code=404,
                    detail=f"Failed to fetch configs from API: {', '.join(errors)}",
                )

            return configs

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f'Error in parallel config fetch: {e}', exc_info=True)
            raise

    async def cache_config(
        self,
        config_type: str,
        config_id: UUID,
        fetched: Any,
        namespace_id: Optional[str] = None,
    ) -> Tuple[bool, Any]:
        """Cache a config fetched from floware: the public part goes to Redis,
        the secrets to the process-local memo under its `updated_at`.

        `namespace_id` is who asked: for an agent the namespace it was asked for
        in, for the rest the agent's. Several can have the id, so both caches
        keep them apart.

        Returns whether the Redis write succeeded, and the config for the caller
        with its secrets merged in (copies, so the memo can't be mutated).
        """
        cache_key_func = CONFIG_CACHE_KEY_FUNCS[config_type]

        if config_type in SECRET_KEYS:
            public, secrets = _split_secrets(config_type, fetched)
            self._secret_memo.put(
                (config_type, str(config_id), namespace_id or ''),
                public.get('updated_at'),
                secrets,
            )
            usable = {**public, **copy.deepcopy(secrets)}
        else:
            public = usable = fetched

        success = await self.cache_manager.aset_json_field(
            cache_key_func(config_id),
            namespace_id or '',
            public,
            expiry=self.cache_ttl,
        )
        if config_type == 'tools':
            logger.info(
                f'Cached {len(public) if public else 0} tools for agent {config_id}'
            )
        else:
            logger.info(f'Cached {config_type} {config_id}')
        return success, usable

    def _memo_secrets(
        self,
        config_type: str,
        config_id: Any,
        namespace_id: Optional[str],
        public: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Memoised secrets for a cached config, if they match its `updated_at`"""
        entry = self._secret_memo.get((config_type, str(config_id), namespace_id or ''))
        if entry is None:
            return None
        updated_at, secrets = entry
        if updated_at != public.get('updated_at'):
            return None
        return secrets

    async def get_all_agent_configs(
        self,
        agent_id: UUID,
        *,
        require_telephony: bool = True,
        namespace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Fetch voice agent and all related configs from cache, with API fallback

        Strategy:
        1. Try fetching voice agent from cache
        2. If voice agent missing, fetch from floware API
        3. Try fetching all configs from cache (in parallel, off the event loop)
        4. Take each config's secrets from the memo when its `updated_at`
           matches the cached config
        5. Fetch configs missing from the cache, or whose secrets are not
           memoised, from floware API in parallel
        6. Cache the newly fetched configs (secrets to the memo only)
        7. If any API calls fail, raise HTTPException

        Args:
            agent_id: Voice agent UUID
            require_telephony: When False (browser / WebRTC), telephony config is
                optional and is not fetched or required.
            namespace_id: Which copy of the agent, when the caller knows. The
                rest is taken as seen from the agent's own namespace.

        Returns:
            {
                'agent': {...},
                'llm_config': {...},
                'tts_config': {...},
                'stt_config': {...},
                'telephony_config': {...} | None,
                'tools': {...}
            }
            with plaintext secrets merged in

        Raises:
            HTTPException: If agent not found or configs cannot be fetched
        """
        # Fetch voice agent from cache
        agent_key = get_voice_agent_cache_key(agent_id)
        asked = namespace_id or ''
        agent = await self.cache_manager.aget_json_field(agent_key, asked)

        # If agent not in cache, fetch from API
        if not agent:
            logger.info(f'Voice agent {agent_id} not found in cache, fetching from API')
            if not self.floware_http_client:
                logger.error(
                    f'Voice agent {agent_id} not found and no HTTP client configured'
                )
                raise HTTPException(
                    status_code=404, detail=f'Voice agent {agent_id} not found'
                )

            try:
                agent = await self.floware_http_client.fetch_voice_agent(
                    agent_id, namespace_id
                )
                if not agent:
                    raise HTTPException(
                        status_code=404,
                        detail=f'Voice agent {agent_id} not found in floware API',
                    )
                # Cache the fetched agent
                await self.cache_manager.aset_json_field(
                    agent_key, asked, agent, expiry=self.cache_ttl
                )
                logger.info(f'Cached voice agent {agent_id} from API')
            except Exception as e:
                logger.error(f'Failed to fetch voice agent {agent_id} from API: {e}')
                raise HTTPException(
                    status_code=404, detail=f'Voice agent {agent_id} not found'
                )

        namespace = agent.get('namespace_id')

        # Extract config IDs from agent
        llm_config_id = agent.get('llm_config_id')
        tts_config_id = agent.get('tts_config_id')
        stt_config_id = agent.get('stt_config_id')
        telephony_config_id = agent.get('telephony_config_id')

        if not all([llm_config_id, tts_config_id, stt_config_id]):
            logger.error(f'Voice agent {agent_id} missing required config IDs')
            raise HTTPException(
                status_code=500,
                detail=f'Voice agent {agent_id} has incomplete configuration',
            )

        config_ids = {
            'llm_inference_config': llm_config_id,
            'tts_config': tts_config_id,
            'stt_config': stt_config_id,
        }
        fetch_telephony = bool(require_telephony and telephony_config_id)
        if fetch_telephony:
            config_ids['telephony_config'] = telephony_config_id

        # Parallel Redis reads (each offloaded so they do not block the loop)
        cache_keys = {
            config_type: CONFIG_CACHE_KEY_FUNCS[config_type](config_id)
            for config_type, config_id in config_ids.items()
        }
        cache_keys['tools'] = get_tools_config_cache_key(agent_id)

        field = namespace or ''
        cached = await asyncio.gather(
            *(self.cache_manager.aget_json_field(k, field) for k in cache_keys.values())
        )
        by_type = dict(zip(cache_keys.keys(), cached))
        tools = by_type.pop('tools')

        # Configs with their secrets merged in, and those to fetch from floware
        configs: Dict[str, Optional[Dict[str, Any]]] = {}
        missing_configs = []
        for config_type, config_id in config_ids.items():
            data = by_type[config_type]
            if not data:
                missing_configs.append((config_type, config_id))
                continue
            # Secrets found in Redis (from older entries) are never used
            public, _ = _split_secrets(config_type, data)
            secrets = self._memo_secrets(config_type, config_id, namespace, public)
            if secrets is None:
                missing_configs.append((config_type, config_id))
                continue
            configs[config_type] = {**public, **copy.deepcopy(secrets)}
        if tools is None:
            missing_configs.append(('tools', agent_id))

        # If any configs are missing, fetch from API
        if missing_configs:
            logger.info(
                f'Missing {len(missing_configs)} configs for agent {agent_id}, '
                f'fetching from floware API: {missing_configs}'
            )

            # Fetch missing configs in parallel
            fetched_configs = await self._fetch_missing_configs_from_api(
                missing_configs, namespace
            )

            # Update local variables with fetched configs and cache them
            for config_type, config_id in missing_configs:
                _, usable = await self.cache_config(
                    config_type, config_id, fetched_configs[config_type], namespace
                )
                if config_type == 'tools':
                    tools = usable
                else:
                    configs[config_type] = usable

        llm_config = configs.get('llm_inference_config')
        tts_config = configs.get('tts_config')
        stt_config = configs.get('stt_config')
        telephony_config = configs.get('telephony_config')

        # Final validation — telephony only when required (phone path)
        required_ok = all([llm_config, tts_config, stt_config])
        if require_telephony:
            required_ok = required_ok and bool(telephony_config)

        if not required_ok:
            missing = []
            if not llm_config:
                missing.append(f'LLM config {llm_config_id}')
            if not tts_config:
                missing.append(f'TTS config {tts_config_id}')
            if not stt_config:
                missing.append(f'STT config {stt_config_id}')
            if require_telephony and not telephony_config:
                missing.append(f'Telephony config {telephony_config_id}')

            logger.error(f'Still missing configs after API fetch: {", ".join(missing)}')
            raise HTTPException(
                status_code=500,
                detail=f'Failed to fetch all required configs: {", ".join(missing)}',
            )

        # Default tools to empty list if not fetched
        if tools is None:
            tools = []
        # After the cache, so cached tools stay as floware sent them
        if tools and self.floware_http_client:
            tools = with_floware_namespace(
                tools, namespace, self.floware_http_client.base_url
            )

        logger.info(f'Successfully fetched all configs for voice agent {agent_id}')

        return {
            'agent': agent,
            'llm_config': llm_config,
            'tts_config': tts_config,
            'stt_config': stt_config,
            'telephony_config': telephony_config,
            'tools': tools,
        }

    async def prefetch_agent_configs(
        self,
        agent_ids: List[str],
        *,
        require_telephony: bool = False,
        namespace_id: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Warm Redis/API configs for allowlisted swap targets (best-effort)."""
        warmed: Dict[str, Dict[str, Any]] = {}
        unique = []
        seen = set()
        for raw in agent_ids:
            try:
                aid = str(UUID(str(raw)))
            except ValueError:
                continue
            if aid in seen:
                continue
            seen.add(aid)
            unique.append(aid)

        if not unique:
            return warmed

        results = await asyncio.gather(
            *[
                self.get_all_agent_configs(
                    UUID(aid),
                    require_telephony=require_telephony,
                    namespace_id=namespace_id,
                )
                for aid in unique
            ],
            return_exceptions=True,
        )
        for aid, result in zip(unique, results):
            if isinstance(result, BaseException):
                logger.warning(f'Prefetch failed for agent {aid}: {result}')
                continue
            warmed[aid] = result
        return warmed

    async def get_agent_by_inbound_number(
        self, phone_number: str
    ) -> Optional[Dict[str, Any]]:
        """
        Get voice agent by inbound phone number (with caching).

        Strategy:
        1. Try cache first, which holds the agent's id and namespace
        2. If cache miss, fetch from floware API
        3. Cache the mapping with 24-hour TTL
        4. Return full agent dict

        Args:
            phone_number: E.164 formatted phone number

        Returns:
            Voice agent dict or None if not found
        """
        cache_key = get_inbound_number_cache_key(phone_number)

        # Try cache first
        cached_owner = await self.cache_manager.aget_str(cache_key)
        if cached_owner:
            owner = json.loads(cached_owner)
            cached_agent_id = owner['agent_id']
            namespace_id = owner['namespace_id']
            logger.info(
                f'Cache hit for inbound number: {phone_number} -> agent {cached_agent_id}'
            )

            # Fetch agent from cache or API
            agent_key = get_voice_agent_cache_key(UUID(cached_agent_id))
            agent = await self.cache_manager.aget_json_field(
                agent_key, namespace_id or ''
            )

            if not agent and self.floware_http_client:
                # Agent not in cache, fetch from API
                try:
                    agent = await self.floware_http_client.fetch_voice_agent(
                        UUID(cached_agent_id), namespace_id
                    )
                    if agent:
                        # Cache the agent
                        await self.cache_manager.aset_json_field(
                            agent_key,
                            namespace_id or '',
                            agent,
                            expiry=self.cache_ttl,
                        )
                except Exception as e:
                    logger.error(
                        f'Failed to fetch agent {cached_agent_id} from API: {e}'
                    )

            # Another copy of the agent does not have the number
            if agent and agent.get('namespace_id') == namespace_id:
                return agent

        # Cache miss - fetch from floware API
        logger.info(f'Cache miss - fetching agent by inbound number: {phone_number}')

        if not self.floware_http_client:
            logger.error('No HTTP client configured for inbound number lookup')
            return None

        try:
            agent = await self.floware_http_client.get_agent_by_inbound_number(
                phone_number
            )

            if agent:
                agent_id = agent.get('id')
                namespace_id = agent.get('namespace_id')
                # Cache the inbound number -> agent mapping
                await asyncio.to_thread(
                    self.cache_manager.add,
                    cache_key,
                    json.dumps(
                        {'agent_id': str(agent_id), 'namespace_id': namespace_id}
                    ),
                    expiry=self.cache_ttl,
                )

                # Cache the agent itself
                agent_key = get_voice_agent_cache_key(UUID(agent_id))
                await self.cache_manager.aset_json_field(
                    agent_key, namespace_id or '', agent, expiry=self.cache_ttl
                )

                logger.info(f'Cached inbound number {phone_number} -> agent {agent_id}')
                return agent
            else:
                logger.warning(f'No agent found for inbound number: {phone_number}')
                return None

        except Exception as e:
            logger.error(
                f'Failed to fetch agent by inbound number {phone_number}: {e}',
                exc_info=True,
            )
            return None

    async def get_welcome_message_audio_url(
        self, agent_id: str, namespace_id: Optional[str] = None
    ) -> str:
        """
        Get welcome message audio URL for an agent (with caching).

        Strategy:
        1. Try cache first, under the agent's id and namespace
        2. If cache miss, fetch from floware API
        3. Cache the URL with ~2 hour TTL (same as floware)

        Args:
            agent_id: Voice agent UUID (string)
            namespace_id: Which copy of the agent, when the caller knows

        Returns:
            Presigned URL for welcome message audio or empty string if not available
        """
        cache_key = get_welcome_message_url_cache_key(agent_id, namespace_id)

        # Try cache first
        cached_url = self.cache_manager.get_str(cache_key)
        if cached_url:
            logger.info(f'Cache hit for welcome message URL: {agent_id}')
            return cached_url

        # Cache miss - fetch from floware API
        logger.info(f'Cache miss - fetching welcome message URL for agent: {agent_id}')

        if not self.floware_http_client:
            logger.error('No HTTP client configured for welcome message URL fetch')
            return ''

        try:
            url = await self.floware_http_client.get_welcome_message_audio_url(
                agent_id, namespace_id
            )

            if url:
                # Cache URL with ~2 hour TTL (7100 seconds - matches floware)
                self.cache_manager.add(cache_key, url, expiry=7100)
                logger.info(f'Cached welcome message URL for agent {agent_id}')
                return url
            else:
                logger.warning(f'No welcome message URL for agent: {agent_id}')
                return ''

        except Exception as e:
            logger.error(
                f'Failed to fetch welcome message URL for agent {agent_id}: {e}',
                exc_info=True,
            )
            return ''
