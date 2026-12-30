"""Turn what was read into findings and suggestions.

Something may only use what is in its own namespace. After the upgrade nearly
everything is in `default`, so for whatever another namespace needs from there, also
through other things in there, this suggests how that gets one of its own.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from operator import attrgetter
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from agents_module.utils.entity_model import (
    API_SERVICE,
    FUNCTION,
    SECRET,
    TOOL,
    TRIGGER,
    Entity,
    Location,
    Reference,
    Snapshot,
    Use,
    meant,
)
from agents_module.utils.entity_references import UUID_PATTERN
from db_repo_module.ownership import DEFAULT_NAMESPACE
from floware.namespace_audit.loader import (
    COPYABLE_KINDS,
    MOVABLE_KINDS,
    QUALIFIED_KINDS,
)
from namespaces_module.names import NAME_PATTERN

# What something uses, and every place that says so.
Edges = Dict[Entity, Dict[Entity, List[Use]]]

FINDINGS = (
    'cross_namespace',
    'dangling',
    'unresolved',
    'trigger_mismatch',
    'name_problem',
    'own_bucket',
)


class Index:
    """Finds the entity a reference means."""

    def __init__(self, snapshot: Snapshot):
        self._snapshot = snapshot
        self._by_id: Dict[str, List[Entity]] = defaultdict(list)
        self._by_name: Dict[Tuple[str, str], List[Entity]] = defaultdict(list)
        # What is named together with its namespace, so only one can be meant.
        self._by_path: Dict[Tuple[str, str], Entity] = {}
        for entity in snapshot.entities:
            if entity.kind == API_SERVICE:
                # An ordinary word such as `crm`, never searched for in text.
                self._by_name[(API_SERVICE, entity.id)].append(entity)
                continue
            if UUID_PATTERN.fullmatch(entity.id):
                self._by_id[entity.id.lower()].append(entity)
            if entity.kind in QUALIFIED_KINDS:
                key = f'{entity.namespace}/{entity.name}'
                self._by_path[(entity.kind, key)] = entity
            elif entity.kind in (FUNCTION, SECRET):
                self._by_name[(entity.kind, entity.name)].append(entity)

    def find(
        self,
        reference: Reference,
        seen_from: str,
        where: Callable[[Entity], str] = attrgetter('namespace'),
    ) -> Optional[Entity]:
        """What it means for something in the namespace ``seen_from``, if everything
        is ``where`` that says."""

        def one(found: Iterable[Entity]) -> Optional[Entity]:
            return meant(found, seen_from, where)

        kind, key = reference.kind, reference.key
        if kind is None:
            return one(self._by_id.get(key, ()))
        if kind == TOOL:
            # Same order as AgentInferenceService: a function by name, then
            # `<service>_<api>` split at the first underscore. What is elsewhere
            # comes last: it may not be used.
            service, separator, _ = key.partition('_')
            names = [(FUNCTION, key)] + [(API_SERVICE, service)] * bool(separator)
            found = [one(self._by_name.get(name, ())) for name in names]
            return min(
                filter(None, found), key=lambda e: where(e) != seen_from, default=None
            )
        if (kind, key) in self._by_path:
            return self._by_path[(kind, key)]
        return one(self._by_name.get((kind, key), ())) or one(
            entity for entity in self._by_id.get(key, ()) if entity.kind == kind
        )

    def was_read(self, kind: str) -> bool:
        """False if a missing entity may only be missing from what was read."""
        kinds = (FUNCTION, API_SERVICE) if kind == TOOL else (kind,)
        return not self._snapshot.unread_kinds.intersection(kinds)

    def has_version(self, entity: Entity, version: Optional[int]) -> bool:
        if version is None:
            return True
        live = self._snapshot.live_versions.get(entity)
        return live is None or version in live


def analyse(snapshot: Snapshot) -> Dict[str, Any]:
    """The findings by type, and what to do about the things in `default`."""
    index = Index(snapshot)
    findings: Dict[str, List[Dict[str, Any]]] = {name: [] for name in FINDINGS}
    owners = {entity: entity.namespace for entity in snapshot.entities}

    _check_names(snapshot, findings)
    _check_triggers(snapshot, owners, findings)
    findings['own_bucket'] = [
        {'datasource': describe(datasource)}
        for datasource in _sorted(snapshot.on_own_bucket)
    ]
    edges = _connect(snapshot, index, findings)
    findings['cross_namespace'] = [
        {
            'source': describe(source),
            'target': describe(target),
            'from_namespace': owners[source],
            'to_namespace': owners[target],
            'in_current_version': any(
                use.location.current_version is not False
                for use in edges[source][target]
            ),
            'locations': _locations(edges[source][target]),
        }
        for source in _sorted(edges)
        for target in _sorted(edges[source])
        if owners[source] != owners[target]
    ]
    return {'findings': findings, 'suggestions': _suggest(owners, edges)}


def _sorted(entities: Iterable[Entity]) -> List[Entity]:
    return sorted(entities, key=lambda e: (e.kind, e.namespace, e.name, e.id))


def describe(entity: Entity) -> Dict[str, Any]:
    return {
        'kind': entity.kind,
        'id': entity.id,
        'name': entity.name,
        'namespace': entity.namespace,
    }


def _locations(uses: Iterable[Use]) -> List[Dict[str, Any]]:
    return [describe_location(use.location) for use in uses]


def describe_location(location: Location) -> Dict[str, Any]:
    described: Dict[str, Any] = {'document': location.document}
    if location.path:
        described['path'] = location.path
    if location.current_version is not None:
        described['current_version'] = location.current_version
    return described


def _check_names(snapshot: Snapshot, findings: Dict[str, List]) -> None:
    same_when_lowered = Counter(name.lower() for name in snapshot.namespaces)

    for name in sorted(snapshot.namespaces):
        problems = []
        if not NAME_PATTERN.match(name):
            problems.append('breaks_name_rule')
        if '/' in name:
            problems.append('contains_slash')
        if same_when_lowered[name.lower()] > 1:
            problems.append('differs_only_by_case')
        if problems:
            findings['name_problem'].append({'namespace': name, 'problems': problems})


def _check_triggers(
    snapshot: Snapshot,
    owners: Dict[Entity, str],
    findings: Dict[str, List],
) -> None:
    """Triggers run in their target's namespace, whatever their own column says."""
    triggers = (e for e in snapshot.entities if e.kind == TRIGGER and not e.deleted)
    for trigger in sorted(triggers, key=lambda trigger: trigger.id):
        target = snapshot.started_by(trigger)
        if target is None:
            continue
        owners[trigger] = target.namespace
        if trigger.namespace != target.namespace:
            findings['trigger_mismatch'].append(
                {
                    'trigger': describe(trigger),
                    'target': describe(target),
                }
            )


def _connect(snapshot: Snapshot, index: Index, findings: Dict[str, List]) -> Edges:
    edges: Edges = defaultdict(lambda: defaultdict(list))
    for use in snapshot.uses:
        reference = use.reference
        finding = {
            'source': describe(use.source),
            'location': describe_location(use.location),
            'target_kind': reference.kind,
        }
        if reference.key is None:
            findings['unresolved'].append(finding)
            continue

        target = index.find(reference, use.source.namespace)
        if target is None:
            # An unknown id in free text is not a reference to anything.
            if reference.kind is not None and index.was_read(reference.kind):
                findings['dangling'].append(
                    {**finding, 'target': _target(reference), 'problem': 'missing'}
                )
            continue
        finding['target_kind'] = target.kind
        if target.deleted or not index.has_version(target, reference.version):
            problem = 'deleted' if target.deleted else 'version_missing'
            findings['dangling'].append(
                {**finding, 'target': _target(reference), 'problem': problem}
            )
            if target.deleted:
                continue
        if target != use.source:
            edges[use.source][target].append(use)
    return edges


def _target(reference: Reference) -> str:
    version = '' if reference.version is None else f'@{reference.version}'
    return f'{reference.key}{version}'


def _suggest(owners: Dict[Entity, str], edges: Edges) -> List[Dict[str, Any]]:
    """For whatever other namespaces need from `default`: move it, copy it, or make
    another one there."""

    def needed_by(sources: Iterable[Entity]) -> Set[Entity]:
        """What they use from `default`, and what that uses in turn."""
        needed: Set[Entity] = set()
        waiting = [*sources]
        while waiting:
            for target in edges.get(waiting.pop(), ()):
                if owners[target] == DEFAULT_NAMESPACE and target not in needed:
                    needed.add(target)
                    waiting.append(target)
        return needed

    used_in: Dict[Entity, Set[str]] = defaultdict(set)
    for namespace in {*owners.values()} - {DEFAULT_NAMESPACE}:
        for entity in needed_by(e for e in edges if owners[e] == namespace):
            used_in[entity].add(namespace)
    # What nobody else needs stays, with all that it uses.
    stays = needed_by(
        e for e in edges if owners[e] == DEFAULT_NAMESPACE and e not in used_in
    )

    suggestions = {}
    for entity, namespaces in used_in.items():
        only_one = len(namespaces) == 1 and entity not in stays
        if only_one and entity.kind in MOVABLE_KINDS:
            suggestions[entity] = 'move'
        elif entity.kind in COPYABLE_KINDS:
            suggestions[entity] = 'copy'
        else:
            suggestions[entity] = 'make_another'

    # A move changes the names in what uses it, but a copy does not. The copy of
    # something that uses it gets the new names too.
    old_names: Dict[Entity, Dict[Entity, List[Use]]] = defaultdict(dict)
    for source, targets in edges.items():
        if owners[source] == DEFAULT_NAMESPACE and suggestions.get(source) != 'move':
            continue
        for target, uses in targets.items():
            named = [use for use in uses if use.reference.kind in QUALIFIED_KINDS]
            if named and suggestions.get(target) == 'copy':
                old_names[target][source] = named

    return [
        {
            'entity': describe(entity),
            'suggestion': suggestions[entity],
            'namespaces': sorted(used_in[entity]),
            'change_name_in': [
                {
                    'source': describe(source),
                    'locations': _locations(old_names[entity][source]),
                }
                for source in _sorted(old_names[entity])
            ],
        }
        for entity in _sorted(suggestions)
    ]
