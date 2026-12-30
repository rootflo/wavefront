"""Keep an agent or workflow where it is while its file is written.

Moving one to another namespace moves its files and rewrites the workflows that
name it. A save that has already looked everything up would then write to the old
place, or put an old name back.
"""

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Set, Tuple
from uuid import UUID

from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.exc import IntegrityError

from authz_module.scope import system_scope
from common_module.errors import MovedMeanwhile
from db_repo_module.models.agent import Agent
from db_repo_module.models.workflow import Workflow
from db_repo_module.namespace_names import find_namespace_ids

from agents_module.utils.entity_model import AGENT, WORKFLOW, Entity
from agents_module.utils.entity_references import WORKFLOW_YAML, Document, extract

_MODELS = ((AGENT, Agent), (WORKFLOW, Workflow))

_FOREIGN_KEY_VIOLATION = '23503'


def is_gone(error: IntegrityError) -> bool:
    """Whether a new version was refused because what it is of is no longer in
    that namespace, and not because there is one with its number."""
    return getattr(error.orig, 'sqlstate', None) == _FOREIGN_KEY_VIOLATION


@asynccontextmanager
async def held_in_place(
    session_factory: Any,
    kind: str,
    entity_id: UUID,
    namespace_id: str,
    yaml_content: str,
) -> AsyncIterator[None]:
    """Hold this agent or workflow, and those its YAML names, for the body.

    Enter it right before the file is written, and not before a new version's row
    is: that waits for a move, which would wait for this.

    Raises:
        MovedMeanwhile: If it is no longer in ``namespace_id``, or one of those is gone
    """
    written = _named(kind, yaml_content)
    async with session_factory() as session:
        ids = await find_namespace_ids(
            session, {namespace for names in written.values() for namespace, _ in names}
        )
        named = {
            model_kind: {(ids[namespace], name) for namespace, name in names}
            for model_kind, names in written.items()
        }
        found: Set[Tuple[str, str]] = set()
        is_there = False
        with system_scope('see whether something was moved during a save'):
            # In the order a move takes them, or the two could wait for each other.
            for model_kind, model in _MODELS:
                # The one being saved: others can have the same id.
                saved = and_(model.id == entity_id, model.namespace_id == namespace_id)
                wanted = [saved] if model_kind == kind else []
                if named[model_kind]:
                    name = tuple_(model.namespace_id, model.name)
                    wanted.append(name.in_(named[model_kind]))
                if not wanted:
                    continue
                rows = await session.execute(
                    select(model.id, model.namespace_id, model.name)
                    .where(or_(*wanted))
                    .order_by(model.id, model.namespace_id)
                    # Shared: others may save and run it, only a move has to wait.
                    .with_for_update(read=True)
                )
                for row in rows:
                    found.add((model_kind, f'{row.namespace_id}/{row.name}'))
                    # A name in the YAML can lead to another copy of this id.
                    if (model_kind, row.id, row.namespace_id) == (
                        kind,
                        entity_id,
                        namespace_id,
                    ):
                        is_there = True
        wanted_names = {
            (model_kind, '/'.join(name))
            for model_kind, names in named.items()
            for name in names
        }
        if not is_there or not wanted_names <= found:
            raise MovedMeanwhile()
        yield


def _named(kind: str, yaml_content: str) -> Dict[str, Set[Tuple[str, str]]]:
    """The namespace and name of the agents and workflows that a YAML names."""
    named: Dict[str, Set[Tuple[str, str]]] = {AGENT: set(), WORKFLOW: set()}
    if kind == WORKFLOW:
        document = Document(Entity(kind, '', ''), '', yaml_content, WORKFLOW_YAML)
        for reference in extract(document, {}).references:
            if reference.kind in named and reference.key is not None:
                namespace, _, name = reference.key.partition('/')
                named[reference.kind].add((namespace, name))
    return named
