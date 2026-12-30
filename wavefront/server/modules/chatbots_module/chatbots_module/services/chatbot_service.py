import uuid
from functools import partial
from typing import Any, Optional

from authz_module.enforcement import check_references
from authz_module.scope import seen_from
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.namespace_owners import find_owners
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from namespaces_module.errors import NamespaceNotFoundError
from namespaces_module.services.namespace_service import NamespaceService
from sqlalchemy.exc import IntegrityError


class ChatbotNotFoundError(Exception):
    pass


class ChatbotValidationError(Exception):
    pass


class ChatbotService:
    """CRUD for chatbot definitions."""

    def __init__(
        self,
        chatbot_repository: SQLAlchemyRepository[Chatbot],
        namespace_service: NamespaceService,
        llm_inference_config_service,
    ):
        self.chatbot_repository = chatbot_repository
        self.namespace_service = namespace_service
        self.llm_inference_config_service = llm_inference_config_service

    async def _validate_llm_config(
        self, llm_config_id: uuid.UUID, namespace_id: str
    ) -> None:
        await check_references(
            namespace_id,
            'chatbots',
            [('llm_config_id', 'llm_config', str(llm_config_id))],
            partial(find_owners, self.chatbot_repository.session),
        )
        # get_config already filters is_deleted, so a missing result covers both
        # "never existed" and "soft-deleted".
        with seen_from(namespace_id):
            config = await self.llm_inference_config_service.get_config(llm_config_id)
        if not config:
            raise ChatbotValidationError(
                f'LLM inference configuration not found: {llm_config_id}'
            )

    async def create_chatbot(
        self,
        name: str,
        namespace: str,
        system_prompt: str,
        llm_config_id: uuid.UUID,
        description: Optional[str] = None,
        welcome_message: Optional[str] = None,
        config: Optional[dict[str, Any]] = None,
        enabled: bool = False,
    ) -> dict:
        await self._validate_llm_config(
            llm_config_id, await self.namespace_service.id_of(namespace)
        )
        created_in = await self.namespace_service.get_or_create_namespace(namespace)

        try:
            chatbot = await self.chatbot_repository.create(
                name=name,
                namespace_id=created_in['id'],
                description=description,
                system_prompt=system_prompt,
                welcome_message=welcome_message,
                llm_config_id=llm_config_id,
                config=config,
                enabled=enabled,
            )
        except IntegrityError as exc:
            # The unique constraint is the authority on collisions; a
            # check-then-insert would race between two concurrent creates.
            # The namespace may also have been deleted since the line above.
            try:
                await self.namespace_service.require_namespace(namespace)
            except NamespaceNotFoundError as missing:
                raise ChatbotValidationError(str(missing)) from exc
            raise ChatbotValidationError(
                f"A chatbot named '{name}' already exists in namespace '{namespace}'"
            ) from exc

        return chatbot.to_dict()

    async def get_chatbot(
        self,
        chatbot_id: uuid.UUID,
        namespace_id: Optional[str] = None,
        changing: bool = False,
    ) -> Chatbot:
        """``namespace_id`` for exactly the one a session belongs to,
        ``changing`` to load what will be changed."""
        filters: dict[str, Any] = {'id': chatbot_id, 'is_deleted': False}
        if namespace_id:
            filters['namespace_id'] = namespace_id
        chatbot = await self.chatbot_repository.find_one(changing=changing, **filters)
        if not chatbot:
            raise ChatbotNotFoundError(f'Chatbot not found: {chatbot_id}')
        return chatbot

    async def list_chatbots(
        self,
        namespace: Optional[str] = None,
        enabled: Optional[bool] = None,
        limit: int = 100,
    ) -> list[dict]:
        filters: dict[str, Any] = {'is_deleted': False}
        if namespace is not None:
            filters['namespace_id'] = await self.namespace_service.id_of(namespace)
        if enabled is not None:
            filters['enabled'] = enabled

        chatbots = await self.chatbot_repository.find(
            limit=limit, order_by=('created_at', 'desc'), **filters
        )
        return [chatbot.to_dict() for chatbot in chatbots]

    async def update_chatbot(self, chatbot_id: uuid.UUID, **updates: Any) -> dict:
        # Callers strip unsupplied fields; an empty update would otherwise bump
        # updated_at for nothing.
        updates = {key: value for key, value in updates.items() if value is not None}

        chatbot = await self.get_chatbot(chatbot_id, changing=True)
        if not updates:
            return chatbot.to_dict()

        if 'llm_config_id' in updates:
            await self._validate_llm_config(
                updates['llm_config_id'], chatbot.namespace_id
            )

        try:
            updated = await self.chatbot_repository.find_one_and_update(
                {
                    'id': chatbot_id,
                    'namespace_id': chatbot.namespace_id,
                    'is_deleted': False,
                },
                refresh=True,
                **updates,
            )
        except IntegrityError as exc:
            raise ChatbotValidationError(
                f"A chatbot named '{updates.get('name')}' already exists in "
                'this namespace'
            ) from exc

        if not updated:
            raise ChatbotNotFoundError(f'Chatbot not found: {chatbot_id}')
        return updated.to_dict()

    async def delete_chatbot(self, chatbot_id: uuid.UUID) -> None:
        """Soft delete. Existing sessions keep their prompt snapshot and stay
        readable; they just cannot accept new messages.
        """
        updated = await self.chatbot_repository.find_one_and_update(
            {'id': chatbot_id, 'is_deleted': False}, is_deleted=True
        )
        if not updated:
            raise ChatbotNotFoundError(f'Chatbot not found: {chatbot_id}')
