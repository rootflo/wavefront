"""
Recursive resolution of agent and subworkflow references inside an arium config.

A workflow YAML can reference other agents (via ``arium.agents[].name`` containing
a ``/``) and other workflows (via ``arium.ariums[].name`` containing a ``/`` with no
inline body). Historically these were only resolved at the top level of the arium.
These helpers resolve them at **every** nesting depth, so a reference that lives
inside a nested inline arium (e.g. the sub-workflow executed by a ForEach node) is
resolved too.

Both WorkflowCrudService (validation) and WorkflowInferenceService (runtime) use
these, passing their own YAML-fetch callable.
"""

from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import yaml

from agents_module.utils.version_reference_utils import parse_versioned_reference


# Keys whose presence on an ``ariums[]`` entry means it is an inline definition
# rather than a bare ``namespace/name`` reference. Mirrors the historical check.
_INLINE_ARIUM_KEYS = ('agents', 'workflow', 'function_nodes', 'yaml_file')


# Keys an inline ``agents[]`` entry carries for the arium itself, which an agent YAML
# document has no place for. Stripped before handing the entry to the agent builder.
ARIUM_ONLY_AGENT_KEYS = frozenset({'yaml_config', 'yaml_file', 'input_filter'})


def _is_subworkflow_reference(arium_def: dict) -> bool:
    """A subworkflow reference is a namespaced name with no inline body."""
    name = arium_def.get('name', '')
    if '/' not in name:
        return False
    return all(arium_def.get(key) is None for key in _INLINE_ARIUM_KEYS)


async def inline_subworkflow_references(
    arium_config: dict,
    fetch_workflow_yaml: Callable[..., Awaitable[str]],
    _chain: tuple = (),
    origins: Optional[Dict[int, str]] = None,
) -> dict:
    """
    Return a copy of ``arium_config`` with every subworkflow reference (at any
    nesting depth) replaced by the referenced workflow's inline arium config.

    For each reference the referenced workflow's own references are inlined first
    (depth-first), so chains of references resolve fully. ``inherit_variables`` and
    ``input_filter`` from the reference site are preserved, and the node is renamed
    to its local name (last path segment, without ``@version``) to match how the
    parent workflow's edges address it.

    Args:
        arium_config: The value of the top-level ``arium:`` key (a dict).
        fetch_workflow_yaml: async ``(workflow_name, namespace, version) -> yaml_str``
            returning the referenced workflow's raw YAML.
        _chain: internal - the chain of references currently being resolved, used
            to detect cycles.
        origins: filled with the namespace that each spliced agent definition and
            router model was written in, by its ``id()``.

    Raises:
        ValueError: If a cyclic subworkflow reference is detected.
    """
    ariums = arium_config.get('ariums')
    if not ariums:
        return arium_config

    updated_ariums = []
    for arium_def in ariums:
        if _is_subworkflow_reference(arium_def):
            ref_name = arium_def.get('name', '')
            if ref_name in _chain:
                cycle = ' -> '.join(_chain + (ref_name,))
                raise ValueError(f'Cyclic subworkflow reference detected: {cycle}')

            namespace, rest = ref_name.split('/', 1)
            workflow_name, version = parse_versioned_reference(rest)

            sub_yaml = await fetch_workflow_yaml(workflow_name, namespace, version)
            sub_arium = (yaml.safe_load(sub_yaml) or {}).get('arium', {}) or {}

            # Resolve references inside the referenced workflow before splicing.
            sub_arium = await inline_subworkflow_references(
                sub_arium, fetch_workflow_yaml, _chain + (ref_name,), origins
            )
            if origins is not None:
                _note_origin(sub_arium, namespace, origins)

            inline_config = dict(sub_arium)

            # Preserve reference-site overrides.
            if 'inherit_variables' in arium_def:
                inline_config['inherit_variables'] = arium_def['inherit_variables']
            if 'input_filter' in arium_def:
                inline_config['input_filter'] = arium_def['input_filter']

            # Rename to the local name (parent edges address it that way).
            local_name, _ = parse_versioned_reference(ref_name.split('/')[-1])
            inline_config['name'] = local_name

            updated_ariums.append(inline_config)
        else:
            # Inline (nested) arium definition - recurse into its own ariums.
            updated_ariums.append(
                await inline_subworkflow_references(
                    dict(arium_def), fetch_workflow_yaml, _chain, origins
                )
            )

    result = dict(arium_config)
    result['ariums'] = updated_ariums
    return result


def _note_origin(config: dict, namespace: str, origins: Dict[int, str]) -> None:
    """Those from a subworkflow further down are noted already, and keep theirs."""
    for agent_def in config.get('agents', []) or []:
        origins.setdefault(id(agent_def), namespace)
    for router in config.get('routers', []) or []:
        if router.get('model'):
            origins.setdefault(id(router['model']), namespace)
    for nested in config.get('ariums', []) or []:
        _note_origin(nested, namespace, origins)


def extract_agent_references(arium_config: dict) -> List[str]:
    """
    Return the ordered, de-duplicated list of agent references (``namespace/name``,
    optionally ``@version``) found at any nesting depth in ``arium_config``.

    Walks ``arium.agents`` plus every nested ``arium.ariums[].agents`` recursively.
    Intended to run *after* :func:`inline_subworkflow_references`, so nested agent
    references brought in by inlined subworkflows are picked up too.
    """
    references: List[str] = []
    seen = set()

    def _walk(config: dict) -> None:
        for agent_def in config.get('agents', []) or []:
            name = agent_def.get('name', '')
            if '/' in name and name not in seen:
                seen.add(name)
                references.append(name)
        for nested in config.get('ariums', []) or []:
            _walk(nested)

    _walk(arium_config)
    return references


def extract_inline_agent_definitions(arium_config: dict) -> List[Tuple[str, dict]]:
    """
    Return the ordered, de-duplicated ``(name, agent_def)`` pairs for agents defined
    *inline* in the arium config, at any nesting depth.

    An inline agent carries its own configuration in the workflow YAML instead of
    pointing at a stored agent, so it has a bare ``name`` (no ``/``) plus either a
    ``job``/``prompt`` or a ``yaml_config``/``yaml_file``. Left alone, AriumBuilder
    builds these itself and cannot resolve a ``provider: rootflo`` ``model_id``
    against the database, so the LlmInferenceConfig's parameters are dropped.
    Callers build them through AgentInferenceService instead and pass the result to
    AriumBuilder, which prefers a supplied agent over constructing its own.

    Entries whose name contains ``/`` are references and belong to
    :func:`extract_agent_references`; entries with only a name refer to an agent the
    caller has already built, so both are skipped here.
    """
    definitions: List[Tuple[str, dict]] = []
    seen = set()

    def _walk(config: dict) -> None:
        for agent_def in config.get('agents', []) or []:
            name = agent_def.get('name', '')
            if not name or '/' in name or name in seen:
                continue
            is_inline = any(
                agent_def.get(key) is not None
                for key in ('job', 'prompt', 'yaml_config', 'yaml_file')
            )
            if is_inline:
                seen.add(name)
                definitions.append((name, agent_def))
        for nested in config.get('ariums', []) or []:
            _walk(nested)

    _walk(arium_config)
    return definitions


def extract_rootflo_router_models(arium_config: dict) -> List[Dict[str, Any]]:
    """
    Return the ``model`` block of every router, at any nesting depth, that names a
    stored LLM config (``provider: rootflo``).

    Intended to run *after* :func:`inline_subworkflow_references`, like
    :func:`extract_agent_references`.
    """
    models: List[Dict[str, Any]] = []

    def _walk(config: dict) -> None:
        for router in config.get('routers', []) or []:
            model = router.get('model') or {}
            if model.get('provider') == 'rootflo':
                models.append(model)
        for nested in config.get('ariums', []) or []:
            _walk(nested)

    _walk(arium_config)
    return models
