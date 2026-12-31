"""The files of what moves or is copied, and of workflows that name what moves.

A file's path holds the namespace, and a workflow's YAML names others as
`namespace/name`. So a move writes every version to its new path, and changes the
name in every workflow that uses it. The files of functions and API services stay
where they are, and only have to be as the check saw them.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from agents_module.utils import cache_utils
from agents_module.utils.agent_utils import get_agent_yaml_key
from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    FUNCTION,
    WORKFLOW,
    Entity,
    Snapshot,
    version_name,
)
from agents_module.utils.workflow_utils import get_workflow_yaml_key
from common_module.blocking_io import Pool, run_in_pool
from common_module.log.logger import logger
from flo_cloud.exceptions import CloudStorageFileNotFoundError
from floware.namespace_audit.analysis import Index, describe, describe_location
from floware.namespace_audit.loader import STORAGE_CONCURRENCY
from floware.namespace_move.check import Plan, label
from floware.namespace_move.rewrite import CannotRewrite, rewrite_names

YAML_KEYS = {AGENT: get_agent_yaml_key, WORKFLOW: get_workflow_yaml_key}
# Of the copy by id, the lists, the current version and one version's YAML.
_CACHE_KEYS = {
    AGENT: (
        cache_utils.get_agent_by_id_cache_key,
        cache_utils.get_agents_list_cache_key,
        cache_utils.get_agent_current_version_cache_key,
        cache_utils.get_agent_yaml_cache_key,
    ),
    WORKFLOW: (
        cache_utils.get_workflow_by_id_cache_key,
        cache_utils.get_workflows_list_cache_key,
        cache_utils.get_workflow_current_version_cache_key,
        cache_utils.get_workflow_yaml_cache_key,
    ),
}

_MISSING = CloudStorageFileNotFoundError.__name__
# Files that no run can use either, so a name in one breaks nothing.
_UNUSABLE = (_MISSING, UnicodeDecodeError.__name__)


@dataclass(frozen=True)
class Write:
    """One version's file. The texts are None if there is no such file, and
    ``new_text`` also if it is not written."""

    owner: Entity
    old_key: str
    new_key: str
    old_text: Optional[str] = field(repr=False)
    new_text: Optional[str] = field(repr=False)

    @property
    def in_place(self) -> bool:
        return self.old_key == self.new_key


def plan_files(plan: Plan, snapshot: Snapshot) -> None:
    """Fill in what is written, and block what can't be."""
    for entity in plan.moving:
        key = (entity, 'definition')
        if entity.kind in (FUNCTION, API_SERVICE) and key in snapshot.texts:
            # Never written, but it says what is used, so it must not change.
            path = snapshot.paths[key]
            text = snapshot.texts[key]
            plan.writes.append(Write(entity, path, path, text, None))
    asked_for = {e for e in (*plan.moving, *plan.in_place) if e.kind in YAML_KEYS}
    if not asked_for:
        return
    moving = [entity for entity in plan.moving if entity.kind in YAML_KEYS]
    names: Dict[str, Dict[str, str]] = {AGENT: {}, WORKFLOW: {}}
    for entity in moving:
        namespace = entity.namespace
        others = [old for old, now in snapshot.aliases.items() if now == namespace]
        for called in (namespace, *others):
            old = f'{called}/{entity.name}'
            names[entity.kind][old] = f'{plan.target}/{entity.name}'

    naming = _naming(plan, snapshot, asked_for)
    rewritten: Dict[Entity, List[int]] = defaultdict(list)
    reasons = {unread.source: unread.reason for unread in snapshot.unread}
    workflows = [e for e in snapshot.entities if e.kind == WORKFLOW and moving]
    for entity in dict.fromkeys([*moving, *workflows]):
        versions = snapshot.live_versions.get(entity, set())
        is_moving = entity in asked_for and entity not in plan.in_place
        for version in sorted(versions):
            document = version_name(version)
            text = snapshot.texts.get((entity, document))
            old_key = _key(plan, entity, entity.namespace, version)
            if text is None:
                reason = reasons.get(old_key, 'not read')
                if reason not in ((_MISSING,) if is_moving else _UNUSABLE):
                    plan.block(
                        'not_checked',
                        f'Could not read {document} of {label(entity)}: {reason}.',
                        source=describe(entity),
                    )
            new_text = text
            places = naming.get((entity, document))
            if places and text is not None:
                try:
                    new_text = rewrite_names(text, names)
                except CannotRewrite as exc:
                    plan.block(
                        'cannot_rewrite',
                        f'{label(entity)} names something that moves, and that '
                        f'cannot be changed in its {document}: {exc}. Change it by '
                        'hand.',
                        source=describe(entity),
                        locations=places,
                    )
                if new_text != text:
                    rewritten[entity].append(version)
            if is_moving or new_text != text:
                new_key = _key(plan, entity, plan.after[entity], version)
                plan.writes.append(Write(entity, old_key, new_key, text, new_text))
                plan.versions[entity] = versions

    plan.rewritten = [
        {**describe(entity), 'versions': versions}
        for entity, versions in rewritten.items()
    ]


def _naming(
    plan: Plan, snapshot: Snapshot, asked_for: Set[Entity]
) -> Dict[Tuple[Entity, str], List[Dict[str, Any]]]:
    """The versions of workflows that name one of these, and where."""
    index = Index(snapshot)
    naming = defaultdict(list)
    for use in snapshot.uses:
        reference = use.reference
        if use.source.kind != WORKFLOW or reference.kind not in YAML_KEYS:
            continue
        if reference.key is None:
            continue
        if index.find(reference, use.source.namespace) not in asked_for:
            continue
        plan.naming.add(use.source)
        place = describe_location(use.location)
        naming[(use.source, use.location.document)].append(place)
    return naming


def _key(plan: Plan, entity: Entity, namespace: str, version: int) -> str:
    return YAML_KEYS[entity.kind](plan.id_of(namespace), entity.name, version)


def cache_keys(plan: Plan, snapshot: Snapshot) -> List[str]:
    """Every cached copy that says where one of these is, or holds its YAML. For
    what is there already too, so that the same move again clears them again."""
    # The definition of an API service is cached by its path, which only for a copy
    # says where it is.
    keys = [
        f'namespaces/{plan.id_of(namespace)}/api_services/{entity.id}.yaml'
        for entity in (*plan.moving, *plan.in_place)
        if entity.kind == API_SERVICE and not entity.is_original
        for namespace in (entity.namespace, plan.after[entity])
    ]
    for entity in (*plan.moving, *plan.in_place, *plan.naming):
        if entity.kind in YAML_KEYS:
            places = (entity.namespace, plan.after[entity])
            versions = snapshot.live_versions.get(entity, ())
            keys += definition_keys(entity, map(plan.id_of, places), versions)
    return list(dict.fromkeys(keys))


def definition_keys(
    entity: Entity, namespace_ids: Iterable[str], versions: Iterable[int]
) -> List[str]:
    """What is cached of an agent or workflow in these namespaces."""
    by_id, all_of, current_version, yaml = _CACHE_KEYS[entity.kind]
    keys = [by_id(entity.id), all_of(None)]
    for namespace_id in namespace_ids:
        keys += [all_of(namespace_id), current_version(namespace_id, entity.name)]
        keys += [yaml(namespace_id, entity.name, version) for version in versions]
    return keys


class DefinitionFiles:
    """Reads and writes them. A file's owner has to be locked."""

    def __init__(self, storage: Any, bucket: str):
        self._storage = storage
        self._bucket = bucket

    async def changed(self, writes: List[Write]) -> Optional[Entity]:
        """One whose file is not as the check saw it, if any."""
        found = await _several(self._read, [write.old_key for write in writes])
        for write, text in zip(writes, found):
            if text != write.old_text:
                return write.owner
        return None

    async def write(self, writes: List[Write]) -> None:
        """New paths first: until the rows are saved, only the others are noticed."""
        writes = [write for write in writes if write.new_text is not None]
        for in_place in (False, True):
            await _several(self._write, [w for w in writes if w.in_place is in_place])

    async def put_back(self, writes: List[Write]) -> None:
        """As it was before ``write``, which may have done any part of its work."""
        failed = []

        async def in_thread(call: Any, *args: Any, **kwargs: Any) -> Any:
            # Not the pool: it may be what was too busy to write.
            return await asyncio.to_thread(  # concurrency: allowed
                call, *args, **kwargs
            )

        async def undo(write: Write) -> None:
            read, save, delete = (
                self._storage.read_file,
                self._storage.save_small_file,
                self._storage.delete_file,
            )
            try:
                now = await in_thread(read, self._bucket, write.new_key)
                if now.decode('utf-8') != write.new_text:
                    return  # never written, or saved by someone since
                if write.in_place:
                    await in_thread(
                        save,
                        file_content=write.old_text.encode('utf-8'),
                        bucket_name=self._bucket,
                        key=write.new_key,
                        disable_cache=True,
                    )
                else:
                    await in_thread(delete, self._bucket, write.new_key)
            except CloudStorageFileNotFoundError:
                pass
            except Exception:
                logger.exception(f'Could not undo a write to {write.new_key}')
                failed.append(write.new_key)

        await _several(undo, [write for write in writes if write.new_text is not None])
        if failed:
            logger.error(
                'A move between namespaces failed, and so did undoing it. These may '
                f'name things where they are not yet: {", ".join(failed)}. Sending '
                'the same move again finishes it.'
            )

    async def copy(self, paths: Iterable[Tuple[str, str]]) -> List[str]:
        """From one path to another each. Answers with those where there is no file."""
        missing = []

        async def one(path: Tuple[str, str]) -> None:
            old, new = path
            try:
                content, content_type = await run_in_pool(
                    Pool.STORAGE,
                    self._storage.read_file_with_content_type,
                    self._bucket,
                    old,
                )
            except CloudStorageFileNotFoundError:
                missing.append(old)
                return
            await run_in_pool(
                Pool.STORAGE,
                self._storage.save_small_file,
                file_content=content,
                bucket_name=self._bucket,
                key=new,
                content_type=content_type,
            )

        await _several(one, paths)
        return missing

    async def remove(self, keys: Iterable[str]) -> None:
        """Files that nothing uses, after a copy that failed."""

        async def one(key: str) -> None:
            try:
                # Not the pool: it may be what was too busy to write.
                await asyncio.to_thread(  # concurrency: allowed
                    self._storage.delete_file, self._bucket, key
                )
            except CloudStorageFileNotFoundError:
                pass
            except Exception:
                logger.exception(f'Could not delete {key}, which nothing uses')

        await _several(one, keys)

    async def _read(self, key: str) -> Optional[str]:
        try:
            content = await run_in_pool(
                Pool.STORAGE, self._storage.read_file, self._bucket, key
            )
        except CloudStorageFileNotFoundError:
            return None
        return content.decode('utf-8')

    async def _write(self, write: Write) -> None:
        await run_in_pool(
            Pool.STORAGE,
            self._storage.save_small_file,
            file_content=write.new_text.encode('utf-8'),
            bucket_name=self._bucket,
            key=write.new_key,
            disable_cache=True,
        )


async def _several(do: Any, items: Iterable[Any]) -> List[Any]:
    """``do`` for each, a few at a time. Ends when all have, also if one fails."""
    limit = asyncio.Semaphore(STORAGE_CONCURRENCY)

    async def one(item: Any) -> Any:
        async with limit:
            return await do(item)

    results = await asyncio.gather(*map(one, items), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return results
