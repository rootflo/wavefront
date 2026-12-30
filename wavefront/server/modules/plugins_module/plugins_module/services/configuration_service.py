"""Service for the namespaced runtime configuration store.

Holds static reference data that deterministic workflow steps need at execution
time — thresholds, limits, lookup tables. The `value` is an
arbitrary JSON document that wavefront never interprets.
"""

import json
import re
from typing import Any, Dict, List, Optional

from authz_module.enforcement import is_usable
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.agentic_configuration import AgenticConfiguration
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from common_module.log.logger import logger
from namespaces_module.services.namespace_service import NamespaceService

# Configs are static and read on every workflow run, so they cache well. Writes
# invalidate explicitly, making the TTL a backstop rather than the mechanism.
CONFIGURATION_CACHE_TTL_SECONDS = 60 * 60


# Keys are a URL path segment, so they are restricted to what addresses cleanly.
# Same rule as agents_module's validate_agent_workflow_name.
CONFIGURATION_KEY_PATTERN = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]*$')


def get_configuration_cache_key(namespace: str, key: str) -> str:
    return f'configuration:{namespace}:{key}'


class ConfigurationAlreadyExistsError(Exception):
    """A configuration with this (namespace, key) already exists."""


class InvalidConfigurationKeyError(Exception):
    """The configuration key cannot be addressed in a URL path.

    Keys are a path segment in /v1/configurations/{namespace}/{key}, and the
    ASGI server percent-decodes the path before routing — so a key containing
    '/' is unreachable even when the client encodes it as %2F. A POST would
    create the row and every subsequent GET/PUT/DELETE would 404 on it.

    The pattern matches validate_agent_workflow_name in agents_module, which
    restricts agent and workflow names for the same reason. It is duplicated
    rather than imported to avoid giving plugins_module a dependency on
    agents_module.
    """


class InvalidConfigurationValueError(Exception):
    """The configuration document is null.

    Refused on write for two reasons. A null document is meaningless — there is
    nothing for a workflow to read out of it. And it would be unreachable:
    `value` is jsonb NOT NULL, but SQLAlchemy maps Python None onto JSON `null`
    rather than SQL NULL (none_as_null is False by default), so the row stores
    successfully and then reads back as None — indistinguishable from "no such
    configuration". GET would answer 404 for a row DELETE could still find.

    Rejecting it here is what lets None mean exactly one thing on read.
    """


class ConfigurationService:
    def __init__(
        self,
        configuration_repository: SQLAlchemyRepository[AgenticConfiguration],
        namespace_service: NamespaceService,
        cache_manager: CacheManager,
    ) -> None:
        self.configuration_repository = configuration_repository
        self.namespace_service = namespace_service
        self.cache_manager = cache_manager
        # By name, of namespaces that a configuration was found in.
        self._namespace_ids: Dict[str, str] = {}

    @staticmethod
    def _assert_key_addressable(key: str) -> None:
        if not CONFIGURATION_KEY_PATTERN.match(key or ''):
            raise InvalidConfigurationKeyError(
                f"Configuration key '{key}' is invalid. It must start with a "
                'letter or number and contain only letters, numbers, hyphens '
                'and underscores — the key is a URL path segment, so a key '
                "containing '/' could be created but never read back."
            )

    @staticmethod
    def _assert_value_not_null(value: Any) -> None:
        # Guarded in the service, not just the controller, so the invariant
        # holds for every caller — it is what makes `get_value` returning None
        # unambiguously mean "no such configuration".
        if value is None:
            raise InvalidConfigurationValueError(
                'Configuration value cannot be null. Store an object, array or '
                'scalar; use DELETE to remove a configuration.'
            )

    def _invalidate(self, namespace_id: str, key: str) -> None:
        try:
            self.cache_manager.remove(get_configuration_cache_key(namespace_id, key))
        except Exception as e:
            # A stale cache entry is recoverable (it expires); failing the write
            # after the row is committed is not.
            logger.warning(
                f'Failed to invalidate configuration cache '
                f'for {namespace_id}/{key}: {e}'
            )

    async def get_value(self, namespace: str, key: str) -> Optional[Any]:
        """Return the config document, or None if there is no such key.

        None is unambiguous here only because writes refuse a null document —
        see InvalidConfigurationValueError. Every other falsy document (0, "",
        [], {}) is a real value and is returned as-is.

        This is the hot path — every workflow run that uses a config node hits it.
        So a cached one is returned without asking the database for anything.
        """
        remembered = self._namespace_ids.pop(namespace, None)
        namespace_id = remembered or await self.namespace_service.id_of(namespace)
        usable = is_usable(namespace_id, 'agentic_configurations', f'{namespace}/{key}')

        cache_key = get_configuration_cache_key(namespace_id, key)
        try:
            cached = self.cache_manager.get_str(cache_key) if usable else None
            if cached is not None:
                value = json.loads(cached)
                self._namespace_ids[namespace] = namespace_id
                return value
        except Exception as e:
            logger.warning(f'Configuration cache read failed for {cache_key}: {e}')

        if remembered:
            # Perhaps that namespace was deleted, and a new one has its name.
            return await self.get_value(namespace, key)
        if not usable:
            return None

        configuration = await self.configuration_repository.find_one(
            namespace_id=namespace_id, key=key
        )
        if not configuration:
            return None

        self._namespace_ids[namespace] = namespace_id
        try:
            self.cache_manager.add(
                cache_key,
                json.dumps(configuration.value),
                expiry=CONFIGURATION_CACHE_TTL_SECONDS,
            )
        except Exception as e:
            logger.warning(f'Configuration cache write failed for {cache_key}: {e}')

        return configuration.value

    async def create(
        self,
        namespace: str,
        key: str,
        value: Any,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._assert_key_addressable(key)
        self._assert_value_not_null(value)
        namespace_id = await self.namespace_service.require_namespace(namespace)

        if await self.configuration_repository.find_one(
            namespace_id=namespace_id, key=key
        ):
            raise ConfigurationAlreadyExistsError(
                f"Configuration '{key}' already exists in namespace '{namespace}'. "
                'Use PUT to replace it.'
            )

        configuration = await self.configuration_repository.create(
            namespace_id=namespace_id, key=key, value=value, description=description
        )
        self._invalidate(namespace_id, key)
        return AgenticConfiguration.to_dict(configuration)

    async def upsert(
        self,
        namespace: str,
        key: str,
        value: Any,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._assert_key_addressable(key)
        self._assert_value_not_null(value)
        namespace_id = await self.namespace_service.require_namespace(namespace)

        # The repository's upsert returns None, so the row is read back to
        # report what was actually stored (including the server-set timestamps).
        await self.configuration_repository.upsert(
            filters={'namespace_id': namespace_id, 'key': key},
            value=value,
            description=description,
        )
        self._invalidate(namespace_id, key)

        configuration = await self.configuration_repository.find_one(
            namespace_id=namespace_id, key=key
        )
        return AgenticConfiguration.to_dict(configuration)

    async def delete(self, namespace: str, key: str) -> bool:
        namespace_id = await self.namespace_service.id_of(namespace)
        existing = await self.configuration_repository.find_one(
            namespace_id=namespace_id, key=key
        )
        if not existing:
            return False

        await self.configuration_repository.delete_all(
            namespace_id=namespace_id, key=key
        )
        self._invalidate(namespace_id, key)
        return True

    async def list(self, namespace: Optional[str] = None) -> List[Dict[str, Any]]:
        """List configurations as metadata only.

        `value` is omitted: a document can be large, and a listing is for
        discovery, not for reading the documents.
        """
        filters = {}
        if namespace:
            filters['namespace_id'] = await self.namespace_service.id_of(namespace)
        configurations = await self.configuration_repository.find(**filters)
        return [
            {
                'id': str(configuration.id),
                'namespace_id': configuration.namespace_id,
                'key': configuration.key,
                'description': configuration.description,
                'created_at': configuration.created_at.isoformat(),
                'updated_at': configuration.updated_at.isoformat(),
            }
            for configuration in configurations
        ]
