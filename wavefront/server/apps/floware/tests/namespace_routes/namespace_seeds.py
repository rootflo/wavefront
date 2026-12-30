"""The same things for two namespaces: ``apple`` calls, ``zebra`` must stay hidden.

Everything of a namespace carries its name, in every text it holds, so that
anything of zebra's in an answer to apple can be seen. Whose something is, is told
by an id, which is nothing like the name.
"""

import base64
import json
import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from db_repo_module.database.base import Base

A, B = 'apple', 'zebra'
# Used for ids and names that nothing has.
NOBODY = 'quartz'

BUCKET = 'app-bucket'
USER_ID = str(uuid.uuid5(uuid.NAMESPACE_OID, 'the user'))
ROLE_ID = 'the-admin-role'
SESSION_ID = str(uuid.uuid5(uuid.NAMESPACE_OID, 'the session'))

NOW = datetime(2026, 1, 1)


def _id(kind, ns):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, f'{ns}/{kind}'))


def namespace_id(ns):
    """What a row and the path of a file have of a namespace, by its first name."""
    return ns if ns == 'default' else name_of('namespace_id', ns)


# Things that are not called by a uuid.
_NAMED = {
    'namespace': '{ns}',
    'agent_name': '{ns}-agent',
    'agent_ref': '{ns}/{ns}-agent',
    'workflow_name': '{ns}-workflow',
    'workflow_ref': '{ns}/{ns}-workflow',
    'configuration': '{ns}-settings',
    'api_service': '{ns}-orders',
    'secret_name': '{NS}_SECRET',
    'query': '{ns}-sales',
    'image': '{ns}-image',
    'function_name': '{ns}-function',
    'table': '{ns}_sales',
    'file': 'reports/{ns}.txt',
    'marker': '{ns}',
}


def name_of(kind, ns):
    """The id or name by which ``ns``'s thing of this kind is called."""
    if kind == 'number':
        return '+1555000000' + {A: '1', B: '2', NOBODY: '3'}[ns]
    if kind.startswith('bare_'):
        # The same id in another spelling, which routes accept too.
        return _id(kind.removeprefix('bare_'), ns).replace('-', '')
    if kind.startswith('url_of_'):
        path = stored_path(kind.removeprefix('url_of_'), ns)
        return f's3://{BUCKET}/{path}'
    if kind in _NAMED:
        return _NAMED[kind].format(ns=ns, NS=ns.upper())
    return _id(kind, ns)


def stored_path(kind, ns):
    return {
        'agent': f'agents/{namespace_id(ns)}/{ns}-agent/1.yaml',
        'workflow': f'workflows/{namespace_id(ns)}/{ns}-workflow/1.yaml',
        'function': f'message_processors/v1/{_id("function", ns)}.yaml',
        'api_service': f'api_services/{ns}-orders.yaml',
        'query': f'dynamic_query/v2/{_id("datasource", ns)}/{ns}-sales.yaml',
        'document': f'kb_{_id("kb", ns)}/{_id("document", ns)}/{ns}.txt',
        'image': f'kb_{_id("image_kb", ns)}/{_id("image_document", ns)}/{ns}.png',
        'run_output': f'executions/agent/{_id("agent", ns)}/{_id("run", ns)}/{ns}.json',
        'welcome': f'voice_agents/{_id("voice_agent", ns)}.mp3',
    }[kind]


AGENT_YAML = """
agent:
  name: {ns}-agent
  job: Help the {ns} team
  model:
    provider: rootflo
    model_id: {llm}
    base_url: https://llm.example
"""

WORKFLOW_YAML = """
arium:
  name: {ns}-workflow
  agents:
    - name: {ns}-agent
      job: Help the {ns} team
      model:
        provider: rootflo
        model_id: {llm}
        base_url: https://llm.example
    - name: {ns}-checker
      job: Check for the {ns} team
      model:
        provider: rootflo
        model_id: {llm}
        base_url: https://llm.example
  workflow:
    start: {ns}-agent
    edges:
      - from: {ns}-agent
        to: [{ns}-checker]
    end: [{ns}-checker]
"""

FUNCTION_YAML = """
type: javascript
description: Greets the {ns} team
function:
  code: 'export default () => "{ns}"'
input_schema:
  required: [message]
  properties:
    message: {{type: string}}
"""

SERVICE_YAML = """
service:
  id: {ns}-orders
  base_url: https://{ns}.example
  auth:
    id: login
    type: bearer
    token: ${{secrets.{NS}_SECRET}}
  apis:
    - id: orders
      path: /orders
      backend_path: /{ns}/orders
      method: GET
"""

QUERY_YAML = """
id: {ns}-sales
name: {ns} sales
queries:
  - id: {ns}-sales
    description: Sales of {ns}
    query: SELECT * FROM {ns}_sales
"""


PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAA'
    'AABJRU5ErkJggg=='
)


def documents(ns):
    """What each namespace has in the application bucket."""
    llm = _id('llm', ns)
    text = {
        'agent': AGENT_YAML,
        'workflow': WORKFLOW_YAML,
        'function': FUNCTION_YAML,
        'api_service': SERVICE_YAML,
        'query': QUERY_YAML,
        'document': 'About {ns}',
        'run_output': '{{"from": "{ns}"}}',
        'welcome': 'Welcome to {ns}',
    }
    return {
        (BUCKET, stored_path(kind, ns)): body.format(
            ns=ns, NS=ns.upper(), llm=llm
        ).encode()
        for kind, body in text.items()
    } | {
        (BUCKET, stored_path('image', ns)): PNG + ns.encode(),
        # The bucket of the namespace's own file datasource.
        (f'{ns}-files', name_of('file', ns)): f'Report of {ns}'.encode(),
    }


def seal(text):
    """What the fake KMS makes of a secret."""
    return 'sealed:' + text[::-1]


def rows(ns):
    """(table, values) for one of everything, parents first."""

    def id(kind):
        return _id(kind, ns)

    named = {'namespace': id('namespace_id'), 'created_at': NOW, 'updated_at': NOW}
    # Below something: with its namespace, but no times.
    child = {'namespace': id('namespace_id')}
    display = {**named, 'display_name': f'{ns} config', 'description': f'For {ns}'}

    yield (
        'namespaces',
        {
            'id': id('namespace_id'),
            'name': ns,
            'description': f'The {ns} team',
        },
    )
    yield (
        'llm_inference_config',
        {
            **named,
            'id': id('llm'),
            'llm_model': f'{ns}-model',
            'display_name': f'{ns} llm',
            'api_key': f'{ns}-llm-key',
            'type': 'openai',
            'base_url': f'https://{ns}.example/v1',
            'parameters': {'user': ns},
        },
    )
    yield (
        'tts_configs',
        {
            **display,
            'id': id('tts'),
            'provider': 'deepgram',
            'api_key': f'{ns}-tts-key',
            'region': ns,
        },
    )
    yield (
        'stt_configs',
        {
            **display,
            'id': id('stt'),
            'provider': 'deepgram',
            'api_key': f'{ns}-stt-key',
            'region': ns,
        },
    )
    yield (
        'telephony_configs',
        {
            **display,
            'id': id('telephony'),
            'provider': 'twilio',
            'connection_type': 'websocket',
            'credentials': json.dumps(
                {'account_sid': f'{ns}-sid', 'auth_token': f'{ns}-token'}
            ),
        },
    )
    for kind in ('agent', 'workflow'):
        yield (
            f'{kind}s',
            {**named, 'id': id(kind), 'name': f'{ns}-{kind}', 'current_version': 1},
        )
        # Two, so that one can be deleted.
        for version in (1, 2):
            yield (
                f'{kind}_versions',
                {
                    **child,
                    'id': id(f'{kind}_version_{version}'),
                    f'{kind}_id': id(kind),
                    'version': version,
                    'is_deleted': False,
                },
            )
    yield (
        'agentic_configurations',
        {
            **named,
            'id': id('configuration'),
            'key': f'{ns}-settings',
            'value': {'of': ns},
            'description': f'Settings of {ns}',
        },
    )
    yield (
        'datasource',
        {
            **named,
            'id': id('datasource'),
            'name': f'{ns}-db',
            'description': f'Database of {ns}',
            'type': 'postgres',
            'config': {
                'host': f'{ns}.example',
                'port': 5432,
                'database': ns,
                'user': ns,
                'password': f'{ns}-db-password',
                'schema': 'public',
            },
        },
    )
    yield (
        'datasource',
        {
            **named,
            'id': id('file_datasource'),
            'name': f'{ns}-files',
            'description': f'Files of {ns}',
            'type': 'aws_s3',
            'config': {'bucket_name': f'{ns}-files'},
        },
    )
    yield (
        'dynamic_query_yaml',
        {
            **child,
            'name': f'{ns}-sales',
            'file_path': stored_path('query', ns),
            'datasource_id': id('datasource'),
        },
    )
    yield (
        'message_processors',
        {
            **named,
            'id': id('function'),
            'name': f'{ns}-function',
            'description': f'Function of {ns}',
            'source': f'{id("function")}.yaml',
        },
    )
    yield (
        'secrets',
        {
            **named,
            'id': id('secret'),
            'name': f'{ns.upper()}_SECRET',
            'description': f'Secret of {ns}',
            'value': f'{ns}-secret-value',
        },
    )
    # Not used by an API service, so it can be deleted.
    yield (
        'secrets',
        {
            **named,
            'id': id('spare_secret'),
            'name': f'{ns.upper()}_SPARE',
            'value': f'{ns}-spare-value',
        },
    )
    yield (
        'api_services',
        {
            **named,
            'id': f'{ns}-orders',
            'service_def_path': stored_path('api_service', ns),
            'is_active': True,
        },
    )
    yield (
        'oauth_apps',
        {
            **named,
            'id': id('oauth_app'),
            'name': f'{ns}-oauth',
            'description': f'OAuth app of {ns}',
            'provider': 'gmail',
            'config': {
                'client_id': f'{ns}-client',
                'redirect_uri': f'https://{ns}.example/callback',
            },
            'encrypted_client_secret': seal(f'{ns}-client-secret'),
        },
    )
    yield (
        'email_connections',
        {
            **named,
            'id': id('email'),
            'name': f'{ns} mailbox',
            'provider': 'gmail',
            'oauth_app_id': id('oauth_app'),
            'mailbox_email': f'team@{ns}.example',
            'status': 'active',
            'granted_scopes': 'https://www.googleapis.com/auth/gmail.send '
            'https://www.googleapis.com/auth/gmail.readonly',
            'encrypted_refresh_token': seal(f'{ns}-refresh'),
            'encrypted_access_token': seal(f'{ns}-access'),
            'token_expires_at': datetime.now() + timedelta(days=30),
        },
    )
    yield (
        'scheduled_job',
        {
            'namespace': id('namespace_id'),
            'id': id('job'),
            'job_type': 'scheduled_query',
            'payload': {
                'datasource_id': id('datasource'),
                'queries': [{'query_id': f'{ns}-sales'}],
            },
            'cron_expr': '0 9 * * *',
            'next_run_at': datetime.now() + timedelta(days=30),
        },
    )
    yield (
        'knowledge_bases',
        {
            **named,
            'id': id('kb'),
            'name': f'{ns}-kb',
            'description': f'Knowledge of {ns}',
            'type': 'text',
            'vector_size': 1024,
        },
    )
    yield (
        'knowledge_bases',
        {
            **named,
            'id': id('image_kb'),
            'name': f'{ns}-image-kb',
            'description': f'Pictures of {ns}',
            'type': 'image',
            'vector_size': 512,
            'vector_size_1': 1024,
        },
    )
    for kb, document, file in (
        ('kb', 'document', f'{ns}.txt'),
        ('image_kb', 'image_document', f'{ns}.png'),
    ):
        yield (
            'knowledge_base_documents',
            {
                **child,
                'id': id(document),
                'knowledge_base_id': id(kb),
                'file_path': stored_path('document' if kb == 'kb' else 'image', ns),
                'file_name': file,
                'file_type': 'plain' if kb == 'kb' else 'png',
                'file_size': 10,
                'metadata_value': {'of': ns},
                'filter1': ns,
                'index_status': 'FAILED',
                'index_error': f'Could not index {ns}',
            },
        )
        yield (
            'knowledge_base_embeddings',
            {
                'id': id(f'{document}_embedding'),
                'document_id': id(document),
                'chunk_text': f'About {ns}',
                'chunk_index': 0,
            },
        )
    yield (
        'image_knowledge_bases',
        {
            **named,
            'ikb_id': id('legacy_image_kb'),
            'name': f'{ns}-legacy-images',
            'ikb_type': 'sift',
            'algorithm_type': 'sift',
        },
    )
    yield (
        'reference_image_features',
        {
            'reference_image_id': f'{ns}-image',
            'ikb_id': id('legacy_image_kb'),
            'algorithm_type': 'sift',
            'image_url': f'https://{ns}.example/image.png',
        },
    )
    # The second has no numbers, which are unique.
    for kind, numbers in (
        ('voice_agent', [name_of('number', ns)]),
        ('other_voice_agent', []),
    ):
        yield (
            'voice_agents',
            {
                **named,
                'id': id(kind),
                'name': f'{ns} voice',
                'description': f'Voice of {ns}',
                'llm_config_id': id('llm'),
                'tts_config_id': id('tts'),
                'stt_config_id': id('stt'),
                'telephony_config_id': id('telephony'),
                'system_prompt': f'You speak for {ns}',
                'welcome_message': f'Welcome to {ns}',
                'status': 'active',
                'tts_voice_ids': {'en': f'{ns}-voice'},
                'inbound_numbers': numbers,
                'outbound_numbers': numbers,
                'supported_languages': ['en'],
                'default_language': 'en',
            },
        )
    for kind in ('tool', 'spare_tool'):
        yield (
            'voice_agent_tools',
            {
                **named,
                'id': id(kind),
                'name': f'{ns}_{kind}',
                'display_name': f'{ns} {kind}',
                'description': f'Tool of {ns}',
                'tool_type': 'api',
                'config': {'url': f'https://{ns}.example/tool', 'method': 'GET'},
            },
        )
    yield (
        'voice_agent_tool_associations',
        {
            **child,
            'id': id('tool_association'),
            'voice_agent_id': id('voice_agent'),
            'tool_id': id('tool'),
            'config_overrides': {'of': ns},
        },
    )
    yield (
        'chatbots',
        {
            **named,
            'id': id('chatbot'),
            'name': f'{ns} chatbot',
            'description': f'Chatbot of {ns}',
            'system_prompt': f'You chat for {ns}',
            'welcome_message': f'Welcome to {ns}',
            'llm_config_id': id('llm'),
            'enabled': True,
        },
    )
    yield (
        'chat_sessions',
        {
            **child,
            'id': id('chat'),
            'chatbot_id': id('chatbot'),
            # The same user in both, so that only the namespace can refuse.
            'user_id': USER_ID,
            'title': f'Chat about {ns}',
            'system_prompt_snapshot': f'You chat for {ns}',
        },
    )
    yield (
        'chat_messages',
        {
            'id': id('chat_message'),
            'session_id': id('chat'),
            'role': 'user',
            'content': f'Hello {ns}',
        },
    )
    yield (
        'guardrail_policies',
        {
            'namespace': id('namespace_id'),
            'is_enabled': False,
            'mode': 'MONITOR',
            'policy_config': {'of': ns},
        },
    )
    for kind, status in (
        ('run', 'completed'),
        ('failed_run', 'failed'),
        ('new_run', 'pending'),
    ):
        yield (
            'async_agentic_executions',
            {
                'id': id(kind),
                'entity_type': 'agent',
                'entity_id': id('agent'),
                'namespace': id('namespace_id'),
                'celery_task_id': id(f'{kind}_task'),
                'status': status,
                'input_bucket': BUCKET,
                'inputs': json.dumps([{'role': 'user', 'content': f'Hello {ns}'}]),
                'variables': {'of': ns},
                'output_file': stored_path('run_output', ns)
                if status == 'completed'
                else None,
                'error': f'{ns} failed' if status == 'failed' else None,
                'version': 1,
            },
        )
    yield (
        'datasource_audit_logs',
        {
            'id': id('audit_log'),
            'batch_id': id('audit_batch'),
            'request_id': id('audit_request'),
            'datasource_id': id('datasource'),
            'namespace': id('namespace_id'),
            'datasource_type': 'postgres',
            'table_name': f'{ns}_sales',
            'operation': 'update',
            'changes': {'of': ns},
            'user_id': USER_ID,
            'role_id': ROLE_ID,
        },
    )
    yield (
        'notification',
        {
            'id': id('notification'),
            'title': f'1 row updated in {ns}_sales',
            'type': 'datasource_change',
            'data': {'datasource_id': id('datasource'), 'operation': 'update'},
        },
    )
    yield (
        'guardrail_audit_events',
        {
            'id': id('guardrail_event'),
            'namespace': id('namespace_id'),
            'agent_id': id('agent'),
            'stage': 'BEFORE_MODEL',
            'action': 'ALLOW',
            'observed_action': 'ALLOW',
            'enforced': False,
        },
    )


def deployment_rows():
    """What belongs to nobody: who is calling."""
    yield 'role', {'id': ROLE_ID, 'name': 'admin'}
    yield (
        'user',
        {
            'id': USER_ID,
            'email': 'caller@example.com',
            'password': 'x',
            'first_name': 'The',
            'last_name': 'Caller',
        },
    )
    yield 'user_role', {'user_id': USER_ID, 'role_id': ROLE_ID}
    yield (
        'user_session',
        {'id': SESSION_ID, 'user_id': USER_ID, 'device_info': 'test'},
    )


def seed(connection, rows_of=rows):
    """Fill an empty schema. ``connection`` is a plain sync one: no checks."""
    for table, values in [*deployment_rows(), *rows_of(A), *rows_of(B)]:
        columns = Base.metadata.tables[table]
        connection.execute(
            sa.insert(columns).values(
                {
                    name: uuid.UUID(value)
                    if isinstance(columns.c[name].type, (sa.Uuid, sa.UUID))
                    and isinstance(value, str)
                    else value
                    for name, value in values.items()
                }
            )
        )


def ids_of(ns):
    """Every id and name that would give ``ns``'s things away."""
    found = {ns}
    for table, values in rows(ns):
        for key, value in values.items():
            if key == 'id' or key.endswith('_id'):
                found.add(str(value))
    found -= {USER_ID, ROLE_ID}
    return found | {name_of('number', ns)}
