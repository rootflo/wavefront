"""Copy things from one namespace to another. ``copy_check`` says what and whether."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from sqlalchemy import delete, func, literal, not_, select
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ClauseElement

from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CHATBOT,
    DATASOURCE,
    FUNCTION,
    KNOWLEDGE_BASE,
    VOICE_AGENT,
    VOICE_TOOL,
    WORKFLOW,
)
from authz_module.scope import system_scope
from common_module.log.logger import logger
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.copies import file_path
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.guardrail_policy import GuardrailPolicy
from db_repo_module.models.knowledge_base_documents import (
    IndexStatus,
    KnowledgeBaseDocuments,
)
from db_repo_module.models.knowledge_base_embeddings import KnowledgeBaseEmbeddings
from db_repo_module.models.voice_agent_tool_association import (
    VoiceAgentToolAssociation,
)
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.namespace_owners import FUNCTION_FILES
from floware.namespace_audit.analysis import describe
from floware.namespace_audit.loader import ENTITIES, load_snapshot
from floware.namespace_move.caches import MovedCaches
from floware.namespace_move.check import Plan, label
from floware.namespace_move.copy_check import check_copy
from floware.namespace_move.files import DefinitionFiles
from floware.namespace_move.mover import FILES, changed_definition, was_saved
from namespaces_module.errors import NamespaceNotFoundError
from namespaces_module.services.namespace_service import lock_namespace

# What runs with guardrails, those of its own namespace.
_GUARDED = (AGENT, WORKFLOW, CHATBOT)
# Without embeddings, or with only some of them.
_NOT_INDEXED_YET = (IndexStatus.QUEUED.value, IndexStatus.IN_PROGRESS.value)
# A copy has times of its own.
_TIMES = ('created_at', 'updated_at')


# Of these a file can be missing: not every voice agent has its welcome message as
# one, and a document can still be searched.
_WORKS_WITHOUT = (VOICE_AGENT, KNOWLEDGE_BASE)
# Whose rows say what they use, or which version runs.
_SAY_WHAT_RUNS = (AGENT, WORKFLOW, CHATBOT, VOICE_AGENT, VOICE_TOOL)


class _Changed(Exception):
    """Something is not as the check saw it."""


class _File(NamedTuple):
    old_path: str
    new_path: str
    # Of what it belongs to.
    kind: str


class NamespaceCopier:
    """Everything runs with system scope: the route settled that the caller may."""

    def __init__(
        self,
        db_client: Any,
        cloud_storage_manager: Any,
        bucket_name: str,
        cache_manager: CacheManager,
        moved_caches: MovedCaches,
    ):
        self._db_client = db_client
        self._storage = cloud_storage_manager
        self._bucket = bucket_name
        self._files = DefinitionFiles(cloud_storage_manager, bucket_name)
        self._cache_manager = cache_manager
        self._caches = moved_caches
        # Only so that a copy whose caller is gone is not thrown away.
        self._running: Set[asyncio.Task] = set()

    async def copy(
        self,
        items: Iterable[Tuple[str, ...]],
        target: str,
        with_uses: bool = False,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """Copy things, named by kind, id and the namespace they are in, to
        ``target``. Without the namespace the original is copied. ``with_uses`` also
        copies what they use and the target does not have.

        A dry run answers the same and changes nothing. Neither does a real run
        if there is a blocker.
        """
        with system_scope('copying things to another namespace'):
            plan = await self.check(items, target, with_uses)
            if not dry_run and not plan.blockers and plan.moving:
                # In a task of its own, so that a caller who goes away does not
                # stop it halfway.
                task = asyncio.create_task(  # concurrency: allowed - see _running
                    self._carry_out(plan)
                )
                self._running.add(task)
                task.add_done_callback(self._running.discard)
                await asyncio.shield(task)
        return {
            'dry_run': dry_run,
            'blockers': plan.blockers,
            'warnings': plan.warnings,
            'rewritten': [] if plan.blockers else plan.rewritten,
            'copied': []
            if plan.blockers
            else [describe(entity) for entity in plan.moving],
        }

    async def check(
        self, items: Iterable[Tuple[str, ...]], target: str, with_uses: bool = False
    ) -> Plan:
        """What to copy and what stands in the way, as things are now."""
        snapshot = await load_snapshot(self._db_client, self._storage, self._bucket)
        # Goes through every reference in the deployment.
        plan = await asyncio.to_thread(  # concurrency: allowed - computes only
            check_copy, snapshot, items, target, with_uses
        )
        await self._check_guardrails(plan)
        await self._count_documents(plan)
        return plan

    async def _check_guardrails(self, plan: Plan) -> None:
        sources = {
            plan.id_of(entity.namespace): entity.namespace
            for entity in plan.moving
            if entity.kind in _GUARDED
        }
        if not sources:
            return
        policy, target_id = GuardrailPolicy, plan.id_of(plan.target)
        async with self._db_client.session() as session:
            rows = await session.execute(
                select(policy.namespace_id, policy.is_enabled).where(
                    policy.namespace_id.in_([*sources, target_id])
                )
            )
            is_enabled = {row.namespace_id: row.is_enabled for row in rows}
        if target_id in is_enabled:
            return
        guarded = sorted(sources[id] for id in sources if is_enabled.get(id))
        if guarded:
            plan.warn(
                'no_guardrails',
                f"'{plan.target}' has no guardrail policy, so the copies run without "
                f"guardrails there. '{', '.join(guarded)}' has one.",
            )

    async def _count_documents(self, plan: Plan) -> None:
        bases = [entity for entity in plan.moving if entity.kind == KNOWLEDGE_BASE]
        if not bases:
            return
        document = KnowledgeBaseDocuments
        async with self._db_client.session() as session:
            rows = await session.execute(
                select(
                    document.knowledge_base_id,
                    document.namespace_id,
                    func.count().label('all'),
                    func.count()
                    .filter(document.index_status.in_(_NOT_INDEXED_YET))
                    .label('waiting'),
                )
                .where(document.knowledge_base_id.in_([uuid.UUID(e.id) for e in bases]))
                .group_by(document.knowledge_base_id, document.namespace_id)
            )
            counts = {
                (str(row.knowledge_base_id), row.namespace_id): (row.all, row.waiting)
                for row in rows
            }
        for base in bases:
            key = (base.id, plan.id_of(base.namespace))
            all, waiting = counts.get(key, (0, 0))
            message = f'Documents of {label(base)} that are copied: {all - waiting}.'
            if waiting:
                message += (
                    f' Left out, because they are still being indexed: {waiting}. '
                    'Wait for them, or add them to the copy yourself.'
                )
            plan.warn(
                'documents',
                message,
                source=describe(base),
                count=all - waiting,
            )

    async def _carry_out(self, plan: Plan) -> None:
        await self.apply(plan)
        if not plan.blockers:
            plan.warnings += await self._caches.clear(
                dict.fromkeys([*plan.moving, *plan.using_secrets]),
                'Copied',
                f"Move the copies to '{plan.target}', where they are already, to retry.",
            )

    async def apply(self, plan: Plan) -> None:
        """Save a checked copy, or add a blocker if things changed since the check."""
        try:
            async with (
                # First, and until everything is saved: if Redis is down nothing
                # changes, and nobody caches what is only true halfway.
                self._cache_manager.invalidating(*plan.cache_keys),
                self._db_client.session() as session,
            ):
                await lock_namespace(session, plan.id_of(plan.target))
                changed = await self._lock_rows(session, plan)
                if changed is None:
                    changed = await changed_definition(session, self._files, plan)
                if changed is None:
                    # Refused here if a name or an id is taken, before any file is
                    # written.
                    files = await self._copy_rows(session, plan)
                    await self._save(session, plan, files)
                    return
        except NamespaceNotFoundError as exc:
            plan.block('no_namespace', str(exc))
            return
        except (IntegrityError, _Changed):
            changed = 'Something'
        plan.block(
            'changed_meanwhile', f'{changed} changed since the check. Try again.'
        )

    @staticmethod
    async def _lock_rows(session: Any, plan: Plan) -> Optional[str]:
        """What is not as the check saw it, if anything.

        Locks what is copied and what the copies use, in the order a move does.
        Shared: it may be used and added to, only moving, changing and deleting it
        have to wait.
        """
        for kind, column, _, namespace_id, deleted in sorted(
            ENTITIES, key=lambda e: e[0]
        ):
            ids = {e.id for e in {*plan.moving, *plan.connected} if e.kind == kind}
            if not ids:
                continue
            rows = await session.execute(
                select(column, namespace_id, column.class_.updated_at)
                .where(
                    column.in_([column.type.python_type(id) for id in ids]),
                    not_(deleted),
                )
                .order_by(column, namespace_id)
                .with_for_update(read=True)
            )
            found = {(str(id), namespace): at for id, namespace, at in rows}
            known = {
                (entity.id, plan.id_of(entity.namespace)): entity
                for id in ids
                for entity in plan.copies[(kind, id)]
                if not entity.deleted
            }
            # One more in another namespace too: the id could now lead to that.
            for id, _ in found.keys() ^ known.keys():
                return label(plan.copies[(kind, id)][0])
            for place, entity in known.items():
                if (
                    kind in _SAY_WHAT_RUNS
                    and entity in plan.moving
                    and entity.updated_at != found[place]
                ):
                    return label(entity)
        return None

    async def _copy_rows(self, session: Any, plan: Plan) -> List[_File]:
        """Answers with the files to copy, besides those in ``plan.writes``."""
        target_id = plan.id_of(plan.target)
        models = {kind: id.class_ for kind, id, *_ in ENTITIES}
        # An agent has one for each version, but those are not in its row.
        written = {write.owner: write.new_key for write in plan.writes}
        files: List[_File] = []
        # Always in the same order, so that two copies can't wait for each other.
        for entity in sorted(plan.moving, key=lambda e: (e.kind, e.id)):
            model = models[entity.kind]
            id = model.id.type.python_type(entity.id)
            place = (id, plan.id_of(entity.namespace))
            changed = {}
            if entity.kind == VOICE_AGENT:
                changed['inbound_numbers'] = []
            elif entity.kind == FUNCTION:
                changed['source'] = written[entity].removeprefix(FUNCTION_FILES)
            elif entity.kind == API_SERVICE:
                changed['service_def_path'] = written[entity]
            made = (
                await session.execute(
                    _copy_of_thing(model, *place, target_id, **changed)
                )
            ).one_or_none()
            if made is None:
                raise _Changed  # one with this id was made since the check
            if entity in plan.versions:
                await _copy_versions(
                    session, entity.kind, place, made, plan.versions[entity]
                )
            elif entity.kind == VOICE_AGENT:
                path = FILES[VOICE_AGENT].format(entity.id)
                old = path if entity.is_original else f'namespaces/{place[1]}/{path}'
                files.append(_File(old, file_path(made, path), VOICE_AGENT))
                links = plan.tool_links.get(entity, {})
                await _copy_tool_links(session, place, made, links)
            elif entity.kind == DATASOURCE:
                files += await _copy_queries(session, place, made)
            elif entity.kind == KNOWLEDGE_BASE:
                files += await _copy_documents(session, place, made)
        return files

    async def _save(self, session: Any, plan: Plan, files: List[_File]) -> None:
        """The files before the rows, which nothing uses until those are there."""
        new_files = [write.new_key for write in plan.writes]
        new_files += [file.new_path for file in files]
        try:
            paths = [(file.old_path, file.new_path) for file in files]
            missing = {*await self._files.copy(paths)}
            without = [file.kind for file in files if file.old_path in missing]
            if not {*without}.issubset(_WORKS_WITHOUT):
                raise _Changed
            await self._files.write(plan.writes)
        except BaseException:
            await self._files.remove(new_files)
            raise
        try:
            await session.commit()
        except BaseException:
            # Perhaps only the answer got lost. If that can't be found out, the
            # files stay.
            if not await was_saved(self._db_client, plan):
                await self._files.remove(new_files)
                raise
            logger.exception('A copy to a namespace was saved, with an error')
        lost = without.count(KNOWLEDGE_BASE)
        if lost:
            plan.warn(
                'files_missing',
                f'Documents whose file is gone: {lost}. Like the originals, their '
                'copies can be searched but not opened.',
                count=lost,
            )


# --- Rows ---------------------------------------------------------------------


def _copy_of(model: Any, *where: Any, **changed: Any) -> Insert:
    """Copy rows inside the database, with ``changed`` in the place of what they have.

    So nothing big passes through here, and a JSON column without a value stays
    without one.
    """
    table = model.__table__
    values = {
        column.name: column for column in table.columns if column.name not in _TIMES
    }
    for name, value in changed.items():
        if not isinstance(value, ClauseElement):
            value = literal(value, table.c[name].type)
        values[name] = value
    return insert(table).from_select([*values], select(*values.values()).where(*where))


def _copy_of_thing(
    model: Any, id: Any, namespace_id: str, target_id: str, **changed: Any
) -> Insert:
    """Of something that can be copied. Answers with one row, or with none if the
    target has one with this id.

    One that was deleted is written over. It stays the original if it was: its files
    are where that says.
    """
    table = model.__table__
    copy = _copy_of(
        model,
        table.c.id == id,
        table.c.namespace == namespace_id,
        **{'namespace': target_id, 'is_original': False, **changed},
    )
    if 'is_deleted' in table.c:
        stays = ('id', 'namespace', 'is_original', *_TIMES)
        copy = copy.on_conflict_do_update(
            index_elements=['id', 'namespace'],
            set_={
                **{
                    c.name: copy.excluded[c.name]
                    for c in table.c
                    if c.name not in stays
                },
                'updated_at': func.now(),
            },
            where=table.c.is_deleted,
        )
    return copy.returning(table.c.namespace.label('namespace_id'), table.c.is_original)


async def _copy_versions(
    session: Any, kind: str, place: Tuple[Any, str], made: Any, versions: Set[int]
) -> None:
    model = AgentVersion if kind == AGENT else WorkflowVersion
    await session.execute(
        _copy_of(
            model,
            getattr(model, f'{kind}_id') == place[0],
            model.namespace_id == place[1],
            model.is_deleted.is_(False),
            # Not one that was added since the check: it has no file yet.
            model.version.in_(versions),
            id=func.gen_random_uuid(),
            namespace=made.namespace_id,
        )
    )


async def _copy_tool_links(
    session: Any, place: Tuple[Any, str], made: Any, links: Dict[str, Any]
) -> None:
    link = VoiceAgentToolAssociation
    mine = (link.voice_agent_id == place[0], link.namespace_id == place[1])
    rows = await session.execute(
        select(link.tool_id, link.updated_at)
        .where(*mine)
        .order_by(link.tool_id)
        .with_for_update(read=True)
    )
    if {str(id): updated_at for id, updated_at in rows} != links:
        raise _Changed
    # Of one that was deleted.
    await session.execute(
        delete(link).where(
            link.voice_agent_id == place[0], link.namespace_id == made.namespace_id
        )
    )
    await session.execute(
        _copy_of(
            link,
            *mine,
            # The lock does not keep others from adding one.
            link.tool_id.in_([uuid.UUID(id) for id in links]),
            id=func.gen_random_uuid(),
            namespace=made.namespace_id,
        )
    )


async def _copy_queries(session: Any, place: Tuple[Any, str], made: Any) -> List[_File]:
    query, files = DynamicQueryYaml, []
    mine = (query.datasource_id == place[0], query.namespace_id == place[1])
    rows = await session.execute(select(query.name, query.file_path).where(*mine))
    for name, old in rows.all():
        # As the service that saves them has it. ``old`` can be from before that.
        new = file_path(made, f'dynamic_query/v2/{place[0]}/{name}.yaml')
        await session.execute(
            _copy_of(
                query,
                *mine,
                query.name == name,
                namespace=made.namespace_id,
                file_path=new,
            )
        )
        files.append(_File(old, new, DATASOURCE))
    return files


async def _copy_documents(
    session: Any, place: Tuple[Any, str], made: Any
) -> List[_File]:
    document, files = KnowledgeBaseDocuments, []
    rows = await session.execute(
        select(document.id, document.file_path)
        .where(
            document.knowledge_base_id == place[0],
            document.namespace_id == place[1],
            func.coalesce(document.index_status, '').not_in(_NOT_INDEXED_YET),
        )
        # Nobody deletes one while its embeddings are copied.
        .with_for_update(read=True)
    )
    for id, old in rows.all():
        # Not made from the old id: a copy of the copy, or one that moved on, has it.
        new_id = uuid.uuid4()
        name = old.partition(f'/{id}/')[2] or old.rpartition('/')[2]
        new = file_path(made, f'kb_{place[0]}/{new_id}/{name}')
        await session.execute(
            _copy_of(
                document,
                document.id == id,
                id=new_id,
                namespace=made.namespace_id,
                file_path=new,
            )
        )
        await session.execute(
            _copy_of(
                KnowledgeBaseEmbeddings,
                KnowledgeBaseEmbeddings.document_id == id,
                id=func.gen_random_uuid(),
                document_id=new_id,
            )
        )
        files.append(_File(old, new, KNOWLEDGE_BASE))
    return files
