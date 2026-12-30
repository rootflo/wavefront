"""What to copy to another namespace, and what would not work there. Pure.

A copy keeps its id. So most of what it uses is found by the same id, in its own
namespace if that has it. Only what is named together with its namespace has to be
changed in the copy.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import replace
from functools import cached_property
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CONFIGURATION,
    DATASOURCE,
    EMAIL_CONNECTION,
    FUNCTION,
    IMAGE_KNOWLEDGE_BASE,
    SCHEDULED_JOB,
    SECRET,
    TRIGGER,
    VOICE_AGENT,
    VOICE_TOOL,
    WORKFLOW,
    Entity,
    Reference,
    Snapshot,
    Use,
    version_name,
)
from agents_module.utils.entity_references import (
    AGENT_YAML,
    FUNCTION_YAML,
    WORKFLOW_YAML,
    Document,
    extract,
    tool_id_parameters,
)
from db_repo_module.namespace_owners import FUNCTION_FILES
from floware.namespace_audit.analysis import Index, describe
from floware.namespace_audit.loader import (
    COPYABLE_KINDS,
    QUALIFIED_KINDS,
    by_current_name,
)
from floware.namespace_move.check import (
    FILE_MISSING,
    GUARDRAIL_POLICY,
    NAMED_IN_NAMESPACE,
    REASONS,
    Findings,
    Plan,
    label,
    names_by_id,
)
from floware.namespace_move.files import YAML_KEYS, Write, definition_keys
from floware.namespace_move.rewrite import CannotRewrite, rewrite_names

# And what to do instead.
NOT_COPYABLE = {
    EMAIL_CONNECTION: 'A mailbox is not copied. Connect one in the other namespace.',
    GUARDRAIL_POLICY: 'Every namespace has its own guardrail policy.',
    IMAGE_KNOWLEDGE_BASE: (
        'An image knowledge base is not copied. Make one in the other namespace.'
    ),
    SCHEDULED_JOB: 'A scheduled job is not copied. Make one in the other namespace.',
    TRIGGER: 'A trigger is not copied. Make one in the other namespace.',
}

_FORMATS = {AGENT: AGENT_YAML, WORKFLOW: WORKFLOW_YAML, FUNCTION: FUNCTION_YAML}


def check_copy(
    snapshot: Snapshot, items: Iterable[Tuple[str, ...]], target: str, with_uses: bool
) -> Plan:
    """``items`` are kinds and ids, and the namespace each is in. That can be left
    out for an original. In the plan, what is copied is ``moving``."""
    target = snapshot.aliases.get(target, target)
    plan = Plan(target, snapshot.namespace_ids, snapshot.copies)
    plan.tool_links = snapshot.tool_links
    plan.after = {entity: entity.namespace for entity in snapshot.entities}
    if target not in snapshot.namespaces:
        plan.block('no_namespace', f"Namespace '{target}' does not exist.")
        return plan
    for unread in snapshot.failed_queries:
        plan.block('not_checked', f'Could not read {unread.source}: {unread.reason}.')

    copying = _Copying(plan, snapshot)
    for item in dict.fromkeys(items):
        copying.ask_for(with_uses, *item)
    copying.follow_uses(with_uses)
    plan.moving = [*copying.made]
    copying.check_names()
    copying.check_files()
    copying.plan_files()
    copying.check_uses()
    copying.check_who_uses_them()
    copying.say_what_is_not_copied()
    return plan


class _Copying:
    def __init__(self, plan: Plan, snapshot: Snapshot):
        self._plan = plan
        self._snapshot = snapshot
        self._before = Index(snapshot)
        self._uses: Dict[Entity, List[Use]] = defaultdict(list)
        for use in snapshot.uses:
            self._uses[use.source].append(use)
        # What is copied, and the copy of it.
        self.made: Dict[Entity, Entity] = {}
        # What the target has, with the copies: by kind and id, and by kind and name.
        self._there: Dict[Tuple[str, str], Entity] = {}
        self._called: Dict[Tuple[str, str], Entity] = {}
        for entity in snapshot.entities:
            if entity.namespace == plan.target and not entity.deleted:
                self._add(entity)
        self._tools = tool_id_parameters()
        # Old versions that a current one asks for by number.
        self._pinned: Set[Tuple[Entity, str]] = set()
        # The new text of each document of a copy, and why it could not be changed.
        self._texts: Dict[Tuple[Entity, str], str] = {}
        self._reasons: Dict[Tuple[Entity, str], str] = {}

    def _add(self, entity: Entity) -> None:
        self._there[(entity.kind, entity.id)] = entity
        self._called[(entity.kind, entity.name)] = entity

    def _make(self, entity: Entity) -> None:
        copy = replace(entity, namespace=self._plan.target, is_original=False)
        self.made[entity] = copy
        self._add(copy)

    # --- What is copied ---

    def ask_for(
        self,
        with_uses: bool,
        kind: str,
        entity_id: str,
        namespace: Optional[str] = None,
    ) -> None:
        plan, item = self._plan, {'item': {'kind': kind, 'id': entity_id}}
        if kind not in COPYABLE_KINDS:
            reason = NOT_COPYABLE.get(kind, f"There is no kind '{kind}'.")
            plan.block('not_copyable', reason, **item)
            return
        namespace = self._snapshot.aliases.get(namespace, namespace)
        entity = next(
            (
                copy
                for copy in self._snapshot.copies.get((kind, entity_id), ())
                if not copy.deleted
                and (copy.is_original if namespace is None else True)
                and namespace in (None, copy.namespace)
            ),
            None,
        )
        if entity is None:
            name = kind.replace('_', ' ')
            plan.block('not_found', f"There is no {name} '{entity_id}'.", **item)
        elif entity.namespace == plan.target and with_uses:
            # Only what it uses is copied.
            if entity not in plan.in_place:
                plan.in_place.append(entity)
        elif (kind, entity_id) in self._there:
            if entity not in self.made:
                plan.block(
                    'id_taken',
                    f"'{plan.target}' has {label(entity)} already, or another with "
                    'its id.',
                    source=describe(entity),
                )
        else:
            self._make(entity)

    def follow_uses(self, with_uses: bool) -> None:
        """Copy what these use and the target does not have, and what that uses.
        Without ``with_uses``, only find the versions that they ask for."""
        reached = dict.fromkeys([*self.made, *self._plan.in_place])
        found = -1
        while found != len(reached) + len(self._pinned):
            found = len(reached) + len(self._pinned)
            for source in [*reached]:
                for use in self._uses[source]:
                    entity = self._reach(source, use, with_uses)
                    if entity is not None and with_uses:
                        reached[entity] = None

    def _reach(self, source: Entity, use: Use, with_uses: bool) -> Optional[Entity]:
        """What a use leads on to, copied if it has to be."""
        reference = use.reference
        used = self._before.find(reference, source.namespace)
        if used is None or used.deleted or not self._counts(use):
            return None
        if reference.version is not None:
            self._pinned.add((used, version_name(reference.version)))
        own = self._own(reference, used)
        if own is not None:
            return used if used in self.made else own
        if not with_uses or used.kind not in COPYABLE_KINDS:
            return None
        if source not in self.made and reference.kind in QUALIFIED_KINDS:
            # In the target already, and will go on naming the one elsewhere.
            return None
        self._make(used)
        return used

    def _own(self, reference: Reference, used: Entity) -> Optional[Entity]:
        """What the target has for this, by its id or by the name that leads to it."""
        own = self._twin(used)
        if own is None and reference.kind not in QUALIFIED_KINDS:
            found = self._before.find(reference, self._plan.target)
            if found is not None and self._there.get((found.kind, found.id)) == found:
                return found
        return own

    def _twin(self, entity: Entity) -> Optional[Entity]:
        """The one in the target with this id, or else, in the place of something
        named with a namespace that the target may not use, the one of this name."""
        own = self._there.get((entity.kind, entity.id))
        if own is None and entity.kind in QUALIFIED_KINDS and self._is_out(entity):
            own = self._called.get((entity.kind, entity.name))
        return own

    def _is_out(self, entity: Entity) -> bool:
        return entity.namespace != self._plan.target

    def _counts(self, use: Use) -> bool:
        """Not an id that is only mentioned, nor what only an old version uses."""
        is_named = use.reference.kind is not None or names_by_id(use)
        is_old = use.location.current_version is False
        return is_named and (
            not is_old or (use.source, use.location.document) in self._pinned
        )

    def check_names(self) -> None:
        taken: Dict[Tuple[str, str], Entity] = {}
        for entity in self._snapshot.entities:
            # A copy is written over one with its id that was deleted.
            stays = self._there.get((entity.kind, entity.id), entity) == entity
            if entity.namespace == self._plan.target and stays:
                # A deleted tool keeps its name.
                if not entity.deleted or entity.kind == VOICE_TOOL:
                    taken[(entity.kind, entity.name)] = entity
        for entity in self.made:
            name = (entity.kind, entity.name)
            if entity.kind in NAMED_IN_NAMESPACE and name in taken:
                self._plan.block(
                    'name_taken',
                    f"'{self._plan.target}' would have two "
                    f"{entity.kind.replace('_', ' ')}s called '{entity.name}'.",
                    source=describe(entity),
                )
            taken[name] = entity

    # --- Its files ---

    def check_files(self) -> None:
        plan = self._plan
        for unread in self._snapshot.unread:
            owner = unread.owner
            if owner not in self.made:
                continue
            of = f'{unread.document} of {label(owner)}'
            source = describe(owner)
            if unread.reason == FILE_MISSING and owner.kind in YAML_KEYS:
                # Often an old version, which nobody could mend.
                plan.warn(
                    'files_missing',
                    f'There is no file of {of}, so it does not run. Neither will that '
                    'of the copy.',
                    source=source,
                )
            else:
                reason = REASONS.get(unread.reason, unread.reason)
                plan.block(
                    'not_checked', f'Could not read {of}: {reason}.', source=source
                )

    def plan_files(self) -> None:
        """The YAML of the copies, with the target in the names."""
        plan, target_id = self._plan, self._plan.id_of(self._plan.target)
        names, settings = self._new_names()
        rewritten: Dict[Entity, List[int]] = defaultdict(list)
        for source in self.made:
            if source.kind == API_SERVICE:
                key = (source, 'definition')
                text = self._snapshot.texts.get(key)
                # Never written over another, so it is not an original.
                path = f'namespaces/{target_id}/api_services/{source.id}.yaml'
                # Left over, if there was a copy before.
                plan.cache_keys.append(path)
                old_path = self._snapshot.paths.get(key, '')
                plan.writes.append(Write(source, old_path, path, text, text))
            if source.kind not in _FORMATS:
                continue
            for document, version, old_path, new_path in self._documents(source):
                key = (source, document)
                text = new_text = self._snapshot.texts.get(key)
                if text is not None:
                    try:
                        new_text = rewrite_names(text, names, settings)
                    except CannotRewrite as exc:
                        self._reasons[key] = str(exc)
                    self._texts[key] = new_text
                if new_text != text:
                    rewritten[source] += [version] if version else []
                plan.writes.append(Write(source, old_path, new_path, text, new_text))
        plan.rewritten = [
            {**describe(entity), 'versions': versions}
            for entity, versions in rewritten.items()
        ]

    def _documents(
        self, source: Entity
    ) -> Iterator[Tuple[str, Optional[int], str, str]]:
        """The name, the version and the old and new path of each file with YAML."""
        plan = self._plan
        if source.kind == FUNCTION:
            name = 'definition'
            # Not called by its id: every copy has a file of its own.
            new_path = f'{FUNCTION_FILES}{uuid.uuid4()}.yaml'
            yield name, None, self._snapshot.paths.get((source, name), ''), new_path
            return
        versions = self._snapshot.live_versions.get(source, set())
        plan.versions[source] = versions
        source_id, target_id = map(plan.id_of, (source.namespace, plan.target))
        plan.cache_keys += definition_keys(source, [target_id], versions)
        path = YAML_KEYS[source.kind]
        for version in sorted(versions):
            paths = (path(id, source.name, version) for id in (source_id, target_id))
            yield version_name(version), version, *paths

    def _new_names(self):
        """For whatever the target has too: names lead there, as ids do."""
        target = self._plan.target
        called: Dict[str, List[str]] = defaultdict(list)
        for name in self._snapshot.namespaces:
            called[name].append(name)
        for old, name in self._snapshot.aliases.items():
            called[name].append(old)

        names: Dict[str, Dict[str, str]] = {AGENT: {}, WORKFLOW: {}}
        # What is only known when it runs is looked up in the target too.
        settings: Dict[Tuple[str, Optional[str]], str] = {
            (each, None): target
            for name, ways in called.items()
            if name != target
            for each in ways
        }
        for entity in self._snapshot.entities:
            if entity.kind not in QUALIFIED_KINDS or entity.namespace == target:
                continue
            own = self._twin(entity)
            if own is None:
                continue
            for namespace in called[entity.namespace]:
                if entity.kind != CONFIGURATION:
                    new = f'{target}/{own.name}'
                    names[entity.kind][f'{namespace}/{entity.name}'] = new
                elif own.name == entity.name:
                    settings[(namespace, entity.name)] = target
        return names, settings

    # --- What it uses ---

    @cached_property
    def _after(self) -> Index:
        """Where everything leads to with the copies there. Not before all are made."""
        made = {(entity.kind, entity.id) for entity in self.made}
        entities = [
            entity
            for entity in self._snapshot.entities
            # Those that a copy is written over, which were deleted.
            if entity.namespace != self._plan.target
            or (entity.kind, entity.id) not in made
        ]
        return Index(Snapshot(entities=[*entities, *self.made.values()]))

    def _references(self, source: Entity) -> Iterator[Tuple[Use, Reference]]:
        """Every use of something copied, and what the copy has in its place.

        Read again from a text that was changed, so that a mistake in changing it
        is found here.
        """
        documents: Dict[str, List[Use]] = defaultdict(list)
        for use in self._uses[source]:
            documents[use.location.document].append(use)
        for document, uses in documents.items():
            text = self._texts.get((source, document))
            if text is None or text == self._snapshot.texts[(source, document)]:
                yield from ((use, use.reference) for use in uses)
                continue
            read = extract(
                Document(source, document, text, _FORMATS[source.kind]), self._tools
            )
            named = [use for use in uses if use.reference.kind is not None]
            references = [
                by_current_name(reference, self._snapshot)
                for reference in read.references
                if reference.kind is not None
            ]
            yield from zip(named, references, strict=True)
            # Ids in free text. The id of a namespace may have been one of them.
            yield from (
                (use, use.reference) for use in uses if use.reference.kind is None
            )

    def check_uses(self) -> None:
        findings = Findings()
        for source in self.made:
            for use, reference in self._references(source):
                self._check_use(use, reference, findings)
        # These stay as they are, and may go on using something elsewhere.
        for source in self._plan.in_place:
            for use in self._uses[source]:
                found = self._after.find(use.reference, self._plan.target)
                if found is not None and self._counts(use) and self._is_out(found):
                    findings.add(
                        self._plan.warn,
                        'broken_already',
                        f"{label(source)} in '{self._plan.target}' goes on using "
                        f"{label(found)} in '{found.namespace}'. That is not "
                        'allowed today either.',
                        use,
                        found,
                    )
        findings.report()

    def _check_use(self, use: Use, reference: Reference, findings: Findings) -> None:
        plan, source = self._plan, use.source
        copy = f"the copy of {label(source)} in '{plan.target}'"
        kind = (reference.kind or '').replace('_', ' ')
        if reference.key is None:
            snapshot = self._snapshot
            whose = snapshot.aliases.get(reference.namespace, reference.namespace)
            if (
                whose in snapshot.namespaces
                and whose != plan.target
                and self._counts(use)
            ):
                self._cannot_rewrite(use, f"a {kind} of '{whose}'", whose, findings)
                return
            findings.add(
                plan.warn,
                'filled_in_at_run_time',
                f'Which {kind} {label(source)} uses is only known when it runs.',
                use,
                reference.kind,
            )
            return
        used = self._before.find(use.reference, source.namespace)
        worked = used is not None and not used.deleted
        found = self._after.find(reference, plan.target)
        is_missing = found is None or found.deleted
        if is_missing:
            if not worked:
                # An unknown id in free text is not a reference to anything.
                if reference.kind is not None and self._before.was_read(reference.kind):
                    findings.add(
                        plan.warn,
                        'broken_already',
                        f"{label(source)} uses {kind} '{reference.key}', which does "
                        'not exist.',
                        use,
                        reference.key,
                    )
                return
            found = used

        if found not in self.made.values():
            plan.connected.add(found)
        uses = f"{copy} would use {label(found)} in '{found.namespace}'"
        if is_missing:
            # Only its own namespace has one, or the target's was deleted.
            uses = f'{copy} would not find {label(found)}'
        elif not self._is_out(found):
            version = reference.version
            if found != self.made.get(used) and self._counts(use):
                if not self._before.has_version(found, version):
                    findings.add(
                        plan.block,
                        'would_break',
                        f'{uses}, which has no version {version}.',
                        use,
                        found,
                    )
                    return
            if worked and found not in (used, self.made.get(used)):
                findings.add(
                    plan.warn,
                    'uses_another_copy',
                    f"{uses}, and not the one in '{used.namespace}'.",
                    use,
                    found,
                )
            return
        if found.kind not in COPYABLE_KINDS:
            findings.add(
                plan.warn,
                'not_copied',
                f'{uses}. {NOT_COPYABLE[found.kind]}',
                use,
                found,
            )
        elif reference.kind is None and not names_by_id(use):
            findings.add(
                plan.warn,
                'mentioned_in_text',
                f'{uses}, if the id in its text is used as one.',
                use,
                found,
            )
        elif not self._counts(use):
            findings.add(
                plan.warn,
                'old_version_breaks',
                f'An old version of {uses}. Runs that ask for that version will fail.',
                use,
                found,
            )
        elif self._twin(found) is not None:
            self._cannot_rewrite(use, label(found), found, findings)
        else:
            findings.add(plan.block, 'would_break', f'{uses}. Copy it too.', use, found)

    def _cannot_rewrite(
        self, use: Use, named: str, target: Any, findings: Findings
    ) -> None:
        reason = self._reasons.get(
            (use.source, use.location.document), 'it is not written out there'
        )
        findings.add(
            self._plan.block,
            'cannot_rewrite',
            f'{label(use.source)} names {named} with its namespace, and that cannot be '
            f'changed in the copy: {reason}. Change how it is written in the original '
            'first.',
            use,
            target,
        )

    def check_who_uses_them(self) -> None:
        """What is in the target already, and finds a copy where it found another."""
        plan, findings, copies = self._plan, Findings(), {*self.made.values()}
        for source in self._snapshot.entities:
            if source.namespace != plan.target:
                continue
            for use in self._uses[source]:
                found = self._after.find(use.reference, plan.target)
                if found not in copies:
                    continue
                if found.kind == SECRET:
                    plan.using_secrets.add(source)
                used = self._before.find(use.reference, plan.target)
                if used is None or used.deleted or source in plan.in_place:
                    continue
                findings.add(
                    plan.warn,
                    'uses_another_copy',
                    f"{label(source)} in '{plan.target}' would use the copy of "
                    f"{label(found)}, and no longer the one in '{used.namespace}'.",
                    use,
                    used,
                )
        findings.report()

    def say_what_is_not_copied(self) -> None:
        plan, findings = self._plan, Findings()
        for use in self._snapshot.uses:
            if use.source.kind not in (TRIGGER, SCHEDULED_JOB):
                continue
            used = self._before.find(use.reference, use.source.namespace)
            if used in self.made:
                findings.add(
                    plan.warn,
                    'not_copied',
                    f'{label(use.source)}, which uses {label(used)}: '
                    f'{NOT_COPYABLE[use.source.kind]}',
                    use,
                    used,
                )
        findings.report()
        for entity in self.made:
            if entity.kind == VOICE_AGENT:
                plan.warn(
                    'not_copied',
                    f'The inbound numbers of {label(entity)} are not copied: a number '
                    'reaches one voice agent only. Give the copy its own.',
                    source=describe(entity),
                )
            elif entity.kind == DATASOURCE:
                plan.warn(
                    'same_data',
                    f'The copy of {label(entity)} opens the same data: what is '
                    'changed through one is changed for both.',
                    source=describe(entity),
                )
        places = {e.namespace for e in self.made if e.kind == VOICE_TOOL}
        if places:
            names = ' or '.join(f"'{name}'" for name in sorted(places))
            plan.warn(
                'unseen_callers',
                'What a voice tool calls by its address in floware is not followed. '
                'Look for /v1/api-services/ in it, and copy that service too. Look '
                f'for {names} in it as well: the copy would go on using that '
                'namespace.',
            )
