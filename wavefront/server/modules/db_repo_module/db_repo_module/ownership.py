"""Which tables belong to a namespace, and how.

Every table is in exactly one group, and test_ownership fails for a new table
until it is put in one. This holds table names, not models: the models import
the mixin below, so importing them back would be circular.
"""

from dataclasses import dataclass

from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    event,
    text,
    true,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

# Where things go that name no namespace. Its id and its name.
DEFAULT_NAMESPACE = 'default'

# Belong to exactly one namespace: a required `namespace` with a foreign key.
OWNED = frozenset(
    {
        'agentic_configurations',
        'agentic_triggers',
        'agents',
        'api_services',
        'chatbots',
        'datasource',
        'email_connections',
        'guardrail_policies',
        'image_knowledge_bases',
        'knowledge_bases',
        'llm_inference_config',
        'message_processors',
        'oauth_apps',
        'scheduled_job',
        'secrets',
        'stt_configs',
        'telephony_configs',
        'tts_configs',
        'voice_agent_tools',
        'voice_agents',
        'workflows',
    }
)


# Of these, several namespaces can have the same id: a copy keeps it. ``copies``
# says which one an id means.
COPYABLE = frozenset(
    {
        'agentic_configurations',
        'agents',
        'api_services',
        'chatbots',
        'datasource',
        'knowledge_bases',
        'llm_inference_config',
        'message_processors',
        'oauth_apps',
        'secrets',
        'stt_configs',
        'telephony_configs',
        'tts_configs',
        'voice_agent_tools',
        'voice_agents',
        'workflows',
    }
)

# Of these, others give only a name: `${secrets.NAME}`, or an agent's tool. It is
# unique within a namespace.
FOUND_BY_NAME = frozenset(
    {
        'knowledge_bases',
        'message_processors',
        'oauth_apps',
        'secrets',
        'voice_agent_tools',
    }
)


@dataclass(frozen=True)
class ChildRule:
    """How a table inherits its namespace.

    ``parent`` is the foreign key column that leads to the owner. Columns in ``also``
    hold the id of something else that the caller must be able to use, in the table
    named with it. ``system_only`` rows are changed only with whole-deployment scope.
    """

    parent: str
    system_only: bool = False
    also: tuple[tuple[str, str], ...] = ()


CHILD_RULES = {
    'agent_versions': ChildRule('agent_id'),
    'agentic_trigger_events': ChildRule('trigger_id', system_only=True),
    'chat_messages': ChildRule('session_id'),
    'chat_sessions': ChildRule('chatbot_id'),
    'dynamic_query_yaml': ChildRule('datasource_id'),
    'knowledge_base_documents': ChildRule('knowledge_base_id'),
    'knowledge_base_embeddings': ChildRule('document_id'),
    'reference_image_features': ChildRule('ikb_id'),
    'scheduled_job_execution': ChildRule('scheduled_job_id', system_only=True),
    'sift_features': ChildRule('reference_image_id'),
    'voice_agent_tool_associations': ChildRule(
        'voice_agent_id', also=(('tool_id', 'voice_agent_tools'),)
    ),
    'workflow_pipeline': ChildRule('workflow_id'),
    'workflow_runs': ChildRule('workflow_pipeline_id'),
    'workflow_versions': ChildRule('workflow_id'),
}

# Belong to whatever their parent belongs to, through a foreign key.
INHERITED = frozenset(CHILD_RULES)

# Those right below something copyable. Its id alone does not say whose they are,
# so they have a `namespace` too: always their parent's, the database sees to that.
KEYED_CHILDREN = frozenset(
    {
        'agent_versions',
        'chat_sessions',
        'dynamic_query_yaml',
        'knowledge_base_documents',
        'voice_agent_tool_associations',
        'workflow_pipeline',
        'workflow_versions',
    }
)

# Say where something happened. `namespace` has no foreign key, so that history
# outlives the namespace.
RECORDS = frozenset(
    {
        'async_agentic_executions',
        'datasource_audit_logs',
        'guardrail_audit_events',
    }
)

# Belong to the deployment.
GLOBAL = frozenset(
    {
        'app_migrations',
        'auth_secrets',
        'authenticator',
        'config',
        'document',
        'model_inference',
        'namespace_old_names',
        'namespaces',
        'notification',
        'notification_user',
        'product_analytics',
        'resource',
        'role',
        'role_resource',
        'saml_config',
        'task',
        'team',
        'user',
        'user_group',
        'user_group_member',
        'user_group_role',
        'user_role',
        'user_session',
    }
)


class NamespaceOwned:
    """A model that belongs to exactly one namespace.

    The column is called `namespace` and holds the id. The attribute is
    ``namespace_id``, so that nothing takes it for the name by mistake.

    Anything created without naming one goes to `default`. Models whose callers
    always name a namespace define the column themselves, without the default.
    """

    @declared_attr
    def namespace_id(cls) -> Mapped[str]:
        return mapped_column(
            'namespace',
            ForeignKey('namespaces.id'),
            nullable=False,
            index=True,
            server_default=DEFAULT_NAMESPACE,
        )


class Copyable(NamespaceOwned):
    """One that other namespaces can have a copy of, with the same id.

    The key is the id and the namespace. ``is_original`` says which one an id means
    to someone who names no namespace. There is at most one per id.
    """

    @declared_attr
    def namespace_id(cls) -> Mapped[str]:
        return mapped_column(
            'namespace',
            ForeignKey('namespaces.id'),
            primary_key=True,
            index=True,
            server_default=DEFAULT_NAMESPACE,
        )

    @declared_attr
    def is_original(cls) -> Mapped[bool]:
        return mapped_column(nullable=False, default=True, server_default=true())


def one_original(table: str) -> Index:
    """Goes in the ``__table_args__`` of every ``Copyable`` model."""
    return Index(
        f'uq_{table}_original',
        'id',
        unique=True,
        postgresql_where=text('is_original'),
    )


class KeyedChild:
    """A row that belongs to something copyable. See ``KEYED_CHILDREN``."""

    @declared_attr
    def namespace_id(cls) -> Mapped[str]:
        return mapped_column('namespace', String(length=255), nullable=False)


def belongs_to(parent: str, column: str, **options) -> ForeignKeyConstraint:
    """Goes in the ``__table_args__`` of every ``KeyedChild`` model."""
    return ForeignKeyConstraint(
        [column, 'namespace'],
        [f'{parent}.id', f'{parent}.namespace'],
        onupdate='CASCADE',
        **options,
    )


@event.listens_for(KeyedChild, 'before_insert', propagate=True)
def _require_namespace(_mapper, _connection, row) -> None:
    # The database would fill in the original's, which it does for servers from
    # before this column.
    if row.namespace_id is None:
        raise TypeError(f'{type(row).__name__} needs the namespace_id of its parent')
