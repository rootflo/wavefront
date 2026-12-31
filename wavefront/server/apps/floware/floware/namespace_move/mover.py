"""Move things from one namespace to another. ``copier`` copies them."""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Set, Tuple

from sqlalchemy import delete, func, not_, or_, select, update
from sqlalchemy.exc import IntegrityError

from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CHATBOT,
    DATASOURCE,
    KNOWLEDGE_BASE,
    TRIGGER,
    VOICE_AGENT,
    WORKFLOW,
    Entity,
    Snapshot,
)
from authz_module.scope import system_scope
from common_module.log.logger import logger
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.agentic_trigger import AgenticTrigger
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.chat_session import ChatSession
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from db_repo_module.models.guardrail_policy import GuardrailPolicy
from db_repo_module.models.knowledge_base_documents import (
    IndexStatus,
    KnowledgeBaseDocuments,
)
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_version import WorkflowVersion
from db_repo_module.namespace_names import find_namespace_id
from floware.namespace_audit.analysis import describe
from floware.namespace_audit.loader import (
    COPYABLE_KINDS,
    ENTITIES,
    MOVABLE_KINDS,
    load_row_uses,
    load_snapshot,
)
from floware.namespace_move.caches import MovedCaches
from floware.namespace_move.check import (
    GUARDRAIL_POLICY,
    Plan,
    block_unread,
    check_move,
    label,
)
from floware.namespace_move.files import (
    YAML_KEYS,
    DefinitionFiles,
    cache_keys,
    plan_files,
)
from namespaces_module.errors import NamespaceNotFoundError
from namespaces_module.services.namespace_service import lock_namespace
from plugins_module.services.datasource_services import PLACE_FIELDS, same_place

# What goes with a thing.
_CONTENTS = (
    (CHATBOT, ChatSession.chatbot_id, 'chats'),
    (KNOWLEDGE_BASE, KnowledgeBaseDocuments.knowledge_base_id, 'documents'),
)

# Documents without embeddings, or with only some of them.
NOT_INDEXED_YET = (IndexStatus.QUEUED.value, IndexStatus.IN_PROGRESS.value)

_VERSIONS = ((AGENT, Agent, AgentVersion), (WORKFLOW, Workflow, WorkflowVersion))

# Files that have the id of what they belong to in their path. A copy has them in a
# folder of its namespace.
FILES = {API_SERVICE: 'api_services/{}.yaml', VOICE_AGENT: 'voice_agents/{}.mp3'}
# The same, where a row says what the path is.
_STORED_PATHS = (
    (DATASOURCE, DynamicQueryYaml, DynamicQueryYaml.datasource_id),
    (KNOWLEDGE_BASE, KnowledgeBaseDocuments, KnowledgeBaseDocuments.knowledge_base_id),
)


async def changed_definition(
    session: Any, files: DefinitionFiles, plan: Plan
) -> str | None:
    """An agent or workflow with other versions or files than the check saw, or a
    function or API service with another file.

    No agent or workflow can change from here on: a save waits for the locks. That
    of a function or API service writes its file first, so it still can.
    """
    for kind, model, version_model in _VERSIONS:
        # What moves is in the target by now, for this session.
        entities = {
            (uuid.UUID(e.id), plan.id_of(plan.after[e])): e
            for e in plan.versions
            if e.kind == kind
        }
        if not entities:
            continue
        ids = {id for id, _ in entities}
        owner_id = getattr(version_model, f'{kind}_id')
        live = defaultdict(set)
        for query in (
            select(model.id, model.namespace_id, model.current_version).where(
                model.id.in_(ids)
            ),
            select(owner_id, version_model.namespace_id, version_model.version).where(
                owner_id.in_(ids), version_model.is_deleted.is_(False)
            ),
        ):
            for id, namespace_id, version in await session.execute(query):
                live[(id, namespace_id)].add(version)
        for key, entity in entities.items():
            if live[key] != plan.versions[entity]:
                return label(entity)
    changed = await files.changed(plan.writes)
    return None if changed is None else label(changed)


async def was_saved(db_client: Any, plan: Plan) -> bool:
    """Whether what moves, or is copied, is in the target."""
    entity = plan.moving[0]
    for kind, id, _, namespace_id, deleted in ENTITIES:
        if kind != entity.kind:
            continue
        async with db_client.session() as session:
            found = await session.scalar(
                select(id).where(
                    id == id.type.python_type(entity.id),
                    namespace_id == plan.id_of(plan.target),
                    not_(deleted),
                )
            )
        return found is not None
    raise ValueError(entity.kind)


def log_conflict(error: IntegrityError, plan: Plan) -> None:
    """Without the message of the database: it can hold a whole row."""
    details = getattr(error.orig, 'diag', None)
    logger.warning(
        f"The database refused to change what is in namespace '{plan.target}': "
        f'constraint {getattr(details, "constraint_name", None)}, '
        f'SQLSTATE {getattr(error.orig, "sqlstate", None)}'
    )


async def _being_indexed(
    session: Any, bases: Dict[Tuple[str, str], Entity]
) -> Counter[Entity]:
    """How many documents of each still are. ``bases`` are by id, and the id of the
    namespace their documents are in."""
    document = KnowledgeBaseDocuments
    rows = await session.execute(
        select(document.knowledge_base_id, document.namespace_id, func.count())
        .where(
            document.knowledge_base_id.in_([uuid.UUID(id) for id, _ in bases]),
            document.index_status.in_(NOT_INDEXED_YET),
        )
        .group_by(document.knowledge_base_id, document.namespace_id)
    )
    return Counter(
        {
            bases[str(id), namespace_id]: count
            for id, namespace_id, count in rows
            if (str(id), namespace_id) in bases
        }
    )


async def _make_room(session: Any, row: Any, target_id: str) -> None:
    """Remove the deleted one with the id of ``row`` that the target has. Its chats
    are kept: they go to ``row``, and then with it."""
    model = type(row)
    if model is Chatbot:
        await session.execute(
            update(ChatSession)
            .where(
                ChatSession.chatbot_id == row.id, ChatSession.namespace_id == target_id
            )
            .values(namespace_id=row.namespace_id)
        )
    await session.execute(
        delete(model).where(
            model.id == row.id, model.namespace_id == target_id, model.is_deleted
        )
    )


def _touching(plan: Plan, snapshot: Snapshot) -> Dict[Tuple, Entity]:
    """What rows use that touches what moves, and whose row says so. In a form that
    can be compared between two reads: without names of namespaces, which can change,
    and without the place in the document, where text can shift."""
    moving = plan.following.union(plan.moving)
    places = {(e.kind, e.id, plan.id_of(e.namespace)) for e in moving}
    things = {(e.kind, e.id) for e in moving}
    # Ids found in text are in lower case.
    ids = {e.id.lower() for e in moving}
    found = {}
    for use in snapshot.row_uses:
        source, reference = use.source, use.reference
        if reference.key is None:
            continue
        namespace_id = snapshot.namespace_ids.get(source.namespace, source.namespace)
        place = (source.kind, source.id, namespace_id)
        if (
            place in places
            or (reference.kind, reference.key) in things
            or (reference.kind is None and reference.key in ids)
        ):
            form = (*place, use.location.document, reference.kind, reference.key)
            found[form] = source
    return found


def _check(snapshot: Snapshot, items: Iterable[Tuple[str, ...]], target: str) -> Plan:
    plan = check_move(snapshot, items, target)
    plan.row_uses = set(_touching(plan, snapshot))
    plan_files(plan, snapshot)
    plan.cache_keys = cache_keys(plan, snapshot)
    return plan


class NamespaceMover:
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
        # Only so that a move whose caller is gone is not thrown away.
        self._running: Set[asyncio.Task] = set()

    async def list_resources(self, name: str) -> List[Dict[str, Any]]:
        """Kind, id and name of everything in a namespace, and whether it can move
        and be copied. Without what is deleted.

        Raises:
            NamespaceNotFoundError: If there is no such namespace
        """
        resources = []
        with system_scope('listing what is in a namespace'):
            async with self._db_client.session() as session:
                found = await session.get(
                    Namespace, await find_namespace_id(session, name)
                )
                if found is None:
                    raise NamespaceNotFoundError(name)
                for kind, id, title, namespace_id, deleted in ENTITIES:
                    rows = await session.execute(
                        select(id, title)
                        .where(namespace_id == found.id, not_(deleted))
                        .order_by(title, id)
                    )
                    resources += [
                        {
                            'kind': kind,
                            'id': str(row[0]),
                            'name': row[1],
                            'movable': kind in MOVABLE_KINDS,
                            'copyable': kind in COPYABLE_KINDS,
                        }
                        for row in rows
                    ]
                if await session.get(GuardrailPolicy, found.id) is not None:
                    resources.append(
                        {
                            'kind': GUARDRAIL_POLICY,
                            'id': found.id,
                            'name': found.name,
                            'movable': False,
                            'copyable': False,
                        }
                    )
        return resources

    async def move(
        self, items: Iterable[Tuple[str, ...]], target: str, dry_run: bool = True
    ) -> Dict[str, Any]:
        """Move things, named by kind, id and the namespace they are in, into
        ``target``. Without the namespace the original moves.

        A dry run answers the same and changes nothing. Neither does a real run
        if there is a blocker.
        """
        with system_scope('moving things between namespaces'):
            plan = await self.check(items, target)
            if not dry_run and not plan.blockers:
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
            'moved': []
            if plan.blockers
            else [describe(entity) for entity in plan.moving],
        }

    async def check(self, items: Iterable[Tuple[str, ...]], target: str) -> Plan:
        """What stands in the way of a move, as things are now."""
        snapshot = await load_snapshot(self._db_client, self._storage, self._bucket)
        # Goes through every reference in the deployment.
        plan = await asyncio.to_thread(  # concurrency: allowed - computes only
            _check, snapshot, items, target
        )
        await self._check_places(plan)
        await self._check_contents(plan)
        await self._check_indexing(plan)
        await self._check_runs(plan)
        return plan

    async def _carry_out(self, plan: Plan) -> None:
        await self.apply(plan)
        if not plan.blockers:
            moved = [*plan.moving, *plan.in_place, *plan.using_secrets]
            plan.warnings += await self._caches.clear(dict.fromkeys(moved))

    async def apply(self, plan: Plan) -> None:
        """Save a checked move, or add a blocker if things changed since the check,
        among them a row that uses something new and touches what moves."""
        try:
            async with (
                # First, and until everything is saved: if Redis is down nothing
                # changes, and nobody caches what is only true halfway.
                self._cache_manager.invalidating(*plan.cache_keys),
                self._db_client.session() as session,
            ):
                await lock_namespace(session, plan.id_of(plan.target))
                changed = await self._move_rows(session, plan)
                if changed is None:
                    # With the locks held, and in another session, which does not
                    # see the move: what was there before it, without waiting.
                    now = await load_row_uses(self._db_client)
                    if now.failed_queries:
                        block_unread(plan, now)
                        return
                    # Only new ones: with fewer references nothing can break.
                    changed = next(
                        (
                            label(source)
                            for form, source in _touching(plan, now).items()
                            if form not in plan.row_uses
                        ),
                        None,
                    )
                if changed is None:
                    changed = await changed_definition(session, self._files, plan)
                if changed is None:
                    await self._move_files_of_copies(session, plan)
                    await self._save(session, plan)
                    return
        except NamespaceNotFoundError as exc:
            plan.block('no_namespace', str(exc))
            return
        except IntegrityError as exc:
            # Most likely someone took a name in the target.
            log_conflict(exc, plan)
            changed = 'Something'
        plan.block(
            'changed_meanwhile', f'{changed} changed since the check. Try again.'
        )

    @staticmethod
    async def _move_rows(session: Any, plan: Plan) -> str | None:
        """What is not as the check saw it, if anything.

        Also locks what the moved things use and are used by, always in the same
        order. Of two moves that are fine alone but not together, the second then
        waits here and sees what the first did.
        """
        target_id = plan.id_of(plan.target)
        moving = plan.following.union(plan.moving)
        started = {uuid.UUID(e.id) for e in moving if e.kind in (AGENT, WORKFLOW)}
        for kind, column, _, _, deleted in sorted(ENTITIES, key=lambda e: e[0]):
            ids = {e.id for e in moving | plan.connected if e.kind == kind}
            model, to_id = column.class_, column.type.python_type
            wanted = column.in_([to_id(id) for id in ids])
            if kind == TRIGGER and started:
                # Deleted ones too: they would keep the old namespace from being
                # deleted.
                wanted = or_(wanted, AgenticTrigger.entity_id.in_(started))
            elif not ids:
                continue
            rows = await session.execute(
                select(model, deleted)
                .where(wanted)
                .order_by(column, model.namespace_id)
                .with_for_update()
            )
            # By id, and then by the id of the namespace.
            found: Dict[str, Dict[str, Any]] = defaultdict(dict)
            # Those in the target, and whether each is the original.
            deleted_there: Dict[str, bool] = {}
            for row, is_deleted in rows:
                id = str(getattr(row, column.key))
                if not is_deleted:
                    found[id][row.namespace_id] = row
                elif row.namespace_id == target_id:
                    deleted_there[id] = getattr(row, 'is_original', False)
                if kind == TRIGGER and row.entity_id in started:
                    starts = plan.meant(
                        row.entity_type, str(row.entity_id), row.namespace_id
                    )
                    if starts not in moving:
                        continue
                    if not is_deleted and id not in ids:
                        return f"trigger '{row.name}'"
                    if is_deleted:
                        row.namespace_id = target_id
            for id in ids:
                known = {
                    plan.id_of(entity.namespace): entity
                    for entity in plan.copies[(kind, id)]
                    if not entity.deleted
                }
                # Copies in other namespaces too: the id could now lead to them.
                if found[id].keys() != known.keys():
                    if found[id] or not moving.isdisjoint(known.values()):
                        return label(next(iter(known.values())))
                    continue  # it no longer matters what it uses
                for namespace_id, entity in known.items():
                    if entity in moving:
                        row = found[id][namespace_id]
                        if id in deleted_there:
                            await _make_room(session, row, target_id)
                            if deleted_there[id]:
                                # Or no original would be left. Only now: there
                                # can't be two.
                                row.is_original = True
                                plan.now_original.add(entity)
                        row.namespace_id = target_id
        # Refused here if a name is taken, before any file is written.
        await session.flush()
        # Those that were added since the check. No more can be from here on.
        bases = {(e.id, target_id): e for e in plan.moving if e.kind == KNOWLEDGE_BASE}
        for base in await _being_indexed(session, bases) if bases else ():
            return label(base)
        return None

    async def _move_files_of_copies(self, session: Any, plan: Plan) -> None:
        """Copied, not moved: until the rows are saved, the old ones are in use."""
        target_id = plan.id_of(plan.target)
        paths: List[Tuple[str, str]] = []
        for entity in plan.moving:
            if entity.is_original:
                continue
            old = f'namespaces/{plan.id_of(entity.namespace)}/'
            # As ``file_path`` has it.
            is_original = entity in plan.now_original
            new = '' if is_original else f'namespaces/{target_id}/'
            if entity.kind in FILES:
                path = FILES[entity.kind].format(entity.id)
                paths.append((old + path, new + path))
            for kind, model, owner_id in _STORED_PATHS:
                if entity.kind != kind:
                    continue
                for row in await session.scalars(
                    select(model).where(
                        owner_id == uuid.UUID(entity.id),
                        # They went with it.
                        model.namespace_id == target_id,
                        model.file_path.startswith(old, autoescape=True),
                    )
                ):
                    path = row.file_path.removeprefix(old)
                    paths.append((old + path, new + path))
                    row.file_path = new + path
        await self._files.copy(paths)

    async def _save(self, session: Any, plan: Plan) -> None:
        """The files before the rows. Workflows then name the new place already, so
        if floware dies in between, the same move again finishes the job."""
        try:
            await self._files.write(plan.writes)
        except BaseException:
            # While the locks are held, or a save could come in between.
            await self._files.put_back(plan.writes)
            raise
        try:
            await session.commit()
        except BaseException:
            if not plan.writes:
                raise
            # Perhaps only the answer got lost. If that can't be found out, the
            # files stay: they are right after the same move again.
            if not await was_saved(self._db_client, plan):
                await self._files.put_back(plan.writes)
                raise
            logger.exception('A move between namespaces was saved, with an error')

    async def _check_runs(self, plan: Plan) -> None:
        """Runs of agents and workflows that are queued, or have no namespace yet."""
        moving = {e.id: e.kind for e in plan.moving if e.kind in YAML_KEYS}
        if not moving:
            return
        run = AsyncAgenticExecution
        unfiled: Counter[Entity] = Counter()
        unfinished: Counter[Entity] = Counter()
        async with self._db_client.session() as session:
            rows = await session.execute(
                select(
                    run.entity_id,
                    run.namespace_id,
                    func.count().filter(run.namespace_id.is_(None)).label('unfiled'),
                    func.count()
                    .filter(run.status.in_(('pending', 'in_progress')))
                    .label('unfinished'),
                )
                .where(run.entity_id.in_([uuid.UUID(id) for id in moving]))
                .group_by(run.entity_id, run.namespace_id)
            )
            for row in rows:
                id = str(row.entity_id)
                entity = plan.meant(moving[id], id, row.namespace_id)
                unfiled[entity] += row.unfiled
                unfinished[entity] += row.unfinished
        for entity in plan.moving:
            if unfiled[entity]:
                plan.block(
                    'runs_without_namespace',
                    f'The {label(entity)} has old runs without a namespace '
                    f'({unfiled[entity]}). They would be filed under '
                    f"'{plan.target}'. Run the app migration f1d8b36a7c05 first.",
                    source=describe(entity),
                    count=unfiled[entity],
                )
            if unfinished[entity]:
                plan.warn(
                    'unfinished_runs',
                    f'The {label(entity)} has runs that are queued or running '
                    f'({unfinished[entity]}). If namespaces are enforced, those that '
                    'have not started will fail.',
                    source=describe(entity),
                    count=unfinished[entity],
                )

    async def _check_places(self, plan: Plan) -> None:
        """Datasources that open what one of another namespace opens."""
        moving = [e for e in plan.moving if e.kind == DATASOURCE]
        if not moving:
            return

        def key(entity: Entity) -> Tuple[str, str]:
            return entity.id, plan.id_of(entity.namespace)

        # Nothing else of a config is read: it holds credentials.
        fields = [Datasource.config[f].astext.label(f) for f in PLACE_FIELDS]
        async with self._db_client.session() as session:
            rows = await session.execute(
                select(
                    Datasource.id,
                    Datasource.namespace_id,
                    Datasource.type.label('type'),
                    *fields,
                )
            )
            places = {(str(row.id), row.namespace_id): row._mapping for row in rows}
        for datasource in moving:
            place = places.get(key(datasource))
            for other, namespace in plan.after.items():
                if other.kind != DATASOURCE or place is None:
                    continue
                if namespace == plan.target:
                    continue
                its_place = places.get(key(other))
                if (
                    its_place is not None
                    and place['type'] == its_place['type']
                    and same_place(place['type'], place, its_place)
                ):
                    plan.warn(
                        'same_place',
                        f'{label(datasource)} opens the same bucket or '
                        f"dataset as {label(other)} in '{namespace}'.",
                        source=describe(datasource),
                        target=describe(other),
                    )

    async def _check_contents(self, plan: Plan) -> None:
        for kind, column, contents in _CONTENTS:
            moving = [e for e in plan.moving if e.kind == kind]
            if not moving:
                continue
            to_id = column.type.python_type
            namespace_id = column.class_.namespace_id
            async with self._db_client.session() as session:
                rows = await session.execute(
                    select(column, namespace_id, func.count())
                    .where(column.in_([to_id(e.id) for e in moving]))
                    .group_by(column, namespace_id)
                )
                counts = {(str(id), namespace): count for id, namespace, count in rows}
            for entity in moving:
                count = counts.get((entity.id, plan.id_of(entity.namespace)))
                if count:
                    plan.warn(
                        'takes_along',
                        f'{label(entity)} takes {count} {contents} with it.',
                        source=describe(entity),
                        count=count,
                    )

    async def _check_indexing(self, plan: Plan) -> None:
        """What is on its way to be indexed names the namespace it was in. It would be
        turned away after the move, and the document marked as failed."""
        bases = {
            (entity.id, plan.id_of(entity.namespace)): entity
            for entity in plan.moving
            if entity.kind == KNOWLEDGE_BASE
        }
        if not bases:
            return
        async with self._db_client.session() as session:
            waiting = await _being_indexed(session, bases)
        for base, count in waiting.items():
            plan.block(
                'being_indexed',
                f'{label(base)} has documents that are still being indexed: {count}. '
                'Wait for them. Delete those that never finish, and upload them again.',
                source=describe(base),
                count=count,
            )
