"""The pieces the namespace audit passes between its steps."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from operator import attrgetter
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

AGENT = 'agent'
WORKFLOW = 'workflow'
CHATBOT = 'chatbot'
CONFIGURATION = 'configuration'
TRIGGER = 'trigger'
DATASOURCE = 'datasource'
KNOWLEDGE_BASE = 'knowledge_base'
IMAGE_KNOWLEDGE_BASE = 'image_knowledge_base'
LLM_CONFIG = 'llm_config'
VOICE_AGENT = 'voice_agent'
VOICE_TOOL = 'voice_tool'
TTS_CONFIG = 'tts_config'
STT_CONFIG = 'stt_config'
TELEPHONY_CONFIG = 'telephony_config'
FUNCTION = 'function'
API_SERVICE = 'api_service'
SECRET = 'secret'
EMAIL_CONNECTION = 'email_connection'
OAUTH_APP = 'oauth_app'
SCHEDULED_JOB = 'scheduled_job'

# Not an entity: an agent's tool name, which is a function or an API of an API
# service. Which one is only known once every entity is loaded.
TOOL = 'tool'


@dataclass(frozen=True)
class Entity:
    kind: str
    id: str
    name: str
    namespace: str = ''
    deleted: bool = False
    # False for a copy, which has the same id in another namespace.
    is_original: bool = True
    # When its row last changed, if that is known.
    updated_at: Any = field(default=None, compare=False, repr=False)


def meant(
    copies: Iterable[Entity],
    seen_from: str,
    where: Callable[[Entity], str] = attrgetter('namespace'),
) -> Optional[Entity]:
    """The one that an id or a name leads to for something in ``seen_from``, as
    ``db_repo_module.copies.choose`` has it. ``where`` says where each of them is."""
    original = None
    for entity in copies:
        if where(entity) == seen_from:
            return entity
        # Several can have a name. The oldest comes first.
        if entity.is_original and original is None:
            original = entity
    return original


@dataclass(frozen=True)
class Location:
    """Where a reference was found. Never holds any of the text around it."""

    document: str
    path: str = ''
    # None where there are no versions.
    current_version: Optional[bool] = None


def version_name(version: int) -> str:
    """What the document of one version of an agent or workflow is called."""
    return f'version {version}'


@dataclass(frozen=True)
class Reference:
    """Something a document points at.

    ``kind`` is None for an id found by searching text, where only a match with
    a known entity means anything. ``key`` is None when the value depends on
    run-time data. Otherwise ``key`` is an id, or for things addressed by name
    ``namespace/name`` or the name.
    """

    path: str
    kind: Optional[str]
    key: Optional[str]
    version: Optional[int] = None
    # Of a configuration without a ``key``, if at least this is known.
    namespace: Optional[str] = None


@dataclass(frozen=True)
class Use:
    source: Entity
    location: Location
    reference: Reference


@dataclass(frozen=True)
class Unread:
    source: str
    reason: str
    # Whose file it is, if it is one, and what a Location calls it.
    owner: Optional[Entity] = field(default=None, compare=False)
    document: str = field(default='', compare=False)


@dataclass
class Snapshot:
    """Everything read from one deployment. Namespaces are called by their name,
    also where something was found that calls one by an old name or its id."""

    namespaces: List[str] = field(default_factory=list)
    # The id of each. Those that are missing here are their own id.
    namespace_ids: Dict[str, str] = field(default_factory=dict)
    # What else leads to a namespace, an old name or its id, and its name now.
    aliases: Dict[str, str] = field(default_factory=dict)
    # The oldest first.
    entities: List[Entity] = field(default_factory=list)
    # The same by kind and id, with one in each namespace that has it.
    copies: Dict[Tuple[str, str], List[Entity]] = field(
        default_factory=lambda: defaultdict(list)
    )
    # Versions that can still be run, for agents and workflows.
    live_versions: Dict[Entity, Set[int]] = field(default_factory=dict)
    # By the trigger's id, the kind and id of what it starts.
    trigger_targets: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    uses: List[Use] = field(default_factory=list)
    # Those of ``uses`` that were found in rows, not in files.
    row_uses: List[Use] = field(default_factory=list)
    # The tools that each voice agent has, by id, and when that last changed.
    tool_links: Dict[Entity, Dict[str, Any]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    # The YAML of agents, workflows, functions and API services, by whose it is and
    # what it is called in a Location, and where it is stored. Only to move or copy
    # them: no finding may hold any of it.
    texts: Dict[Tuple[Entity, str], str] = field(default_factory=dict, repr=False)
    paths: Dict[Tuple[Entity, str], str] = field(default_factory=dict)
    # Datasources over the bucket that holds every namespace's own files.
    on_own_bucket: List[Entity] = field(default_factory=list)
    unread: List[Unread] = field(default_factory=list)
    # Those of ``unread`` that were rows, not files.
    failed_queries: List[Unread] = field(default_factory=list)
    # A missing row of these kinds proves nothing: their table was not read.
    unread_kinds: Set[str] = field(default_factory=set)

    def add_entity(self, entity: Entity) -> None:
        self.entities.append(entity)
        self.copies[(entity.kind, entity.id)].append(entity)

    def started_by(self, trigger: Entity) -> Optional[Entity]:
        """The agent or workflow of a trigger, if it is known."""
        target = self.trigger_targets.get(trigger.id)
        if target is None:
            return None
        return meant(self.copies.get(target, ()), trigger.namespace)
