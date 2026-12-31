"""Find what a stored document points at.

Two passes over each document. Known places (``model_id``, a function node's
``datasource_id``, ``namespace/agent``) say what kind of thing is meant, so a
missing target is a finding. Every other UUID in the text is only a hint: it
counts if it turns out to be the id of something.

Nothing here keeps document text. Errors carry a type and a line number, since a
YAML error message quotes the document.
"""

from __future__ import annotations

import inspect
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import yaml

from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CONFIGURATION,
    DATASOURCE,
    EMAIL_CONNECTION,
    FUNCTION,
    LLM_CONFIG,
    SECRET,
    TOOL,
    WORKFLOW,
    Entity,
    Location,
    Reference,
)
from agents_module.utils.version_reference_utils import parse_versioned_reference
from agents_module.utils.workflow_reference_utils import _is_subworkflow_reference
from api_services_module.secrets.references import SECRET_REF_PATTERN
from tools_module.registry.function_registry import build_function_registry

# How a document is read. TEXT is only searched for ids.
AGENT_YAML = 'agent'
WORKFLOW_YAML = 'workflow'
FUNCTION_YAML = 'function'
API_SERVICE_YAML = 'api_service'
JOB_PAYLOAD = 'job_payload'
TEXT = 'text'

# Tool arguments that name an entity. All are ids except the API service's.
ID_PARAMETERS = {
    'datasource_id': DATASOURCE,
    'message_processor_id': FUNCTION,
    'connection_id': EMAIL_CONNECTION,
    'api_service_id': API_SERVICE,
}
# Those that the console writes into a tool that is a function or an API service.
_RUNS_BY_ID = ('message_processor_id', 'api_service_id')
FETCH_CONFIGURATION = 'fetch_configuration'

_UUID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
UUID_PATTERN = re.compile(rf'(?<![0-9a-zA-Z]){_UUID}(?![0-9a-zA-Z])')

# Characters of a placeholder such as {{name}}, ${name} or <name>.
_PLACEHOLDER = re.compile(r'[{}<>$]')

_CODE_CALL = re.compile(
    r'\bsurfboard\s*\??\.\s*'
    r'(?:(configuration)\s*\??\.\s*get'
    r'|datasource\s*\??\.\s*(?:insert|update|delete|executeQuery))\s*\('
)
_CODE_STRING = re.compile(
    r"""\s*(?:'([^'\\\n]*)'|"([^"\\\n]*)"|`([^`\\$]*)`)\s*(?=[,)])"""
)
_CODE_NAME = re.compile(r'\s*([A-Za-z_$][\w$]*)\s*(?=[,)])')
_CODE_CONST = re.compile(
    r"""\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*"""
    r"""(?:'([^'\\\n]*)'|"([^"\\\n]*)"|`([^`\\$]*)`)\s*(?=[;,\n]|$)"""
)


@dataclass(frozen=True)
class Document:
    source: Entity
    name: str
    text: str
    format: str = TEXT
    current_version: Optional[bool] = None

    def location(self, path: str) -> Location:
        return Location(self.name, path, self.current_version)


@dataclass
class Extraction:
    references: List[Reference] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def add(
        self,
        path: str,
        kind: str,
        key: Optional[str],
        version: Optional[int] = None,
    ) -> None:
        self.references.append(Reference(path, kind, key, version))

    def add_configuration(
        self, path: str, namespace: Optional[str], key: Optional[str]
    ) -> None:
        if None in (namespace, key):
            reference = Reference(path, CONFIGURATION, None, namespace=namespace)
        else:
            reference = Reference(path, CONFIGURATION, f'{namespace}/{key}')
        self.references.append(reference)


def tool_id_parameters() -> Dict[str, Tuple[str, ...]]:
    """Each built-in tool and the arguments of it that name an entity.

    Read from the real registry, so a new tool is covered without a change here.
    The registry only binds its client argument; nothing is called.
    """
    return {
        name: tuple(p for p in inspect.signature(tool).parameters if p in ID_PARAMETERS)
        for name, tool in build_function_registry(object()).items()
    }


def extract(document: Document, tools: Mapping[str, Sequence[str]]) -> Extraction:
    """Every reference in one document.

    ``tools`` maps each built-in tool to its arguments in ``ID_PARAMETERS``.
    """
    found = Extraction()
    if document.format == API_SERVICE_YAML:
        _secrets(document.text, found)
    elif document.format == JOB_PAYLOAD:
        found.references += _job_references(json.loads(document.text))
    elif document.format != TEXT:
        parsed = _load_yaml(document.text, '', found)
        if parsed is not None:
            if document.format == AGENT_YAML:
                _agent_document(parsed, '', tools, found)
            elif document.format == WORKFLOW_YAML:
                _arium(_mapping(parsed.get('arium')), 'arium', tools, found)
                _models(parsed, '', found)
            else:
                _function_code(_mapping(parsed.get('function')).get('code'), found)

    known = {reference.key for reference in found.references}
    for path, entity_id in _ids(document.text):
        if entity_id not in known:
            found.references.append(Reference(path, None, entity_id))
    return found


def model_references(document: Any) -> List[Reference]:
    """Every LLM config that a parsed document names."""
    found = Extraction()
    _models(document, '', found)
    return found.references


def id_reference(path: str, kind: str, value: Any) -> Reference:
    """A place that must hold the id of a ``kind``, in any spelling."""
    try:
        # Routes read ids the same way, so also without hyphens.
        key = str(uuid.UUID(str(value).strip()))
    except ValueError:
        key = None
    return Reference(path, kind, key)


def _job_references(payload: Any) -> List[Reference]:
    """What a scheduled job's payload names."""
    payload = _mapping(payload)
    places: List[Tuple[str, str, Any]] = [
        ('datasource_id', DATASOURCE, payload.get('datasource_id')),
        ('email_connection_id', EMAIL_CONNECTION, payload.get('email_connection_id')),
    ]
    places += [
        (f'queries[{index}].datasource_id', DATASOURCE, query.get('datasource_id'))
        for index, query in _mappings(payload.get('queries'))
    ]
    # Each is optional somewhere: a query can use the job's datasource.
    return [id_reference(*place) for place in places if place[2]]


def _ids(text: str) -> Iterator[Tuple[str, str]]:
    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        for match in UUID_PATTERN.finditer(line):
            yield f'line {number}' if len(lines) > 1 else '', match.group().lower()


def _secrets(text: str, found: Extraction) -> None:
    for number, line in enumerate(text.splitlines(), start=1):
        for name in SECRET_REF_PATTERN.findall(line):
            found.add(f'line {number}', SECRET, name)


def _load_yaml(text: str, path: str, found: Extraction) -> Optional[Dict[str, Any]]:
    where = f' at {path}' if path else ''
    try:
        parsed = yaml.safe_load(text)
    # safe_load also raises ValueError, for example on an impossible date.
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        mark = getattr(exc, 'problem_mark', None)
        line = f' on line {mark.line + 1}' if mark is not None else ''
        found.errors.append(f'{type(exc).__name__}{line}{where}')
        return None
    if not isinstance(parsed, dict):
        found.errors.append(f'not a YAML mapping{where}')
        return None
    return parsed


def _mapping(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _mappings(value: Any) -> Iterator[Tuple[int, Dict[str, Any]]]:
    if isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, dict):
                yield index, item


def plain(value: Any) -> Optional[str]:
    """The value if it is fixed text, None if it is filled in at run time."""
    if not isinstance(value, str) or not value or _PLACEHOLDER.search(value):
        return None
    return value


def _arium(
    config: Dict[str, Any],
    path: str,
    tools: Mapping[str, Sequence[str]],
    found: Extraction,
) -> None:
    # No recursion, and each arium once: YAML aliases can repeat one without end,
    # contain it in itself or nest it very deep.
    stack = [(config, path)]
    walked = set()
    while stack:
        current, current_path = stack.pop()
        name = current.get('name')
        # The config passed in is the root, never a reference.
        if (
            current_path != path
            and isinstance(name, str)
            and _is_subworkflow_reference(current)
        ):
            _named(WORKFLOW, name, f'{current_path}.name', found)
            continue
        if id(current) in walked:
            continue
        walked.add(id(current))

        for index, agent in _mappings(current.get('agents')):
            agent_path = f'{current_path}.agents[{index}]'
            name = agent.get('name')
            if isinstance(name, str) and '/' in name:
                _named(AGENT, name, f'{agent_path}.name', found)
            if isinstance(agent.get('yaml_config'), str):
                embedded_path = f'{agent_path}.yaml_config'
                embedded = _load_yaml(agent['yaml_config'], embedded_path, found)
                if embedded is not None:
                    _agent_document(embedded, embedded_path, tools, found)
            _agent_tools(agent, agent_path, tools, found)

        for index, node in _mappings(current.get('function_nodes')):
            _tool_call(
                node.get('function_name'),
                node.get('prefilled_params'),
                f'{current_path}.function_nodes[{index}]',
                tools,
                found,
            )

        nested = [
            (item, f'{current_path}.ariums[{index}]')
            for index, item in _mappings(current.get('ariums'))
        ]
        # Reversed, so that they come off the stack in document order.
        stack.extend(reversed(nested))


def _named(kind: str, reference: str, path: str, found: Extraction) -> None:
    """``namespace/name``, optionally ``@version``."""
    if plain(reference) is None:
        found.add(path, kind, None)
        return
    try:
        key, version = parse_versioned_reference(reference)
    except ValueError:
        # Not a version, so nothing by this name can exist.
        key, version = reference, None
    found.add(path, kind, key, version)


def _agent_document(
    document: Dict[str, Any],
    path: str,
    tools: Mapping[str, Sequence[str]],
    found: Extraction,
) -> None:
    prefix = f'{path}.agent' if path else 'agent'
    _agent_tools(_mapping(document.get('agent')), prefix, tools, found)
    _models(document, path, found)


def _agent_tools(
    agent: Dict[str, Any],
    path: str,
    tools: Mapping[str, Sequence[str]],
    found: Extraction,
) -> None:
    listed = agent.get('tools')
    for index, tool in enumerate(listed if isinstance(listed, list) else ()):
        tool_path = f'{path}.tools[{index}]'
        # `name` decides what runs; `name_override` is only what the model sees.
        name = tool.get('name') if isinstance(tool, dict) else tool
        if not isinstance(name, str) or not name:
            continue
        if name in tools:
            prefilled = _mapping(tool).get('prefilled_params')
            _tool_call(name, prefilled, tool_path, tools, found)
        else:
            found.add(f'{tool_path}.name', TOOL, name)
            # What has an id runs by that. Any other argument is the tool's own.
            values = _mapping(_mapping(tool).get('prefilled_params'))
            given = [parameter for parameter in _RUNS_BY_ID if parameter in values]
            _arguments(values, given, f'{tool_path}.prefilled_params', found)


def _tool_call(
    name: Any,
    prefilled: Any,
    path: str,
    tools: Mapping[str, Sequence[str]],
    found: Extraction,
) -> None:
    """A built-in tool. An argument that is not prefilled comes from the run."""
    if not isinstance(name, str):
        return
    values = _mapping(prefilled)
    prefix = f'{path}.prefilled_params'
    if name == FETCH_CONFIGURATION:
        namespace, key = plain(values.get('namespace')), plain(values.get('key'))
        found.add_configuration(prefix, namespace, key)
        return
    _arguments(values, tools.get(name, ()), prefix, found)


def _arguments(
    values: Dict[str, Any], parameters: Sequence[str], prefix: str, found: Extraction
) -> None:
    for parameter in parameters:
        kind = ID_PARAMETERS[parameter]
        value = values.get(parameter)
        if kind == API_SERVICE:
            found.add(f'{prefix}.{parameter}', kind, plain(value))
        else:
            found.references.append(id_reference(f'{prefix}.{parameter}', kind, value))


def _models(value: Any, path: str, found: Extraction) -> None:
    """Every ``provider: rootflo`` block, whose ``model_id`` is an LLM config."""
    # No recursion, and each container once: YAML aliases can repeat one without
    # end, contain it in itself or nest it very deep.
    stack = [(value, path)]
    walked = set()
    while stack:
        value, path = stack.pop()
        if not isinstance(value, (dict, list)) or id(value) in walked:
            continue
        walked.add(id(value))
        if isinstance(value, dict):
            if value.get('provider') == 'rootflo':
                where = f'{path}.model_id' if path else 'model_id'
                found.references.append(
                    id_reference(where, LLM_CONFIG, value.get('model_id'))
                )
            children = [
                (item, f'{path}.{key}' if path else str(key))
                for key, item in value.items()
                if isinstance(item, (dict, list))
            ]
        else:
            children = [
                (item, f'{path}[{index}]')
                for index, item in enumerate(value)
                if isinstance(item, (dict, list))
            ]
        # Reversed, so that they come off the stack in document order.
        stack.extend(reversed(children))


def _function_code(code: Any, found: Extraction) -> None:
    """Calls a function makes through surfboard."""
    if not isinstance(code, str):
        return
    constants = _constants(code)
    for call in _CODE_CALL.finditer(code):
        path = f'function.code line {code.count(chr(10), 0, call.start()) + 1}'
        first, end = _argument(code, call.end(), constants)
        if not call.group(1):
            found.references.append(id_reference(path, DATASOURCE, first))
            continue
        # end is None when the first argument could not be read
        second = None
        if end is not None and code[end : end + 1] == ',':
            second, _ = _argument(code, end + 1, constants)
        found.add_configuration(path, first, second)


def written_namespaces(code: str) -> Iterator[Tuple[int, int, str, Optional[str]]]:
    """Every call for a configuration with the namespace written right in it: where
    that starts and ends, the namespace, and the key if it is known."""
    constants = _constants(code)
    for call in _CODE_CALL.finditer(code):
        namespace = _CODE_STRING.match(code, call.end()) if call.group(1) else None
        if namespace is None:
            continue
        key = None
        if code[namespace.end() : namespace.end() + 1] == ',':
            key, _ = _argument(code, namespace.end() + 1, constants)
        start, end = namespace.span(namespace.lastindex)
        yield start, end, code[start:end], key


def _constants(code: str) -> Dict[str, Optional[str]]:
    """``const NAME = 'text'``; None for a name that is declared twice."""
    constants: Dict[str, Optional[str]] = {}
    for match in _CODE_CONST.finditer(code):
        name = match.group(1)
        constants[name] = None if name in constants else _quoted(match, 2)
    return constants


def _argument(
    code: str, start: int, constants: Mapping[str, Optional[str]]
) -> Tuple[Optional[str], Optional[int]]:
    """The text of the argument at ``start``, and where it ends."""
    match = _CODE_STRING.match(code, start)
    if match:
        return _quoted(match, 1), match.end()
    match = _CODE_NAME.match(code, start)
    if match:
        return constants.get(match.group(1)), match.end()
    return None, None


def _quoted(match: re.Match, first_group: int) -> str:
    groups = match.groups()[first_group - 1 : first_group + 2]
    return next(group for group in groups if group is not None)
