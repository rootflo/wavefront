"""Authentication manager for orchestrating auth handlers."""

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional, Tuple

from db_repo_module.copies import choose

from ..models.service import ServiceDefinition
from ..models.pipeline import PipelineContext
from .handlers import AuthHandler, AuthHandlerFactory


@dataclass
class _Registered:
    """The sign-in of one namespace's copy of a service."""

    namespace_id: Optional[str]
    is_original: bool
    handler: AuthHandler
    created_at: datetime = datetime.min


class AuthManager:
    """
    Central authentication manager that orchestrates different auth handlers.

    Manages authentication for multiple services and caches auth handlers
    for performance.
    """

    def __init__(self):
        # (service id, auth version) -> namespace id -> that copy's sign-in
        self._auth_handlers: Dict[
            Tuple[str, str], Dict[Optional[str], _Registered]
        ] = {}

    def register_service_auth(
        self,
        service_definition: ServiceDefinition,
        namespace_id: Optional[str] = None,
        is_original: bool = True,
    ):
        """Register, or replace on reload, the authentication handler for a service."""
        auth_key = (service_definition.id, service_definition.auth.version)
        self._auth_handlers.setdefault(auth_key, {})[namespace_id] = _Registered(
            namespace_id,
            is_original,
            AuthHandlerFactory.create_handler(service_definition.auth),
        )

    def get_auth_handler(
        self,
        service_id: str,
        auth_version: str = 'v1',
        namespace_id: Optional[str] = None,
    ) -> Optional[AuthHandler]:
        """The handler of ``namespace_id``'s copy, or else of the one the id means."""
        copies = self._auth_handlers.get((service_id, auth_version), {})
        found = copies.get(namespace_id) if namespace_id else choose(copies.values())
        return found.handler if found else None

    def authenticate(self, context: PipelineContext) -> PipelineContext:
        """
        Authenticate a request using the appropriate handler.

        Args:
            context: Pipeline context containing service information

        Returns:
            Modified context with authentication headers

        Raises:
            PipelineException: If authentication fails
        """
        auth_handler = self.get_auth_handler(context.service_id)

        if not auth_handler:
            raise ValueError(f'No auth handler found for service: {context.service_id}')

        return auth_handler.execute(context)

    def clear_cache(self):
        """Clear all cached auth handlers."""
        self._auth_handlers.clear()

    def remove_service_auth(
        self,
        service_id: str,
        auth_version: Optional[str] = None,
        namespace_id: Optional[str] = None,
    ):
        """Remove a service's auth handlers: of every version and copy, unless
        one is named."""
        for key in list(self._auth_handlers):
            if key[0] != service_id or auth_version not in (None, key[1]):
                continue
            if namespace_id:
                self._auth_handlers[key].pop(namespace_id, None)
            if not namespace_id or not self._auth_handlers[key]:
                del self._auth_handlers[key]
