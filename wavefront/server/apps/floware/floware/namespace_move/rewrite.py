"""Change the namespace in the names that YAML holds, and nothing else in it.

It is replaced where it stands in the text, so that quotes, comments and layout
stay. Agents and workflows are `namespace/name` in a workflow. Its fields are those
of flo_ai's models/arium.py. The namespace of a configuration stands alone, in the
YAML of agents and workflows and in the code of functions.
"""

from __future__ import annotations

from functools import partial
from typing import Callable, Dict, Iterator, Mapping, Optional, Tuple

import yaml

from agents_module.utils.entity_model import AGENT, WORKFLOW
from agents_module.utils.entity_references import (
    FETCH_CONFIGURATION,
    plain,
    written_namespaces,
)
from agents_module.utils.workflow_reference_utils import _is_subworkflow_reference

_MERGE = 'tag:yaml.org,2002:merge'
_NULL = 'tag:yaml.org,2002:null'
_TEXT = 'tag:yaml.org,2002:str'

# What a router says about an agent, by where its name stands.
_ROUTER_KEYS = ('routing_options', 'task_categories', 'routing_logic', 'agents')
_ROUTER_SETTINGS = ('planner_agent', 'executor_agent', 'reviewer_agent')

# Old to new `namespace/name`, for each kind.
Names = Mapping[str, Mapping[str, str]]
# The new namespace of a configuration, by its old one and the key. The key is None
# if it is only known when it runs.
Settings = Mapping[Tuple[str, Optional[str]], str]

# What to replace, its new value, and how the text of it is changed.
_Edit = Tuple[yaml.ScalarNode, str, Callable[[str], str]]


class CannotRewrite(Exception):
    """The text was not changed. Says why, without quoting any of it."""


def rewrite_names(text: str, names: Names, settings: Settings = {}) -> str:
    """``text`` with the agents and workflows in ``names`` called by their new name,
    and configurations read from the namespace that ``settings`` says.

    Raises:
        CannotRewrite: If that would change anything else, or can't be done
    """
    try:
        document = _compose(text)
        # An alias is the same node again.
        replaced: Dict[int, _Edit] = {
            edit[0].start_mark.index: edit for edit in _edits(document, names, settings)
        }

        rewritten = text
        for start in sorted(replaced, reverse=True):
            node, _, change = replaced[start]
            end = node.end_mark.index
            rewritten = rewritten[:start] + change(text[start:end]) + rewritten[end:]

        expected = {start: new for start, (_, new, _) in replaced.items()}
        _check_same(document, _compose(rewritten), expected)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise CannotRewrite(type(exc).__name__) from None
    return rewritten


def _compose(text: str) -> Optional[yaml.Node]:
    return yaml.compose(text, Loader=yaml.SafeLoader)


def _edits(
    document: Optional[yaml.Node], names: Names, settings: Settings
) -> Iterator[_Edit]:
    for kind, node in _document_names(document):
        new = _new_name(node, names.get(kind, {}))
        if new is not None:
            yield node, new, partial(_replace_once, node.value, new)
    if not settings:
        return
    for node, key in _configurations(document):
        new = settings.get((node.value, key))
        if new is not None:
            yield node, new, partial(_replace_once, node.value, new)
    for code in _code(document):
        # The same change to the text as it stands in the YAML, and to what it says.
        change = partial(_new_namespaces, settings)
        yield code, change(code.value), change


def _new_namespaces(settings: Settings, code: str) -> str:
    for start, end, namespace, key in reversed([*written_namespaces(code)]):
        new = settings.get((namespace, key), namespace)
        code = code[:start] + new + code[end:]
    return code


def _new_name(node: yaml.Node, names: Mapping[str, str]) -> Optional[str]:
    if not isinstance(node, yaml.ScalarNode):
        return None
    name = node.value.rsplit('@', 1)[0]
    return names[name] + node.value[len(name) :] if name in names else None


def _replace_once(old: str, new: str, span: str) -> str:
    """The span of a value can also hold its quotes, an anchor and a tag."""
    if span.count(old) != 1:
        raise CannotRewrite('a name is not written out')
    return span.replace(old, new)


def _check_same(
    old: Optional[yaml.Node], new: Optional[yaml.Node], expected: Mapping[int, str]
) -> None:
    """Both must hold the same, apart from the names that were to change."""
    pending, seen = [(old, new)], set()
    while pending:
        one, other = pending.pop()
        if (id(one), id(other)) in seen:
            continue
        seen.add((id(one), id(other)))
        if type(one) is not type(other) or (one and one.tag != other.tag):
            raise CannotRewrite('something else would change')
        if isinstance(one, yaml.ScalarNode):
            if other.value != expected.get(one.start_mark.index, one.value):
                raise CannotRewrite('something else would change')
        elif one is not None:
            if len(one.value) != len(other.value):
                raise CannotRewrite('something else would change')
            pairs = zip(one.value, other.value)
            if isinstance(one, yaml.MappingNode):
                if _repeated_keys(other) > _repeated_keys(one):
                    raise CannotRewrite('the new name is there already')
                for (key, value), (other_key, other_value) in pairs:
                    pending += [(key, other_key), (value, other_value)]
            else:
                pending += pairs


def _repeated_keys(node: yaml.MappingNode) -> int:
    keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
    return len(keys) - len(set(keys))


# --- Where a name can stand ---------------------------------------------------


def _document_names(document: Optional[yaml.Node]) -> Iterator[Tuple[str, yaml.Node]]:
    for field, value in _fields(document):
        if field == 'arium':
            yield from _arium_names(value)


def _arium_names(arium: yaml.Node) -> Iterator[Tuple[str, yaml.Node]]:
    for field, value in _fields(arium):
        if field in ('agents', 'function_nodes', 'iterators', 'foreach_nodes'):
            for node in _items(value):
                yield from _node_names(field, node)
        elif field == 'ariums':
            for nested in _items(value):
                yield from _nested_names(nested)
        elif field == 'routers':
            for router in _items(value):
                yield from _agents(_router_names(router))
        elif field == 'workflow':
            yield from _agents(_graph_names(value))


def _configurations(
    document: Optional[yaml.Node],
) -> Iterator[Tuple[yaml.ScalarNode, Optional[str]]]:
    """The namespace and the key of each configuration that is fetched."""
    for field, value in _fields(document):
        if field == 'agent':
            yield from _fetched_by_agent(value)
        elif field == 'arium':
            yield from _fetched_in_arium(value)


def _fetched_in_arium(
    arium: yaml.Node,
) -> Iterator[Tuple[yaml.ScalarNode, Optional[str]]]:
    for field, value in _fields(arium):
        for node in _items(value):
            if field == 'agents':
                yield from _fetched_by_agent(node)
            elif field == 'function_nodes':
                yield from _fetched(node, 'function_name')
            elif field == 'ariums':
                yield from _fetched_in_arium(node)


def _fetched_by_agent(
    agent: yaml.Node,
) -> Iterator[Tuple[yaml.ScalarNode, Optional[str]]]:
    for field, value in _fields(agent):
        if field == 'tools':
            for tool in _items(value):
                yield from _fetched(tool, 'name')


def _fetched(
    call: yaml.Node, function: str
) -> Iterator[Tuple[yaml.ScalarNode, Optional[str]]]:
    fields = dict(_fields(call))
    if _text(fields.get(function)) != FETCH_CONFIGURATION:
        return
    prefilled = dict(_fields(fields.get('prefilled_params')))
    if _text(prefilled.get('namespace')) is not None:
        yield prefilled['namespace'], _text(prefilled.get('key'))


def _text(node: Optional[yaml.Node]) -> Optional[str]:
    """A fixed text. None for a number, or what is filled in when it runs."""
    is_text = isinstance(node, yaml.ScalarNode) and node.tag == _TEXT
    return plain(node.value) if is_text else None


def _code(document: Optional[yaml.Node]) -> Iterator[yaml.ScalarNode]:
    """The code of a function."""
    for field, value in _fields(document):
        if field == 'function':
            for part, code in _fields(value):
                if part == 'code' and isinstance(code, yaml.ScalarNode):
                    yield code


def _agents(nodes: Iterator[yaml.Node]) -> Iterator[Tuple[str, yaml.Node]]:
    """The graph calls a workflow by its short name, so these are agents."""
    for node in nodes:
        yield AGENT, node


def _node_names(kind: str, node: yaml.Node) -> Iterator[Tuple[str, yaml.Node]]:
    for field, value in _fields(node):
        if field == 'input_filter':
            yield from _agents(_items(value))
        elif (kind, field) == ('agents', 'name') or field == 'execute_node':
            yield AGENT, value


def _nested_names(nested: yaml.Node) -> Iterator[Tuple[str, yaml.Node]]:
    values = {
        field: None if value.tag == _NULL else value.value
        for field, value in _fields(nested)
    }
    for field, value in _fields(nested):
        if field == 'input_filter':
            yield from _agents(_items(value))
        elif field == 'name' and isinstance(value, yaml.ScalarNode):
            if _is_subworkflow_reference(values):
                yield WORKFLOW, value
    yield from _arium_names(nested)


def _graph_names(graph: yaml.Node) -> Iterator[yaml.Node]:
    for field, value in _fields(graph):
        if field == 'start':
            yield value
        elif field == 'end':
            yield from _items(value)
        elif field == 'edges':
            for edge in _items(value):
                for end, node in _fields(edge):
                    if end == 'from':
                        yield node
                    elif end == 'to':
                        yield from _items(node)


def _router_names(router: yaml.Node) -> Iterator[yaml.Node]:
    for field, value in _fields(router):
        if field in _ROUTER_KEYS:
            yield from _key_nodes(value)
        elif field == 'routes':
            yield from (target for _, target in _fields(value))
        elif field == 'flow_pattern':
            yield from _items(value)
        elif field == 'default':
            yield value
        elif field == 'settings':
            for setting, agent in _fields(value):
                if setting in _ROUTER_SETTINGS:
                    yield agent


def _items(node: yaml.Node) -> Iterator[yaml.Node]:
    if isinstance(node, yaml.SequenceNode):
        yield from node.value


def _fields(node: Optional[yaml.Node]) -> Iterator[Tuple[str, yaml.Node]]:
    for key, value in _pairs(node):
        yield key.value, value


def _key_nodes(node: yaml.Node) -> Iterator[yaml.Node]:
    for key, _ in _pairs(node):
        yield key


def _pairs(node: Optional[yaml.Node]) -> Iterator[Tuple[yaml.ScalarNode, yaml.Node]]:
    """A mapping's entries, with those of a mapping it takes in with `<<`."""
    if not isinstance(node, yaml.MappingNode):
        return
    for key, value in node.value:
        if key.tag == _MERGE:
            for merged in _items(value) if _is_list(value) else (value,):
                yield from _pairs(merged)
        elif isinstance(key, yaml.ScalarNode):
            yield key, value


def _is_list(node: yaml.Node) -> bool:
    return isinstance(node, yaml.SequenceNode)
