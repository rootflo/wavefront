"""Read one deployment into a Snapshot. Changes nothing.

Rows come from a single read-only transaction, so they agree with each other.
It is closed before any file is read. Something that cannot be read is recorded
by name and error type, and the rest carries on.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import Select, false, null, or_, select, text, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from agents_module.utils.agent_utils import get_agent_yaml_key
from agents_module.utils import entity_model as kinds
from agents_module.utils.entity_model import (
    Entity,
    Location,
    Reference,
    Snapshot,
    Unread,
    Use,
)
from agents_module.utils.entity_references import (
    AGENT_YAML,
    API_SERVICE_YAML,
    FUNCTION_YAML,
    JOB_PAYLOAD,
    TEXT,
    WORKFLOW_YAML,
    Document,
    extract,
    id_reference,
    tool_id_parameters,
)
from agents_module.utils.workflow_utils import get_workflow_yaml_key
from common_module.blocking_io import BlockingPoolBusyError, Pool, run_in_pool
from db_repo_module.copies import file_path
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.agentic_configuration import AgenticConfiguration
from db_repo_module.models.agentic_trigger import AgenticTrigger
from db_repo_module.models.api_services import ApiServices
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.email_connection import EmailConnection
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
from db_repo_module.models.voice_agent_tool_association import (
    VoiceAgentToolAssociation,
)
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.ownership import COPYABLE

# Named as `namespace/name`.
QUALIFIED_KINDS = (kinds.AGENT, kinds.WORKFLOW, kinds.CONFIGURATION)

# Below the storage pool's size, so that no read waits for a thread and is refused.
STORAGE_CONCURRENCY = 8

# kind, id, name, namespace, deleted. Columns are named one by one so that the
# columns holding credentials (api_key, credentials, value) are never selected.
ENTITIES = (
    (kinds.AGENT, Agent.id, Agent.name, Agent.namespace_id, false()),
    (kinds.WORKFLOW, Workflow.id, Workflow.name, Workflow.namespace_id, false()),
    (
        kinds.CHATBOT,
        Chatbot.id,
        Chatbot.name,
        Chatbot.namespace_id,
        Chatbot.is_deleted,
    ),
    (
        kinds.CONFIGURATION,
        AgenticConfiguration.id,
        AgenticConfiguration.key,
        AgenticConfiguration.namespace_id,
        false(),
    ),
    (
        kinds.TRIGGER,
        AgenticTrigger.id,
        AgenticTrigger.name,
        AgenticTrigger.namespace_id,
        AgenticTrigger.status == 'deleted',
    ),
    (
        kinds.DATASOURCE,
        Datasource.id,
        Datasource.name,
        Datasource.namespace_id,
        false(),
    ),
    (
        kinds.KNOWLEDGE_BASE,
        KnowledgeBase.id,
        KnowledgeBase.name,
        KnowledgeBase.namespace_id,
        false(),
    ),
    (
        kinds.IMAGE_KNOWLEDGE_BASE,
        ImageKnowledgeBase.ikb_id,
        ImageKnowledgeBase.name,
        ImageKnowledgeBase.namespace_id,
        false(),
    ),
    (
        kinds.LLM_CONFIG,
        LlmInferenceConfig.id,
        LlmInferenceConfig.display_name,
        LlmInferenceConfig.namespace_id,
        LlmInferenceConfig.is_deleted,
    ),
    (
        kinds.VOICE_AGENT,
        VoiceAgent.id,
        VoiceAgent.name,
        VoiceAgent.namespace_id,
        VoiceAgent.is_deleted,
    ),
    (
        kinds.VOICE_TOOL,
        VoiceAgentTool.id,
        VoiceAgentTool.name,
        VoiceAgentTool.namespace_id,
        VoiceAgentTool.is_deleted,
    ),
    (
        kinds.TTS_CONFIG,
        TtsConfig.id,
        TtsConfig.display_name,
        TtsConfig.namespace_id,
        TtsConfig.is_deleted,
    ),
    (
        kinds.STT_CONFIG,
        SttConfig.id,
        SttConfig.display_name,
        SttConfig.namespace_id,
        SttConfig.is_deleted,
    ),
    (
        kinds.TELEPHONY_CONFIG,
        TelephonyConfig.id,
        TelephonyConfig.display_name,
        TelephonyConfig.namespace_id,
        TelephonyConfig.is_deleted,
    ),
    (
        kinds.FUNCTION,
        MessageProcessors.id,
        MessageProcessors.name,
        MessageProcessors.namespace_id,
        false(),
    ),
    (
        kinds.API_SERVICE,
        ApiServices.id,
        ApiServices.id,
        ApiServices.namespace_id,
        false(),
    ),
    (kinds.SECRET, Secret.id, Secret.name, Secret.namespace_id, false()),
    (
        kinds.EMAIL_CONNECTION,
        EmailConnection.id,
        EmailConnection.name,
        EmailConnection.namespace_id,
        EmailConnection.status == 'deleted',
    ),
    (
        kinds.OAUTH_APP,
        OAuthApp.id,
        OAuthApp.name,
        OAuthApp.namespace_id,
        OAuthApp.is_deleted,
    ),
    (
        kinds.SCHEDULED_JOB,
        ScheduledJob.id,
        ScheduledJob.job_type,
        ScheduledJob.namespace_id,
        false(),
    ),
)

COPYABLE_KINDS = frozenset(
    kind for kind, id, *_ in ENTITIES if id.class_.__tablename__ in COPYABLE
)
MOVABLE_KINDS = frozenset(kind for kind, *_ in ENTITIES) - {
    kinds.CONFIGURATION,
    kinds.TRIGGER,
}

# kind, id, and the columns searched for ids.
_TEXT_COLUMNS = (
    (kinds.CHATBOT, Chatbot.id, (Chatbot.system_prompt, Chatbot.config)),
    (
        kinds.VOICE_AGENT,
        VoiceAgent.id,
        (VoiceAgent.system_prompt, VoiceAgent.conversation_config),
    ),
    (kinds.VOICE_TOOL, VoiceAgentTool.id, (VoiceAgentTool.config,)),
    (
        kinds.CONFIGURATION,
        AgenticConfiguration.id,
        (AgenticConfiguration.value,),
    ),
    (
        kinds.TRIGGER,
        AgenticTrigger.id,
        (AgenticTrigger.filter_config, AgenticTrigger.provider_config),
    ),
    (kinds.SCHEDULED_JOB, ScheduledJob.id, (ScheduledJob.payload,)),
    # A voice agent's own settings for a tool, which win over the tool's.
    (
        kinds.VOICE_AGENT,
        VoiceAgentToolAssociation.voice_agent_id,
        (VoiceAgentToolAssociation.config_overrides,),
    ),
)

# kind, id, the column holding another entity's id, and that entity's kind.
_ID_COLUMNS = (
    (kinds.CHATBOT, Chatbot.id, Chatbot.llm_config_id, kinds.LLM_CONFIG),
    (kinds.VOICE_AGENT, VoiceAgent.id, VoiceAgent.llm_config_id, kinds.LLM_CONFIG),
    (kinds.VOICE_AGENT, VoiceAgent.id, VoiceAgent.tts_config_id, kinds.TTS_CONFIG),
    (kinds.VOICE_AGENT, VoiceAgent.id, VoiceAgent.stt_config_id, kinds.STT_CONFIG),
    (
        kinds.VOICE_AGENT,
        VoiceAgent.id,
        VoiceAgent.telephony_config_id,
        kinds.TELEPHONY_CONFIG,
    ),
    (
        kinds.VOICE_AGENT,
        VoiceAgentToolAssociation.voice_agent_id,
        VoiceAgentToolAssociation.tool_id,
        kinds.VOICE_TOOL,
    ),
    (
        kinds.TRIGGER,
        AgenticTrigger.id,
        AgenticTrigger.connection_id,
        kinds.EMAIL_CONNECTION,
    ),
    (
        kinds.EMAIL_CONNECTION,
        EmailConnection.id,
        EmailConnection.oauth_app_id,
        kinds.OAUTH_APP,
    ),
)


@dataclass(frozen=True)
class _File:
    source: Entity
    name: str
    key: str
    format: str
    current_version: Optional[bool] = None


@asynccontextmanager
async def read_only_session(db_client: Any) -> AsyncIterator[AsyncSession]:
    """One consistent view of the database, in which Postgres refuses writes."""
    async with db_client.session() as session:
        await session.execute(
            text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        )
        yield session


async def load_snapshot(db_client: Any, storage: Any, bucket: str) -> Snapshot:
    # Not db_client.connect(): that creates the vector extension.
    async with read_only_session(db_client) as session:
        reader = _RowReader(session, bucket)
        documents, files = await reader.read()
    snapshot = reader.snapshot

    of_files = await _read_files(files, storage, bucket, snapshot)
    # Parsing takes seconds in a large deployment.
    await asyncio.to_thread(  # concurrency: allowed - computes only
        _find_all_uses, documents, of_files, snapshot
    )
    return snapshot


async def load_row_uses(db_client: Any) -> Snapshot:
    """Only what rows use: no versions, no files and no bucket."""
    async with read_only_session(db_client) as session:
        # The bucket is only for which datasources are over it.
        reader = _RowReader(session, '')
        documents = await reader.read_rows()
    await asyncio.to_thread(  # concurrency: allowed - computes only
        _find_all_uses, documents, [], reader.snapshot
    )
    return reader.snapshot


def _find_all_uses(
    of_rows: Sequence[Document], of_files: Sequence[Document], snapshot: Snapshot
) -> None:
    _find_uses(of_rows, snapshot)
    # With those of the columns that hold an id, which are there already.
    snapshot.row_uses = list(snapshot.uses)
    _find_uses(of_files, snapshot)


def _find_uses(documents: Sequence[Document], snapshot: Snapshot) -> None:
    tools = tool_id_parameters()
    for document in documents:
        extraction = extract(document, tools)
        for reference in extraction.references:
            location = document.location(reference.path)
            reference = by_current_name(reference, snapshot)
            snapshot.uses.append(Use(document.source, location, reference))
        for error in extraction.errors:
            source = f'{document.source.kind} {document.source.id} {document.name}'
            snapshot.unread.append(
                Unread(source, error, document.source, document.name)
            )


def by_current_name(reference: Reference, snapshot: Snapshot) -> Reference:
    if reference.kind not in QUALIFIED_KINDS or reference.key is None:
        return reference
    namespace, slash, name = reference.key.partition('/')
    if not slash or namespace not in snapshot.aliases:
        return reference
    return replace(reference, key=f'{snapshot.aliases[namespace]}/{name}')


class _RowReader:
    def __init__(self, session: AsyncSession, bucket: str):
        self.snapshot = Snapshot()
        self._session = session
        self._bucket = bucket
        self._documents: List[Document] = []
        self._files: List[_File] = []
        # Of the namespaces, by id.
        self._names: Dict[str, str] = {}
        # By kind, id and the id of its namespace.
        self._entities: Dict[Tuple[str, str, str], Entity] = {}

    async def read(self) -> Tuple[List[Document], List[_File]]:
        await self._read_namespaces()
        await self._read_entities()
        await self._read_versions(kinds.AGENT, Agent, AgentVersion)
        await self._read_versions(kinds.WORKFLOW, Workflow, WorkflowVersion)
        await self._read_other_files()
        await self._read_own_bucket()
        await self._read_columns()
        return self._documents, self._files

    async def read_rows(self) -> List[Document]:
        """What says in a row what it uses."""
        await self._read_namespaces()
        await self._read_entities()
        await self._read_columns()
        return self._documents

    async def _read_namespaces(self) -> None:
        rows = await self._rows('namespaces', select(Namespace.id, Namespace.name))
        self._names = {row.id: row.name for row in rows}
        old_names = await self._rows(
            'old names of namespaces',
            select(NamespaceOldName.name, NamespaceOldName.namespace_id),
        )
        self.snapshot.namespaces = [row.name for row in rows]
        self.snapshot.namespace_ids = {row.name: row.id for row in rows}
        self.snapshot.aliases = {
            called: name
            for called, name in (
                *self._names.items(),
                *((row.name, self._names.get(row.namespace_id)) for row in old_names),
            )
            if name is not None and called not in self.snapshot.namespace_ids
        }

    async def _rows(
        self, source: str, statement: Select, kind: Optional[str] = None
    ) -> Sequence[Any]:
        """Every row. Not a repository's ``find()``, which stops at 100."""
        try:
            # A savepoint, so one failed query does not fail the ones after it.
            async with self._session.begin_nested():
                return (await self._session.execute(statement)).all()
        except SQLAlchemyError as exc:
            unread = Unread(source, type(exc).__name__)
            self.snapshot.unread.append(unread)
            self.snapshot.failed_queries.append(unread)
            if kind is not None:
                self.snapshot.unread_kinds.add(kind)
            return []

    def _active(self, kind: str, id: Any, namespace_id: str) -> Optional[Entity]:
        """The entity, unless it is deleted: what it used no longer matters."""
        entity = self._entities.get((kind, str(id), namespace_id))
        return None if entity is None or entity.deleted else entity

    def _use(self, source: Entity, document: str, reference: Reference) -> None:
        self.snapshot.uses.append(
            Use(source, Location(document, reference.path), reference)
        )

    async def _read_entities(self) -> None:
        for kind, entity_id, name, namespace, deleted in ENTITIES:
            model = entity_id.class_
            statement = select(
                entity_id.label('id'),
                name.label('name'),
                namespace.label('namespace'),
                deleted.label('deleted'),
                getattr(model, 'is_original', true()).label('is_original'),
                getattr(model, 'updated_at', null()).label('updated_at'),
            ).order_by(model.created_at)
            for row in await self._rows(f'{kind} rows', statement, kind):
                called = self._names.get(row.namespace, row.namespace)
                entity = Entity(kind, str(row.id), row.name, called, *row[3:])
                self.snapshot.add_entity(entity)
                self._entities[(kind, entity.id, row.namespace)] = entity

    async def _read_versions(self, kind: str, model: Any, version_model: Any) -> None:
        """Every version that can still be run: callers may ask for an old one."""
        owner_id = getattr(version_model, f'{kind}_id')
        source = f'{kind} versions'
        failures = len(self.snapshot.unread)
        current_rows = await self._rows(
            source, select(model.id, model.namespace_id, model.current_version)
        )
        version_rows = await self._rows(
            source,
            select(
                owner_id.label('id'), version_model.namespace_id, version_model.version
            ).where(version_model.is_deleted.is_(False)),
        )
        current = {
            (row.id, row.namespace_id): row.current_version for row in current_rows
        }
        live = {key: {version} for key, version in current.items()}
        for row in version_rows:
            live.setdefault((row.id, row.namespace_id), set()).add(row.version)

        yaml_key = get_agent_yaml_key if kind == kinds.AGENT else get_workflow_yaml_key
        yaml_format = AGENT_YAML if kind == kinds.AGENT else WORKFLOW_YAML
        for (entity_id, namespace_id), versions in live.items():
            entity = self._active(kind, entity_id, namespace_id)
            if entity is None:
                continue
            if len(self.snapshot.unread) == failures:
                self.snapshot.live_versions[entity] = versions
            for version in sorted(versions):
                self._files.append(
                    _File(
                        source=entity,
                        name=kinds.version_name(version),
                        key=yaml_key(namespace_id, entity.name, version),
                        format=yaml_format,
                        current_version=(
                            version == current.get((entity_id, namespace_id))
                        ),
                    )
                )

    async def _read_other_files(self) -> None:
        rows = await self._rows(
            'function files',
            select(
                MessageProcessors.id,
                MessageProcessors.namespace_id,
                MessageProcessors.source,
            ),
        )
        for row in rows:
            key = f'message_processors/v1/{row.source}'
            self._add_file(
                kinds.FUNCTION, row.id, row, 'definition', key, FUNCTION_YAML
            )

        rows = await self._rows(
            'API service files',
            select(ApiServices.id, ApiServices.namespace_id, ApiServices.is_original),
        )
        for row in rows:
            key = file_path(row, f'api_services/{row.id}.yaml')
            self._add_file(
                kinds.API_SERVICE, row.id, row, 'definition', key, API_SERVICE_YAML
            )

        # A dynamic query has no owner of its own: it belongs to its datasource.
        rows = await self._rows(
            'dynamic queries',
            select(
                DynamicQueryYaml.datasource_id,
                DynamicQueryYaml.namespace_id,
                DynamicQueryYaml.name,
                DynamicQueryYaml.file_path,
            ),
        )
        for row in rows:
            name = f'dynamic query {row.name}'
            self._add_file(
                kinds.DATASOURCE, row.datasource_id, row, name, row.file_path, TEXT
            )

    async def _read_own_bucket(self) -> None:
        # Compared in the database, so that no part of a config is read.
        config = Datasource.config
        rows = await self._rows(
            'datasource buckets',
            select(Datasource.id, Datasource.namespace_id).where(
                or_(
                    config['bucket_name'].astext == self._bucket,
                    config['container_name'].astext == self._bucket,
                )
            ),
        )
        found = (self._active(kinds.DATASOURCE, *row) for row in rows)
        self.snapshot.on_own_bucket = [e for e in found if e is not None]

    def _add_file(
        self, kind: str, id: Any, row: Any, name: str, key: str, format: str
    ) -> None:
        entity = self._active(kind, id, row.namespace_id)
        if entity is not None:
            self._files.append(_File(entity, name, key, format))

    async def _read_columns(self) -> None:
        for kind, entity_id, columns in _TEXT_COLUMNS:
            source = f'{kind} text'
            text_format = JOB_PAYLOAD if kind == kinds.SCHEDULED_JOB else TEXT
            namespace_id = entity_id.class_.namespace_id
            for row in await self._rows(
                source, select(entity_id, namespace_id, *columns)
            ):
                entity = self._active(kind, row[0], row[1])
                if entity is None:
                    continue
                for column, value in zip(columns, row[2:]):
                    if value is None:
                        continue
                    content = (
                        value
                        if isinstance(value, str)
                        else json.dumps(value, default=str)
                    )
                    self._documents.append(
                        Document(entity, column.key, content, text_format)
                    )

        for kind, entity_id, column, target_kind in _ID_COLUMNS:
            source = f'{kind} {column.key}'
            namespace_id = entity_id.class_.namespace_id
            for row in await self._rows(
                source, select(entity_id, namespace_id, column)
            ):
                entity = self._active(kind, row[0], row[1])
                if entity is not None:
                    self._use(entity, column.key, id_reference('', target_kind, row[2]))

        await self._read_tool_links()
        await self._read_trigger_targets()

    async def _read_tool_links(self) -> None:
        link = VoiceAgentToolAssociation
        rows = await self._rows(
            'voice_agent tools',
            select(
                link.voice_agent_id, link.namespace_id, link.tool_id, link.updated_at
            ),
        )
        for agent_id, namespace_id, tool_id, updated_at in rows:
            agent = self._active(kinds.VOICE_AGENT, agent_id, namespace_id)
            if agent is not None:
                self.snapshot.tool_links[agent][str(tool_id)] = updated_at

    async def _read_trigger_targets(self) -> None:
        rows = await self._rows(
            'trigger targets',
            select(
                AgenticTrigger.id,
                AgenticTrigger.namespace_id,
                AgenticTrigger.entity_type,
                AgenticTrigger.entity_id,
            ),
        )
        for row in rows:
            trigger = self._active(kinds.TRIGGER, row.id, row.namespace_id)
            if trigger is None:
                continue
            target = (row.entity_type, str(row.entity_id))
            self.snapshot.trigger_targets[trigger.id] = target
            self._use(trigger, 'entity_id', id_reference('', *target))


async def _read_files(
    files: Sequence[_File], storage: Any, bucket: str, snapshot: Snapshot
) -> List[Document]:
    limit = asyncio.Semaphore(STORAGE_CONCURRENCY)

    async def read(file: _File) -> Optional[Document]:
        async with limit:
            try:
                content = await run_in_pool(
                    Pool.STORAGE, storage.read_file, bucket, file.key
                )
                decoded = content.decode('utf-8')
            except BlockingPoolBusyError:
                raise  # overload, not a missing file
            # Each cloud SDK raises its own types. The message is dropped because
            # it can quote what was read.
            except Exception as exc:
                snapshot.unread.append(
                    Unread(file.key, type(exc).__name__, file.source, file.name)
                )
                return None
        if file.format != TEXT:
            snapshot.texts[(file.source, file.name)] = decoded
            snapshot.paths[(file.source, file.name)] = file.key
        return Document(
            file.source, file.name, decoded, file.format, file.current_version
        )

    reads = [
        asyncio.create_task(read(file))  # concurrency: allowed - awaited below
        for file in files
    ]
    try:
        documents = await asyncio.gather(*reads)
    except BaseException:
        # No more reads for an answer that nobody gets.
        for task in reads:
            task.cancel()
        raise
    return [document for document in documents if document is not None]
