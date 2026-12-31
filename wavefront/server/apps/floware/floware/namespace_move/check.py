"""What a move to another namespace would break, from a Snapshot. Pure.

Something may only point at its own namespace. Every reference that touches what
moves is held to that before and after the move, for the whole batch at once.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set, Tuple

from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CHATBOT,
    CONFIGURATION,
    FUNCTION,
    IMAGE_KNOWLEDGE_BASE,
    KNOWLEDGE_BASE,
    OAUTH_APP,
    SECRET,
    TOOL,
    TRIGGER,
    VOICE_AGENT,
    VOICE_TOOL,
    WORKFLOW,
    Entity,
    Snapshot,
    Use,
    meant,
    version_name,
)
from agents_module.utils.entity_references import UUID_PATTERN
from db_repo_module.models.voice_agent_tool_association import (
    VoiceAgentToolAssociation,
)
from flo_cloud.exceptions import CloudStorageFileNotFoundError
from floware.namespace_audit.analysis import Index, describe, describe_location
from floware.namespace_audit.loader import (
    COPYABLE_KINDS,
    MOVABLE_KINDS,
    QUALIFIED_KINDS,
)

if TYPE_CHECKING:
    from floware.namespace_move.files import Write

GUARDRAIL_POLICY = 'guardrail_policy'

NOT_MOVABLE = {
    TRIGGER: 'A trigger goes where its agent or workflow goes.',
    CONFIGURATION: (
        'A configuration has its namespace in its name. Save it in the other '
        'namespace, change what reads it, then delete the old one.'
    ),
    GUARDRAIL_POLICY: 'Every namespace has its own guardrail policy.',
}

# Kinds that can use a name once in every namespace.
NAMED_IN_NAMESPACE = (
    AGENT,
    CHATBOT,
    CONFIGURATION,
    FUNCTION,
    KNOWLEDGE_BASE,
    OAUTH_APP,
    SECRET,
    VOICE_TOOL,
    WORKFLOW,
)

# Where an id in the text is how something is named, not a mention.
_NAMED_IN_TEXT = (VOICE_TOOL, API_SERVICE)
_TOOL_SETTINGS = VoiceAgentToolAssociation.config_overrides.key

_UNSEEN = (
    'What calls floware from outside cannot be seen here. Anything outside that '
    'uses what moves has to work in the new namespace too.'
)
# An API service, and what can call one by its address in floware.
_BY_ADDRESS = (API_SERVICE, VOICE_TOOL, VOICE_AGENT)
_UNSEEN_ADDRESSES = (
    'Nor can a voice tool that calls an API service through floware: look for '
    '/v1/api-services/ in its address.'
)
_UNSEEN_IMAGES = 'Nor can uses of an image knowledge base whose id is not a UUID.'
# In words, where the name of an error would say little to whoever moves things.
FILE_MISSING = CloudStorageFileNotFoundError.__name__
REASONS = {FILE_MISSING: 'the file is missing'}


@dataclass
class Plan:
    """What to move or to copy, and what stands in the way."""

    target: str
    # The id of each namespace, by its name. As in the Snapshot.
    namespace_ids: Dict[str, str] = field(default_factory=dict)
    # Everything by kind and id, as in the Snapshot.
    copies: Dict[Tuple[str, str], List[Entity]] = field(default_factory=dict)
    # Where everything is after the move.
    after: Dict[Entity, str] = field(default_factory=dict)
    moving: List[Entity] = field(default_factory=list)
    # Deleted ones in the target with the id of something that moves there. They go.
    replaced: Set[Entity] = field(default_factory=set)
    # Copies that took the place of one of these that was the original. Known only once
    # they are locked.
    now_original: Set[Entity] = field(default_factory=set)
    # Asked for, and there already.
    in_place: List[Entity] = field(default_factory=list)
    # Triggers of agents and workflows that move, which go with them.
    following: Set[Entity] = field(default_factory=set)
    # What points at something that moves, or is pointed at by it.
    connected: Set[Entity] = field(default_factory=set)
    # API services that hold the value of a secret that was asked for.
    using_secrets: Set[Entity] = field(default_factory=set)
    # Workflows that name an agent or workflow that was asked for.
    naming: Set[Entity] = field(default_factory=set)
    # What rows said that touches what moves, when it was checked.
    row_uses: Set[Tuple] = field(default_factory=set)
    # The files to write or to hold to what was read, and the versions of whose they
    # are.
    writes: List[Write] = field(default_factory=list)
    versions: Dict[Entity, Set[int]] = field(default_factory=dict)
    # As in the Snapshot.
    tool_links: Dict[Entity, Dict[str, Any]] = field(default_factory=dict)
    # What has a change in its YAML, for the answer.
    rewritten: List[Dict[str, Any]] = field(default_factory=list)
    # Cached copies of agents and workflows that are wrong afterwards.
    cache_keys: List[str] = field(default_factory=list)
    blockers: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)

    def id_of(self, namespace: str) -> str:
        return self.namespace_ids.get(namespace, namespace)

    def meant(self, kind: str, id: str, seen_from: str | None) -> Optional[Entity]:
        """What an id leads to now, seen from a namespace, by the id of that."""
        copies = self.copies.get((kind, id), ())
        return meant(copies, seen_from, lambda e: self.id_of(e.namespace))

    def block(self, problem: str, message: str, **details: Any) -> None:
        self.blockers.append(_finding(problem, message, details))

    def warn(self, problem: str, message: str, **details: Any) -> None:
        self.warnings.append(_finding(problem, message, details))


class Findings:
    """One for each pair and problem, with every place it was found in."""

    def __init__(self) -> None:
        self._found: Dict[Tuple, Tuple[Any, str, str, Dict[str, Any]]] = {}

    def add(self, report: Any, problem: str, message: str, use: Use, target: Any):
        """``report`` is the plan's ``block`` or ``warn``. ``target`` is what the use
        leads to, or another value that tells it apart."""
        key = (problem, use.source, target)
        if key not in self._found:
            details = {'source': describe(use.source), 'locations': []}
            if isinstance(target, Entity):
                details['target'] = describe(target)
            self._found[key] = (report, problem, message, details)
        self._found[key][3]['locations'].append(describe_location(use.location))

    def report(self) -> None:
        for report, problem, message, details in self._found.values():
            report(problem, message, **details)


def _finding(problem: str, message: str, details: Dict[str, Any]) -> Dict[str, Any]:
    message = message[0].upper() + message[1:]
    return {'problem': problem, 'message': message, **details}


def label(entity: Entity) -> str:
    return f"{entity.kind.replace('_', ' ')} '{entity.name}'"


def block_unread(plan: Plan, snapshot: Snapshot) -> None:
    """Block for every table that could not be read."""
    for unread in snapshot.failed_queries:
        plan.block('not_checked', f'Could not read {unread.source}: {unread.reason}.')


def check_move(
    snapshot: Snapshot, items: Iterable[Tuple[str, ...]], target: str
) -> Plan:
    """``items`` are kinds and ids, and the namespace each is in. That can be left
    out for an original."""
    target = snapshot.aliases.get(target, target)
    plan = Plan(target, snapshot.namespace_ids, snapshot.copies)
    if target not in snapshot.namespaces:
        plan.block('no_namespace', f"Namespace '{target}' does not exist.")
    block_unread(plan, snapshot)

    for item in dict.fromkeys(items):
        _add(plan, snapshot, *item)
    now = {entity: entity.namespace for entity in snapshot.entities}
    moving = {(entity.kind, entity.id) for entity in plan.moving}
    plan.replaced = {
        entity
        for entity, namespace in now.items()
        if entity.deleted and namespace == target and (entity.kind, entity.id) in moving
    }
    plan.after = {**now, **dict.fromkeys(plan.moving, target)}
    # Triggers run in their target's namespace, whatever their own column says.
    for trigger in snapshot.entities:
        started = snapshot.started_by(trigger) if trigger.kind == TRIGGER else None
        if started is not None:
            now[trigger], plan.after[trigger] = now[started], plan.after[started]
            if started in plan.moving:
                plan.following.add(trigger)

    _check_names(plan)
    _check_uses(plan, snapshot, now)

    files = sorted(
        (u for u in snapshot.unread if u not in snapshot.failed_queries),
        key=lambda u: (u.source, u.reason),
    )
    if files:
        plan.warn(
            'not_read',
            'These could not be read, so what they use is not known.',
            sources=[
                {'source': f.source, 'reason': REASONS.get(f.reason, f.reason)}
                for f in files
            ],
        )
    if any(entity.kind in (AGENT, WORKFLOW) for entity in plan.moving):
        plan.warn(
            'called_by_name',
            'Callers that name an agent or workflow in the address, as '
            '/v1/{namespace}/{name}/... does, have to use the new namespace.',
        )
        plan.warn(
            'other_guardrails',
            f"The guardrails of '{target}' apply to agents and workflows that move "
            'there.',
        )
    unseen = [_UNSEEN]
    if any(entity.kind in _BY_ADDRESS for entity in plan.moving):
        unseen.append(_UNSEEN_ADDRESSES)
    if any(
        entity.kind == IMAGE_KNOWLEDGE_BASE and not UUID_PATTERN.fullmatch(entity.id)
        for entity in plan.moving
    ):
        unseen.append(_UNSEEN_IMAGES)
    plan.warn('unseen_callers', ' '.join(unseen))
    return plan


def _add(
    plan: Plan,
    snapshot: Snapshot,
    kind: str,
    entity_id: str,
    namespace: Optional[str] = None,
) -> None:
    item = {'item': {'kind': kind, 'id': entity_id}}
    if kind not in MOVABLE_KINDS:
        reason = NOT_MOVABLE.get(kind, f"There is no kind '{kind}'.")
        plan.block('not_movable', reason, **item)
        return
    copies = [e for e in snapshot.copies.get((kind, entity_id), ()) if not e.deleted]
    if namespace is None:
        entity = next((e for e in copies if e.is_original), None)
    else:
        places = {e.namespace: e for e in copies}
        # In the target if this is the same move again.
        entity = places.get(snapshot.aliases.get(namespace, namespace)) or places.get(
            plan.target
        )
    if entity is None:
        name = kind.replace('_', ' ')
        plan.block('not_found', f"There is no {name} '{entity_id}'.", **item)
    elif entity not in (*plan.in_place, *plan.moving):
        is_there = entity.namespace == plan.target
        (plan.in_place if is_there else plan.moving).append(entity)


def _check_names(plan: Plan) -> None:
    """Nor may two things with the same id be in one namespace."""
    there = [
        entity
        for entity, namespace in plan.after.items()
        if namespace == plan.target and entity not in plan.replaced
    ]
    ids = Counter((entity.kind, entity.id) for entity in there)
    names = Counter(
        (entity.kind, entity.name)
        for entity in there
        # A deleted tool keeps its name.
        if entity.kind in NAMED_IN_NAMESPACE
        and (not entity.deleted or entity.kind == VOICE_TOOL)
    )
    for entity in plan.moving:
        if ids[(entity.kind, entity.id)] > 1:
            plan.block(
                'id_taken',
                f"'{plan.target}' has a copy of {label(entity)} already, with the "
                'same id.',
                source=describe(entity),
            )
        elif names[(entity.kind, entity.name)] > 1:
            plan.block(
                'name_taken',
                f"'{plan.target}' would have two {entity.kind.replace('_', ' ')}s "
                f"called '{entity.name}'.",
                source=describe(entity),
            )


def _check_uses(plan: Plan, snapshot: Snapshot, now: Dict[Entity, str]) -> None:
    index = index_after = Index(snapshot)
    if plan.replaced:
        stay = [e for e in snapshot.entities if e not in plan.replaced]
        index_after = Index(replace(snapshot, entities=stay))
    moving = plan.following.union(plan.moving)
    asked_for = moving.union(plan.in_place)
    # After a move that broke off halfway, a workflow may use these already.
    new_names = {
        (e.kind, f'{plan.target}/{e.name}')
        for e in moving
        if e.kind in (AGENT, WORKFLOW)
    }
    kinds = {entity.kind for entity in moving}
    if kinds & {FUNCTION, API_SERVICE}:
        kinds.add(TOOL)
    pinned = {
        (
            index.find(use.reference, now[use.source]),
            version_name(use.reference.version),
        )
        for use in snapshot.uses
        if use.reference.version is not None
    }

    findings = Findings()
    add = findings.add
    for use in snapshot.uses:
        source, reference = use.source, use.reference
        is_old = (
            use.location.current_version is False
            and (source, use.location.document) not in pinned
        )
        if reference.key is None:
            whose = snapshot.aliases.get(reference.namespace, reference.namespace)
            if (
                source in moving
                and whose in snapshot.namespaces
                and whose != plan.target
            ):
                _check_fixed_namespace(plan, findings, use, whose, now[source], is_old)
                continue
            # It may turn out to be something that moves away from the source.
            leaves = plan.after[source] != plan.target
            if source in moving or (reference.kind in kinds and leaves):
                kind = reference.kind.replace('_', ' ')
                add(
                    plan.warn,
                    'filled_in_at_run_time',
                    f'Which {kind} {label(source)} uses is only known when it runs.',
                    use,
                    reference.kind,
                )
            continue

        # An id or a name can lead to another copy than it did before.
        today = index.find(reference, now[source])
        found = index_after.find(reference, plan.after[source], plan.after.__getitem__)
        target = found or today
        worked = today is not None and not today.deleted
        if target is None or (target.deleted and not worked):
            # An unknown id in free text is not a reference to anything.
            known = reference.kind is not None and index.was_read(reference.kind)
            is_new_name = (reference.kind, reference.key) in new_names
            if source in moving and known and not is_new_name:
                kind = reference.kind.replace('_', ' ')
                add(
                    plan.warn,
                    'broken_already',
                    f"{label(source)} uses {kind} '{reference.key}', which does "
                    'not exist.',
                    use,
                    reference.key,
                )
            continue
        if target.kind == SECRET and asked_for & {today, target}:
            plan.using_secrets.add(source)
        if target == source or not moving & {source, today, target}:
            continue
        plan.connected |= {source, target}
        if worked:
            plan.connected.add(today)
        ends = (
            f"{label(source)} in '{plan.after[source]}' uses {label(target)} in "
            f"'{plan.after[target]}'"
        )
        if target.deleted:
            ends += ', which is deleted'
        elif plan.after[target] == plan.after[source]:
            if worked and today != target:
                add(
                    plan.warn,
                    'uses_another_copy',
                    f"After the move, {ends}, and no longer the one in '{now[today]}'.",
                    use,
                    target,
                )
            continue

        if not worked or now[today] != now[source]:
            add(
                plan.warn,
                'broken_already',
                f'After the move, {ends}. That is not allowed today either.',
                use,
                target,
            )
        elif reference.kind is None and not names_by_id(use):
            add(
                plan.warn,
                'mentioned_in_text',
                f'After the move, {ends}, if the id in its text is used as one.',
                use,
                target,
            )
        elif is_old:
            add(
                plan.warn,
                'old_version_breaks',
                f'After the move, an old version of {ends}. Runs that ask for that '
                'version will fail.',
                use,
                target,
            )
        else:
            add(
                plan.block,
                'would_break',
                f'After the move, {ends}. {_way_out(plan, today)}',
                use,
                target,
            )

    findings.report()


def _check_fixed_namespace(
    plan: Plan, findings: Findings, use: Use, whose: str, today: str, is_old: bool
) -> None:
    """Something that moves names a namespace that is not the target, and what it uses
    from there is only known when it runs. ``today`` is where it is now."""
    what = f"a {use.reference.kind.replace('_', ' ')} of '{whose}'"
    uses = (
        f"{label(use.source)} in '{plan.target}' uses {what}, and which one is only "
        'known when it runs'
    )
    if whose != today:
        findings.add(
            plan.warn,
            'broken_already',
            f'After the move, {uses}. That is not allowed today either.',
            use,
            whose,
        )
    elif is_old:
        findings.add(
            plan.warn,
            'old_version_breaks',
            f'After the move, an old version of {uses}. Runs that ask for that version '
            'will fail.',
            use,
            whose,
        )
    else:
        findings.add(
            plan.block,
            'would_break',
            f"After the move, {uses}. Save what it needs in '{plan.target}' too, and "
            'use that first.',
            use,
            whose,
        )


def _way_out(plan: Plan, used: Entity) -> str:
    """When only one of two moves: ``used``, or else what uses it."""
    if used.kind == CONFIGURATION:
        return f"Save it in '{plan.target}' too, and use that one first."
    if used.kind not in COPYABLE_KINDS:
        return 'Move both.'
    if used in plan.moving:
        return f'Move both, or copy {label(used)} instead.'
    if used.kind in QUALIFIED_KINDS:
        # What moves would go on naming the one that stays.
        return 'Move both.'
    return f"Move both, or copy {label(used)} to '{plan.target}' first."


def names_by_id(use: Use) -> bool:
    """Whether an id in this text is how knowledge bases and the like are named."""
    return use.source.kind in _NAMED_IN_TEXT or (
        use.source.kind == VOICE_AGENT and use.location.document == _TOOL_SETTINGS
    )
