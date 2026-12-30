"""Service registry for managing service definitions."""

import itertools
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Collection, Dict, List, Optional, Set, Tuple
from ..models.service import ServiceDefinition
from .parser import ServiceDefinitionParser
from authz_module import AccessDenied
from authz_module.scope import narrowed_to, system_scope, use_scope
from common_module.blocking_io import BlockingPoolBusyError
from common_module.log.logger import logger
from db_repo_module.copies import choose
from ..core.manager import ApiServicesManager
from ..secrets.references import find_definition_refs, substitute_definition

if TYPE_CHECKING:
    from ..secrets.secret_store_service import SecretStoreService


class ServiceNotFoundError(ValueError):
    """No service with this id in the database."""


# The namespace id and the service id. A namespace of None is only unknown when
# registering; when removing it means every copy.
ServiceKey = Tuple[Optional[str], str]


@dataclass
class ServiceCopy:
    """One namespace's copy of a service."""

    namespace_id: Optional[str]
    is_original: bool
    # As stored, references kept. None if it could not be read.
    definition: Optional[ServiceDefinition] = None
    # References resolved. None if that failed: it serves no requests then.
    execution: Optional[ServiceDefinition] = None
    # ``choose`` asks only if there were two originals.
    created_at: datetime = datetime.min


class ServiceRegistry:
    """
    Registry for managing service definitions.

    Provides CRUD operations for service definitions and handles
    loading from YAML files.

    Each service is held twice: the definition as written, whose
    `${secrets.NAME}` references read paths show, and an execution copy with
    the references resolved, which auth and the pipelines use. The execution
    copy only lives in memory.

    Several namespaces can have the same service id. Every copy is held, and
    ``copies.choose`` says which one an id means at the time it is asked.
    """

    def __init__(
        self,
        api_service_manager: Optional[ApiServicesManager] = None,
        secret_store: Optional['SecretStoreService'] = None,
    ):
        """
        Initialize service registry.

        Args:
            api_service_manager: Source of the stored service definitions
            secret_store: Resolves `${secrets.NAME}` references
        """
        self.api_service_manager = api_service_manager
        self.secret_store = secret_store

        # service id -> namespace id -> that copy
        self._copies: Dict[str, Dict[Optional[str], ServiceCopy]] = {}
        # secret name -> the services that reference it
        self._secret_refs: Dict[str, Set[ServiceKey]] = {}
        # One registry-wide counter, ticked by every load start and removal; per
        # service, the tick of the last removal and of the load that registered
        # last. A load registers only if it started after both, so a slow, older
        # fetch can't bring back a removed service or overwrite a newer
        # definition. Loads of ids that don't exist leave nothing behind.
        self._seq = itertools.count(1)
        self._removed_at: Dict[ServiceKey, int] = {}
        self._registered_seq: Dict[ServiceKey, int] = {}
        self.parser = ServiceDefinitionParser()

    def register_service(
        self,
        service_definition: ServiceDefinition,
        execution_definition: Optional[ServiceDefinition] = None,
        namespace_id: Optional[str] = None,
        is_original: bool = True,
    ):
        """
        Register a service definition.

        Args:
            service_definition: Service definition as stored
            execution_definition: Copy with secrets resolved, if it differs
            namespace_id: Whose it is. Unknown means hidden from every namespace
            is_original: Whether the id means this one when no namespace is named
        """
        self._put(
            service_definition.id,
            ServiceCopy(
                namespace_id,
                is_original,
                service_definition,
                execution_definition or service_definition,
            ),
        )

    def deregister_service(self, service_id: str, namespace_id: Optional[str] = None):
        """
        Remove a service from the runtime registry.

        Also fences it: a load of it that started before now is dropped,
        so a slow, older fetch can't bring the service back.

        Args:
            service_id: Service identifier
            namespace_id: Whose copy. None removes every copy
        """
        self._removed_at[(namespace_id, service_id)] = next(self._seq)
        gone = (
            list(self._copies.get(service_id, {}))
            if namespace_id is None
            else [namespace_id]
        )
        for namespace in gone:
            self._drop(namespace, service_id)
        logger.info(f'Service removed from runtime: {service_id}')

    def get_service(self, service_id: str) -> Optional[ServiceDefinition]:
        """
        Get the execution copy of a service, secrets resolved.

        Args:
            service_id: Service identifier

        Returns:
            ServiceDefinition if found, None otherwise
        """
        meant = self._meant(service_id)
        return meant.execution if meant else None

    def get_service_definition(self, service_id: str) -> Optional[ServiceDefinition]:
        """The service as stored, with `${secrets.NAME}` references unresolved."""
        meant = self._meant(service_id)
        return meant.definition if meant else None

    def namespace_of(self, service_id: str) -> Optional[str]:
        """Whose copy the id means."""
        meant = self._meant(service_id)
        return meant.namespace_id if meant else None

    def copies_of(self, service_id: Optional[str] = None) -> List[ServiceCopy]:
        """Every registered copy, of one service or of all."""
        if service_id is not None:
            return list(self._copies.get(service_id, {}).values())
        return [copy for copies in self._copies.values() for copy in copies.values()]

    def referencing_copies(self, secret_name: str) -> List[ServiceKey]:
        """The registered services that reference `secret_name`, sorted by id."""
        return sorted(
            self._secret_refs.get(secret_name, ()),
            key=lambda key: (key[1], key[0] or ''),
        )

    def services_referencing(self, secret_name: str) -> List[str]:
        """Ids of the registered services that reference `secret_name`, sorted."""
        return sorted({id for _, id in self._secret_refs.get(secret_name, ())})

    def get_all_services(self) -> Dict[str, ServiceDefinition]:
        """One execution copy of every service id that has one."""
        return {
            copy.execution.id: copy.execution
            for copy in self.copies_of()
            if copy.execution
        }

    def get_service_ids(self) -> List[str]:
        """Get list of all registered service IDs."""
        return list(self.get_all_services())

    def get_definition_ids(self) -> List[str]:
        """Ids of every loaded definition, including services that failed to resolve."""
        return list(
            dict.fromkeys(
                copy.definition.id for copy in self.copies_of() if copy.definition
            )
        )

    def remove_service(self, service_id: str) -> bool:
        """
        Remove a service definition, every copy of it.

        Args:
            service_id: Service identifier

        Returns:
            True if service was removed, False if not found
        """
        if any(copy.execution for copy in self.copies_of(service_id)):
            self.deregister_service(service_id)
            return True
        self._removed_at[(None, service_id)] = next(self._seq)
        return False

    def _meant(self, service_id: str) -> Optional[ServiceCopy]:
        # Among all copies, also broken ones: a namespace with a broken copy
        # must not get the original's.
        return choose(self.copies_of(service_id))

    def _put(self, service_id: str, copy: ServiceCopy):
        self._copies.setdefault(service_id, {})[copy.namespace_id] = copy
        names = find_definition_refs(copy.definition) if copy.definition else set()
        self._index_refs((copy.namespace_id, service_id), names)

    def _drop(self, namespace_id: Optional[str], service_id: str):
        copies = self._copies.get(service_id, {})
        copies.pop(namespace_id, None)
        if not copies:
            self._copies.pop(service_id, None)
        self._index_refs((namespace_id, service_id), set())

    def _ensure_manager(self):
        if not self.api_service_manager:
            raise RuntimeError('API services manager is not configured')

    async def load_from_db(self):
        self._ensure_manager()

        with system_scope('loading every API service'):
            services = await self.api_service_manager.get_all_api_services() or []
        self.clear_all()

        for service in services:
            try:
                yaml_content = await self.api_service_manager.fetch_service_def(service)
                service_definition = self.parser.parse_yaml_string(yaml_content)
            except BlockingPoolBusyError:
                raise  # retryable overload: don't silently drop services
            except Exception as e:
                # One unreadable definition must not keep the others from loading.
                logger.error(
                    f'Skipping service {getattr(service, "id", service)}: definition unreadable: {e}'
                )
                self._put(
                    service.id,
                    ServiceCopy(service.namespace_id, service.is_original),
                )
                continue
            try:
                execution_definition = await self.resolve_secrets(
                    service_definition, service.namespace_id
                )
            except Exception as e:
                # One service with a bad reference must not keep the others from
                # loading. It gets no execution copy, so it serves no requests, but
                # it stays indexed so its secrets cannot be deleted from under it.
                # Read paths still list it, so it can be fixed from the console.
                self._put(
                    service_definition.id,
                    ServiceCopy(
                        service.namespace_id, service.is_original, service_definition
                    ),
                )
                logger.error(
                    f'Skipping service {service_definition.id}: failed to resolve its secrets: {e}'
                )
                continue
            self.register_service(
                service_definition,
                execution_definition,
                service.namespace_id,
                service.is_original,
            )

        loaded = len(self.get_all_services())
        logger.info(f'Loaded {loaded} service definitions from db')

    async def load_service_from_db(
        self, service_id: str, namespace_id: Optional[str] = None
    ):
        """Load every copy of a service, or only that of ``namespace_id``.

        A failure is raised if it was the only copy asked for, or the one the id
        means here. The other copies are loaded anyway.
        """
        self._ensure_manager()
        seq = next(self._seq)

        # Loaded for everyone. Who may use it is checked on each use.
        with system_scope('loading an API service'):
            services = await self.api_service_manager.get_api_service_copies(service_id)
        wanted = [
            service
            for service in services
            if namespace_id is None or service.namespace_id == namespace_id
        ]
        if not wanted:
            raise ServiceNotFoundError(
                f'No service definition found for service: {service_id}'
            )

        failed: Dict[str, Exception] = {}
        for service in wanted:
            try:
                await self._load_copy(service_id, service, seq, len(services) > 1)
            except (AccessDenied, BlockingPoolBusyError):
                raise
            except Exception as e:
                logger.error(
                    f'Failed to load service {service_id} '
                    f'of {service.namespace_id}: {e}'
                )
                failed[service.namespace_id] = e

        if namespace_id is None:
            # What has no row any more was deleted or moved through another pod.
            found = {service.namespace_id for service in services}
            for gone in set(self._copies.get(service_id, {})) - found:
                if seq > self._registered_seq.get((gone, service_id), 0):
                    # An older load still on its way must not bring it back.
                    self._removed_at[(gone, service_id)] = seq
                    self._drop(gone, service_id)

        if len(failed) == len(wanted):
            raise next(iter(failed.values()))
        if failed and self.namespace_of(service_id) in failed:
            raise failed[self.namespace_of(service_id)]

        logger.info(f'Loaded service from db: {service_id}')

    async def _load_copy(
        self, service_id: str, service: Any, seq: int, has_others: bool
    ):
        key = (service.namespace_id, service_id)

        def stale() -> bool:
            return seq <= max(
                self._removed_at.get(key, 0),
                self._removed_at.get((None, service_id), 0),
                self._registered_seq.get(key, 0),
            )

        service_def = None
        try:
            service_def_yaml = await self.api_service_manager.fetch_service_def(service)
            service_def = self.parser.parse_yaml_string(service_def_yaml)
            execution_def = await self.resolve_secrets(
                service_def, service.namespace_id
            )
        except BlockingPoolBusyError:
            raise
        except Exception:
            # What was loaded before stays. With nothing there, its namespace
            # would be given the original's.
            known = service.namespace_id in self._copies.get(service_id, {})
            if has_others and not known and not stale():
                self._put(
                    service_id,
                    ServiceCopy(service.namespace_id, service.is_original, service_def),
                )
            raise
        if stale():
            logger.info(f'Dropped a stale load of service: {service_id}')
            return
        self._registered_seq[key] = seq
        self.register_service(
            service_def, execution_def, service.namespace_id, service.is_original
        )

    async def resolve_secrets(
        self, service_definition: ServiceDefinition, namespace: str
    ) -> ServiceDefinition:
        """Execution copy of a service with its `${secrets.NAME}` references resolved.

        Only with secrets its own namespace may use, whoever caused the load.
        """
        names = find_definition_refs(service_definition)
        if not names:
            return service_definition
        if not self.secret_store:
            raise RuntimeError('Secret store is not configured')
        with use_scope(narrowed_to(namespace)):
            resolved = await self.secret_store.resolve(names)
        return substitute_definition(service_definition, resolved)

    def _index_refs(self, key: ServiceKey, names: Set[str]):
        """Make `names` the secrets the service is indexed under."""
        for name in list(self._secret_refs):
            if name not in names:
                keys = self._secret_refs[name]
                keys.discard(key)
                if not keys:
                    del self._secret_refs[name]
        for name in names:
            self._secret_refs.setdefault(name, set()).add(key)

    async def reload_service(self, service_id: str, namespace_id: Optional[str] = None):
        """
        Reload a specific service definition.

        Args:
            service_id: Service to reload
            namespace_id: Whose copy. None reloads every copy
        """
        self._ensure_manager()
        await self.load_service_from_db(service_id, namespace_id)

    def validate_service(self, service_id: str) -> bool:
        """
        Validate that a service definition is complete and valid.

        Args:
            service_id: Service to validate

        Returns:
            True if valid, False otherwise
        """
        service = self.get_service(service_id)
        if not service:
            return False

        # Basic validation
        if not service.id or not service.base_url:
            return False

        if not service.auth or not service.auth.type:
            return False

        # Validate at least one API is defined
        if not service.apis:
            return False

        # Validate each API
        for api in service.apis:
            if not api.id or not api.path or not api.method:
                return False

        return True

    def clear_all(self):
        """Clear all registered services."""
        self._copies.clear()
        self._secret_refs.clear()

    def get_stats(
        self, service_keys: Optional[Collection[ServiceKey]] = None
    ) -> Dict[str, int]:
        """Get registry statistics, of ``service_keys`` only if they are given."""
        services = [
            copy.execution
            for copy in self.copies_of()
            if copy.execution
            and (
                service_keys is None
                or (copy.namespace_id, copy.execution.id) in service_keys
            )
        ]

        return {
            'total_services': len(services),
            'total_apis': sum(len(service.apis) for service in services),
            'auth_types': len(set(service.auth.type for service in services)),
        }
