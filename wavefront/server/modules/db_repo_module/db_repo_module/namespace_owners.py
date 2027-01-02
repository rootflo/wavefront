"""Which namespace something belongs to, found by the way others name it.

Namespaces are answered by their id.

Nothing here checks a caller, and the queries are filtered like any others. So
look up under ``system_scope``, and never pass on who owns a thing.
"""

import re
import uuid
from collections import defaultdict
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models.api_services import ApiServices
from .models.async_agentic_execution import AsyncAgenticExecution
from .models.datasource import Datasource
from .models.dynamic_query_yaml import DynamicQueryYaml
from .models.email_connection import EmailConnection
from .models.knowledge_bases import KnowledgeBase
from .models.llm_inference_config import LlmInferenceConfig
from .models.message_processors import MessageProcessors
from .models.stt_config import SttConfig
from .models.telephony_config import TelephonyConfig
from .models.tts_config import TtsConfig
from .models.voice_agent import VoiceAgent
from .models.voice_agent_tool import VoiceAgentTool
from .namespace_names import find_namespace_ids

# A kind and what names one of that kind.
Reference = tuple[str, str]

RUN = 'execution'

# Named by id. The kinds are those of agents_module.utils.entity_model.
_BY_ID: dict[str, Any] = {
    'api_service': ApiServices,
    'datasource': Datasource,
    'email_connection': EmailConnection,
    'function': MessageProcessors,
    'knowledge_base': KnowledgeBase,
    'llm_config': LlmInferenceConfig,
    'stt_config': SttConfig,
    'telephony_config': TelephonyConfig,
    'tts_config': TtsConfig,
    'voice_agent': VoiceAgent,
    'voice_tool': VoiceAgentTool,
    RUN: AsyncAgenticExecution,
}

# Named as `namespace/name`, so the name says it.
_BY_QUALIFIED_NAME = frozenset({'agent', 'workflow', 'configuration'})

# An agent's tool: a function's name, or `<service>_<api>`.
_TOOL = 'tool'

FUNCTION_FILES = 'message_processors/v1/'
# In front of the path of a copy's files. See ``copies.file_path``.
_OF_A_COPY = re.compile(r'namespaces/([^/]+)/(.+)')

# Every namespace that has it: a copy has the same id.
Owners = frozenset[str]


async def find_owners(
    session_factory: async_sessionmaker[AsyncSession], references: Iterable[Reference]
) -> dict[Reference, Owners]:
    """The namespaces of each reference. Leaves out what does not exist."""
    named: dict[Reference, str] = {}
    keys_of: dict[str, set[str]] = defaultdict(set)
    for kind, key in references:
        if kind in _BY_QUALIFIED_NAME:
            named[(kind, key)] = key.partition('/')[0]
        else:
            keys_of[kind].add(key)
    if not named and not keys_of:
        return {}

    async with session_factory() as session:
        namespace_ids = await find_namespace_ids(session, named.values())
        owners = {
            reference: frozenset({namespace_ids[name]})
            for reference, name in named.items()
        }
        for kind, keys in keys_of.items():
            found = (
                await _tools(session, keys)
                if kind == _TOOL
                else await _by_id(session, _BY_ID[kind], keys)
            )
            owners.update({(kind, key): owner for key, owner in found.items()})
    return owners


async def _by_id(
    session: AsyncSession, model: Any, keys: set[str]
) -> dict[str, Owners]:
    ids: dict[str, Any] = {}
    for key in keys:
        try:
            ids[key] = key if model is ApiServices else uuid.UUID(key)
        except ValueError:
            pass  # no such row
    if not ids:
        return {}
    query = select(model.id, model.namespace_id).where(model.id.in_(ids.values()))
    if hasattr(model, 'is_deleted'):
        query = query.where(model.is_deleted.is_(False))
    owners = _grouped(await session.execute(query))
    return {key: owners[id] for key, id in ids.items() if id in owners}


def _grouped(rows: Iterable[Any]) -> dict[Any, Owners]:
    found: dict[Any, set[str]] = defaultdict(set)
    for key, namespace_id in rows:
        # A run from before runs recorded a namespace has none.
        if namespace_id is not None:
            found[key].add(namespace_id)
    return {key: frozenset(namespaces) for key, namespaces in found.items()}


async def _tools(session: AsyncSession, names: set[str]) -> dict[str, Owners]:
    """What AgentInferenceService can find: a function, or a service."""
    rows = await session.execute(
        select(MessageProcessors.name, MessageProcessors.namespace_id).where(
            MessageProcessors.name.in_(names)
        )
    )
    functions = _grouped(rows)
    service_of = {name: name.partition('_')[0] for name in names if '_' in name}
    services = await _by_id(session, ApiServices, set(service_of.values()))
    owners = {
        name: functions.get(name, frozenset())
        | services.get(service_of.get(name), frozenset())
        for name in names
    }
    return {name: found for name, found in owners.items() if found}


async def find_file_owner(
    session_factory: async_sessionmaker[AsyncSession], path: str
) -> Optional[str]:
    """The namespace that a file in the application bucket belongs to.

    None for a path that nothing here writes. A new place to write files needs a
    line here before a namespace can link to them.
    """
    if path.startswith('dynamic_query/v1/'):
        # Old uploads carry no datasource id, so the row that records this path
        # says whose it is. Two rows of different namespaces: nobody's.
        async with session_factory() as session:
            owners = await session.scalars(
                select(DynamicQueryYaml.namespace_id)
                .where(DynamicQueryYaml.file_path == path)
                .distinct()
            )
            found = owners.all()
        return found[0] if len(found) == 1 else None

    if path.startswith(FUNCTION_FILES):
        # A copy of a function has its id, and a file of its own.
        async with session_factory() as session:
            return await session.scalar(
                select(MessageProcessors.namespace_id).where(
                    MessageProcessors.source == path.removeprefix(FUNCTION_FILES)
                )
            )

    copy = _OF_A_COPY.fullmatch(path)
    reference = _named_by_path(copy[2] if copy else path)
    if reference is None:
        return None
    kind, key = reference
    if kind not in _BY_ID or kind == RUN:
        owners = await find_owners(session_factory, [reference])
        # Never under a copy's folder: these have their namespace in their path,
        # or an id of their own.
        return None if copy else next(iter(owners.get(reference, ())), None)
    async with session_factory() as session:
        return await _original_or_copy(session, _BY_ID[kind], key, copy and copy[1])


async def _original_or_copy(
    session: AsyncSession, model: Any, key: str, copy_in: Optional[str]
) -> Optional[str]:
    """The namespace of the original, or ``copy_in`` if there is a copy there."""
    try:
        id = key if model is ApiServices else uuid.UUID(key)
    except ValueError:
        return None
    query = select(model.namespace_id).where(model.id == id)
    if copy_in:
        query = query.where(model.namespace_id == copy_in, ~model.is_original)
    else:
        query = query.where(model.is_original)
    if hasattr(model, 'is_deleted'):
        query = query.where(model.is_deleted.is_(False))
    return await session.scalar(query)


def _named_by_path(path: str) -> Optional[Reference]:
    parts = path.split('/')
    # Refused, not cleaned up: storage would read a different file from the one
    # that was checked.
    if any(part in ('', '.', '..') for part in parts):
        return None
    folder, name = parts[0], parts[-1]

    if folder in ('agents', 'workflows') and len(parts) == 4:
        # agents/{namespace}/{name}/{version}.yaml. With more parts, an old name
        # has a slash in it and nothing says whether the namespace or the agent.
        return folder[:-1], f'{parts[1]}/{parts[2]}'
    if folder == 'executions' and len(parts) >= 5:
        return RUN, parts[3]
    if folder.startswith('kb_') and len(parts) >= 2:
        return 'knowledge_base', folder.removeprefix('kb_')
    if folder == 'api_services' and len(parts) == 2 and name.endswith('.yaml'):
        return 'api_service', name.removesuffix('.yaml')
    if folder == 'voice_agents' and len(parts) == 2 and name.endswith('.mp3'):
        return 'voice_agent', name.removesuffix('.mp3')
    if parts[:2] == ['dynamic_query', 'v2'] and len(parts) >= 4:
        return 'datasource', parts[2]
    if folder == 'dynamic_query_exports' and len(parts) >= 3:
        return 'datasource', parts[1]
    return None
