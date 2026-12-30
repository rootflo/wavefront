from collections import defaultdict
from typing import Any, List, Optional

from authz_module.enforcement import check_usable, refuse
from authz_module.scope import system_scope
from common_module.log.logger import logger
from db_repo_module.models.agent import Agent
from db_repo_module.models.agentic_configuration import AgenticConfiguration
from db_repo_module.models.agentic_trigger import AgenticTrigger
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.email_connection import EmailConnection
from db_repo_module.models.guardrail_policy import GuardrailPolicy
from db_repo_module.models.ikb_models import ImageKnowledgeBase
from db_repo_module.models.knowledge_bases import KnowledgeBase
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.models.namespace import Namespace, NamespaceOldName
from db_repo_module.models.oauth_app import OAuthApp
from db_repo_module.models.scheduled_job import ScheduledJob
from db_repo_module.models.secret import Secret
from db_repo_module.models.stt_config import SttConfig
from db_repo_module.models.telephony_config import TelephonyConfig
from db_repo_module.models.tts_config import TtsConfig
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.voice_agent_tool import VoiceAgentTool
from db_repo_module.models.workflow import Workflow
from db_repo_module.namespace_names import find_namespace_id
from db_repo_module.ownership import DEFAULT_NAMESPACE
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from sqlalchemy import delete, func, not_, or_, select, true, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from namespaces_module.errors import (
    InvalidNamespaceNameError,
    NamespaceAlreadyExistsError,
    NamespaceNotEmptyError,
    NamespaceNotFoundError,
    NamespaceProtectedError,
)
from namespaces_module.names import validate_new_namespace_name

# Arbitrary, fixed key for pg_advisory_xact_lock: one name is given out at a time.
NAMES_LOCK_KEY = 6072314985

# Everything a namespace can hold. A namespace is deleted only when all of these
# are empty, so a new namespaced table has to be added here
# (test_namespace_deletion checks).
KINDS = {
    'agents': Agent,
    'workflows': Workflow,
    'chatbots': Chatbot,
    'configurations': AgenticConfiguration,
    'guardrail_policies': GuardrailPolicy,
    'triggers': AgenticTrigger,
    'datasources': Datasource,
    'knowledge_bases': KnowledgeBase,
    'image_knowledge_bases': ImageKnowledgeBase,
    'llm_configs': LlmInferenceConfig,
    'voice_agents': VoiceAgent,
    'voice_tools': VoiceAgentTool,
    'tts_configs': TtsConfig,
    'stt_configs': SttConfig,
    'telephony_configs': TelephonyConfig,
    'functions': MessageProcessors,
    'api_services': ApiServices,
    'secrets': Secret,
    'email_connections': EmailConnection,
    'oauth_apps': OAuthApp,
    'scheduled_jobs': ScheduledJob,
}


def _deleted_condition(model):
    """What marks a row of this model as deleted, or None if rows are removed."""
    if hasattr(model, 'is_deleted'):
        return model.is_deleted.is_(True)
    if model in (AgenticTrigger, EmailConnection):
        return model.status == 'deleted'
    return None


def _namespace_contents() -> dict:
    """What to count: kind -> (model, extra condition)."""
    contents = {}
    for kind, model in KINDS.items():
        deleted = _deleted_condition(model)
        if deleted is None:
            contents[kind] = (model, true())
            continue
        contents[kind] = (model, not_(deleted))
        # Deleting one only hides it: the row stays and still points at the
        # namespace.
        contents[f'deleted_{kind}'] = (model, deleted)
    return contents


NAMESPACE_CONTENTS = _namespace_contents()


class NamespaceService:
    """The one place namespaces are looked up, created and deleted.

    Reads go straight to the database: the table is tiny and only read on writes
    and by the console's list. The service holds no state, so each container can
    build its own.
    """

    def __init__(self, namespace_repository: SQLAlchemyRepository[Namespace]):
        self.namespace_repository = namespace_repository

    async def id_of(self, name: str) -> str:
        """The id of the namespace with this name. See ``find_namespace_ids``."""
        async with self.namespace_repository.session() as session:
            return await find_namespace_id(session, name)

    async def list_namespaces(self) -> List[dict]:
        """Every namespace, by name. Not `find()`, which stops at 100 rows."""
        query = select(Namespace).order_by(Namespace.name)
        async with self.namespace_repository.session() as session:
            return await _describe(session, *await session.scalars(query))

    async def require_namespace(self, name: str) -> str:
        """The namespace's id. Raises NamespaceNotFoundError unless it exists."""
        id = await self.id_of(name)
        check_usable(id, 'namespaces', name)
        if not await self.namespace_repository.find_one(id=id):
            raise NamespaceNotFoundError(name)
        return id

    async def get_or_create_namespace(self, name: str) -> dict:
        """
        Get the namespace to create something in, creating it on first use

        Raises:
            NamespaceNotFoundError: If it does not exist and is not created either,
                which is so in `enforce`
            InvalidNamespaceNameError: If it may not be called that
        """
        id = await self.id_of(name)
        check_usable(id, 'namespaces', name)
        existing = await self.namespace_repository.find_one(id=id)
        if existing:
            return existing.to_dict()

        refuse(NamespaceNotFoundError(name), 'namespaces', name)
        try:
            created = await self._create(name)
        except NamespaceAlreadyExistsError:
            # Two first uses racing: the other one came first. The namespace
            # exists either way, which is all this method promises.
            winner = await self.namespace_repository.find_one(name=name)
            if not winner:
                raise
            return winner.to_dict()

        # The tag is searched for to see who still relies on namespaces being
        # created implicitly.
        logger.warning(f'namespace_auto_created: {name}')
        return created

    async def create_namespace(
        self, name: str, description: Optional[str] = None
    ) -> dict:
        """
        Create a namespace

        Raises:
            InvalidNamespaceNameError: If a new namespace may not use this name
            NamespaceAlreadyExistsError: If it exists already
        """
        created = await self._create(name, description)
        logger.info(f'Created namespace: {name}')
        return created

    async def update_namespace(self, name: str, /, **changes: Any) -> dict:
        """
        Change the `name` or the `description` (None clears it)

        The old name keeps leading to the namespace.

        Raises:
            NamespaceNotFoundError: If it does not exist
            NamespaceProtectedError: If the platform relies on its name
            InvalidNamespaceNameError: If it may not be called that
            NamespaceAlreadyExistsError: If another one is called that
        """
        async with self.namespace_repository.session() as session:
            id = await find_namespace_id(session, name)
            if 'name' in changes:
                # Before the row is locked, as everyone who takes a name does it.
                await _lock_names(session)
            namespace = await session.get(Namespace, id, with_for_update=True)
            if namespace is None:
                raise NamespaceNotFoundError(name)
            if changes.get('name', namespace.name) != namespace.name:
                await _rename(session, namespace, changes['name'])
            for field in changes.keys() - {'name'}:
                setattr(namespace, field, changes[field])
            await session.commit()
            await session.refresh(namespace)
            return (await _describe(session, namespace))[0]

    async def delete_namespace(self, name: str) -> None:
        """
        Delete an empty namespace. Never deletes anything along with it.

        Raises:
            NamespaceProtectedError: If the platform relies on it
            NamespaceNotFoundError: If it does not exist
            NamespaceNotEmptyError: If it still holds something
        """
        async with self.namespace_repository.session() as session:
            id = await find_namespace_id(session, name)
            if id == DEFAULT_NAMESPACE:
                raise NamespaceProtectedError(name, 'deleted')

            # Rows with a foreign key to the namespace cannot be added while it is
            # locked, so none can appear between the count and the delete.
            locked = await session.scalar(
                select(Namespace.id).where(Namespace.id == id).with_for_update()
            )
            if locked is None:
                raise NamespaceNotFoundError(name)

            with system_scope('what is in a namespace'):
                counts = await session.execute(
                    select(
                        *(
                            select(func.count())
                            .select_from(model)
                            .where(model.namespace_id == id, condition)
                            .scalar_subquery()
                            .label(kind)
                            for kind, (model, condition) in NAMESPACE_CONTENTS.items()
                        )
                    )
                )
            contents = {
                kind: count for kind, count in counts.mappings().one().items() if count
            }
            if contents:
                raise NamespaceNotEmptyError(name, contents)

            await session.execute(delete(Namespace).where(Namespace.id == id))
            await session.commit()

        logger.info(f'Deleted namespace: {name}')

    async def _create(self, name: str, description: Optional[str] = None) -> dict:
        """Raises NamespaceAlreadyExistsError if there is one with this name."""
        namespace = Namespace(name=name, description=description)
        async with self.namespace_repository.session() as session:
            await _lock_names(session)
            await _check_new_name(session, name)
            session.add(namespace)
            await session.commit()
            await session.refresh(namespace)
            return (await _describe(session, namespace))[0]


async def _describe(session: AsyncSession, *namespaces: Namespace) -> List[dict]:
    """With their old names, for whoever still finds one written somewhere."""
    old_names = defaultdict(list)
    for old in await session.scalars(
        select(NamespaceOldName)
        .where(NamespaceOldName.namespace_id.in_([n.id for n in namespaces]))
        .order_by(NamespaceOldName.name)
    ):
        old_names[old.namespace_id].append(old.name)
    return [{**n.to_dict(), 'old_names': old_names[n.id]} for n in namespaces]


async def _lock_names(session: AsyncSession) -> None:
    """Nobody else can take or give up a name until the session ends."""
    await session.execute(select(func.pg_advisory_xact_lock(NAMES_LOCK_KEY)))


async def _check_new_name(
    session: AsyncSession, name: str, renamed: Optional[Namespace] = None
) -> None:
    """Raise unless ``name`` may lead to a new namespace, or to the one that is
    renamed. Call ``_lock_names`` first."""
    validate_new_namespace_name(name)
    lowered = name.lower()
    # An id also leads to its namespace, so it counts as a name.
    found = await session.execute(
        union_all(
            select(Namespace.id, Namespace.name).where(
                or_(
                    func.lower(Namespace.name) == lowered,
                    func.lower(Namespace.id) == lowered,
                )
            ),
            select(Namespace.id, Namespace.name)
            .join(NamespaceOldName, NamespaceOldName.namespace_id == Namespace.id)
            .where(func.lower(NamespaceOldName.name) == lowered),
        )
    )
    for id, taken_by in found:
        if renamed is not None and id == renamed.id:
            continue
        if taken_by == name:
            raise NamespaceAlreadyExistsError(name)
        if taken_by.lower() == lowered:
            raise InvalidNamespaceNameError(
                f"Namespace '{name}' differs only by case from the existing "
                f"namespace '{taken_by}'. Use '{taken_by}' instead."
            )
        raise InvalidNamespaceNameError(
            f"The name '{name}' still leads to the namespace '{taken_by}', which "
            'was called that before.'
        )


async def _rename(session: AsyncSession, namespace: Namespace, name: str) -> None:
    if namespace.id == DEFAULT_NAMESPACE:
        raise NamespaceProtectedError(namespace.name, 'renamed')
    await _check_new_name(session, name, renamed=namespace)
    # It may get back a name that it had before.
    await session.execute(delete(NamespaceOldName).where(NamespaceOldName.name == name))
    session.add(NamespaceOldName(name=namespace.name, namespace_id=namespace.id))
    logger.info(f'Renamed namespace: {namespace.name} is now {name}')
    namespace.name = name


async def lock_namespace(session: AsyncSession, name: str) -> str:
    """Keep the namespace from being deleted until the session ends. Answers with
    its id."""
    id = await find_namespace_id(session, name)
    found = await session.scalar(
        select(Namespace.id).where(Namespace.id == id).with_for_update(read=True)
    )
    if found is None:
        raise NamespaceNotFoundError(name)
    return id
