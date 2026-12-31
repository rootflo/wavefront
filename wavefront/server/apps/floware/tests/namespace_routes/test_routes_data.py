"""Datasources, files, knowledge bases, functions, secrets, mail and API services."""

import json

import pytest
from route_check import Case, HeaderlessCaller, check, ids_and_cases

V1 = '/floware/v1'
SOURCES = f'{V1}/datasources'
TABLES = f'{SOURCES}/{{datasource_id}}/resources'
FILES = f'{SOURCES}/{{datasource_id}}/files'
QUERIES = f'{V1}/{{datasource_id}}/dynamic-queries'
AUDIT = f'{V1}/datasource-audit-logs'
BASES = f'{V1}/knowledge-bases'
FUNCTIONS = f'{V1}/message-processors'
SETTINGS = f'{V1}/configurations'
SECRETS = f'{V1}/secrets'
MAIL = f'{V1}/email-connections'
OAUTH = f'{V1}/oauth-apps'
JOBS = f'{V1}/scheduled-jobs'
SERVICES = f'{V1}/api-services'

A_SOURCE = {'datasource_id': '<datasource>'}
A_TABLE = A_SOURCE | {'resource_id': 'sales'}
A_QUERY = A_SOURCE | {'query_id': '<query>'}
A_FILE_SOURCE = {'datasource_id': '<file_datasource>'}
A_BASE = {'kb_id': '<kb>'}
A_DOCUMENT = A_BASE | {'document_id': '<document>'}
A_FUNCTION = {'processor_id': '<function>'}
A_SETTING = {'namespace': '<namespace>', 'key': '<configuration>'}
A_SECRET = {'secret_id': '<secret>'}
A_MAILBOX = {'connection_id': '<email>'}
AN_OAUTH_APP = {'app_id': '<oauth_app>'}
A_JOB = {'job_id': '<job>'}
EMBEDDING = {
    'kb_id': '<kb>',
    'document_id': '<document>',
    'text_embedding': [[0.1] * 1024],
    'text_sparse_embedding': [{'indices': [1], 'values': [0.5]}],
    'chunk_text': ['Some text'],
    'chunk_index': ['chunk_0'],
}
A_SERVICE = {'service_id': '<api_service>'}

POSTGRES = json.dumps(
    {
        'host': 'new.example',
        'port': 5432,
        'database': 'new',
        'user': 'new',
        'password': 'new',
        'schema': 'public',
    }
)
QUERY = """
id: new-query
name: New query
queries:
  - id: one
    description: One
    query: SELECT 1
"""
FUNCTION = """
type: javascript
description: Greets
function:
  code: 'export default () => 1'
input_schema: {required: [], properties: {}}
"""
UPLOAD = ('new.txt', b'Some text', 'text/plain')
WHERE = "id eq '1'"
OAUTH_CONFIG = {
    'client_id': 'new',
    'client_secret': 'new',
    'redirect_uri': 'https://web.example/callback',
}


def service(name):
    return f"""
service:
  id: {name}
  base_url: https://new.example
  auth:
    id: login
    type: bearer
    token: ${{secrets.<secret_name>}}
  apis:
    - id: orders
      path: /orders
      backend_path: /orders
      method: GET
"""


def job(**payload):
    return {
        'job_type': 'scheduled_query',
        'cron_expr': '0 9 * * *',
        'payload': {
            'datasource_id': '<datasource>',
            'queries': [{'query_id': '<query>'}],
            **payload,
        },
    }


# An email job has a sender and may query another datasource for each query.
MAIL_JOB = job(
    email_connection_id='<email>',
    recipients=['someone@example.com'],
    subject='Sales',
    queries=[{'query_id': '<query>', 'datasource_id': '<datasource>'}],
) | {'job_type': 'email_dynamic_query'}

NOBODYS = {'status': 501, 'refused': 501, 'why': 'Not implemented for anyone'}

CASES = {
    f'GET {SOURCES}': Case(),
    f'POST {SOURCES}': Case(
        json={'name': 'new-db', 'type': 'postgres', 'config': POSTGRES}
    ),
    f'GET {SOURCES}/{{datasource_id}}': Case(A_SOURCE),
    f'PATCH {SOURCES}/{{datasource_id}}': Case(
        A_SOURCE, json={'description': 'Changed', 'config': POSTGRES}
    ),
    f'DELETE {SOURCES}/{{datasource_id}}': Case(A_SOURCE),
    f'POST {SOURCES}/{{datasource_id}}/test-connection': Case(A_SOURCE),
    f'GET {TABLES}': Case(A_SOURCE),
    f'GET {TABLES}/{{resource_id}}': Case(A_TABLE),
    f'POST {TABLES}/insert': Case(
        A_SOURCE, json={'inserts': [{'table_name': 'sales', 'data': [{'id': 1}]}]}
    ),
    f'POST {TABLES}/{{resource_id}}': Case(A_TABLE, json={'data': [{'id': 1}]}),
    f'PATCH {TABLES}/update': Case(
        A_SOURCE,
        json={
            'updates': [{'table_name': 'sales', 'filter': WHERE, 'data': {'price': 2}}]
        },
    ),
    f'PATCH {TABLES}/{{resource_id}}': Case(
        A_TABLE, json={'filter': WHERE, 'data': {'price': 2}}
    ),
    f'DELETE {TABLES}/{{resource_id}}': Case(A_TABLE, json={'filter': WHERE}),
    f'GET {FILES}': [
        Case(A_FILE_SOURCE, {'path': '<file>'}),
        Case(A_FILE_SOURCE, {'path': 'datasource://<file_datasource>/<file>'}),
    ],
    f'GET {FILES}/list': Case(A_FILE_SOURCE),
    f'GET {FILES}/browse': Case(A_FILE_SOURCE, {'prefix': 'reports'}),
    f'GET {V1}/settings/config': Case(),
    f'GET {V1}/notifications': [Case(), Case(params={'unseen_only': 'true'})],
    f'PATCH {V1}/notifications/{{notification_id}}': Case(
        {'notification_id': '<notification>'}
    ),
    f'POST {FILES}': Case(
        A_FILE_SOURCE, files={'file': UPLOAD}, data={'path': 'new.txt'}
    ),
    f'POST {FILES}/batch': Case(
        A_FILE_SOURCE, files=[('files', UPLOAD)], data={'paths': ['new.txt']}
    ),
    f'POST {FILES}/folders': Case(A_FILE_SOURCE, json={'path': 'new'}),
    f'DELETE {FILES}': Case(A_FILE_SOURCE, {'path': '<file>'}, ignored=('file',)),
    f'GET {QUERIES}': Case(A_SOURCE, ignored=('datasource',)),
    f'PUT {QUERIES}': Case(A_SOURCE, json={'dynamic_query': QUERY}),
    f'GET {QUERIES}/{{query_id}}': Case(A_QUERY),
    f'POST {QUERIES}/{{query_id}}/execute': Case(A_QUERY, json={'params': {}}),
    f'POST {QUERIES}/{{query_id}}/export': Case(A_QUERY, json={'params': {}}),
    f'DELETE {QUERIES}/{{query_id}}': Case(A_QUERY),
    f'GET {AUDIT}': [
        Case(),
        Case(params={'datasource_id': '<datasource>'}, ignored=('datasource',)),
        Case(params={'batch_id': '<audit_batch>'}, ignored=('audit_batch',)),
        Case(params={'request_id': '<audit_request>'}, ignored=('audit_request',)),
        Case(params={'table_name': '<table>'}, ignored=('table',)),
    ],
    f'GET {AUDIT}/{{audit_log_id}}': Case({'audit_log_id': '<audit_log>'}),
    f'GET {BASES}': Case(),
    f'POST {BASES}': Case(json={'name': '<new>', 'description': 'New', 'type': 'text'}),
    f'GET {BASES}/{{kb_id}}': Case(A_BASE),
    f'PATCH {BASES}/{{kb_id}}': Case(A_BASE, json={'description': 'Changed'}),
    f'DELETE {BASES}/{{kb_id}}': Case(A_BASE),
    f'POST {BASES}/{{kb_id}}/documents': Case(A_BASE, files={'file': UPLOAD}),
    f'GET {BASES}/{{kb_id}}/documents': Case(A_BASE, ignored=('kb',)),
    f'GET {BASES}/{{kb_id}}/index-status': Case(A_BASE),
    f'GET {BASES}/{{kb_id}}/document/{{document_id}}': [
        Case(A_DOCUMENT),
        Case(A_DOCUMENT, {'signed_url': 'true'}),
    ],
    f'DELETE {BASES}/{{kb_id}}/documents/{{document_id}}': Case(A_DOCUMENT),
    f'POST {V1}/knowledge-base/{{kb_id}}/retrieve': [
        Case(A_BASE, json={'query': 'sales'}),
        Case(
            {'kb_id': '<image_kb>'},
            json={'image_url': '<url_of_image>'},
        ),
    ],
    f'POST {V1}/store_embedding': [
        Case(json={'embeddings': [EMBEDDING]}),
        Case(json={'embeddings': [EMBEDDING | {'namespace_id': '<namespace_id>'}]}),
    ],
    f'GET {FUNCTIONS}': Case(),
    f'POST {FUNCTIONS}': Case(json={'name': '<new>', 'yaml_content': FUNCTION}),
    f'GET {FUNCTIONS}/{{processor_id}}': Case(A_FUNCTION),
    f'PUT {FUNCTIONS}/{{processor_id}}': Case(
        A_FUNCTION, json={'yaml_content': FUNCTION}
    ),
    f'DELETE {FUNCTIONS}/{{processor_id}}': Case(A_FUNCTION),
    f'POST {FUNCTIONS}/{{processor_id}}/execute': Case(
        A_FUNCTION, json={'input_data': {'message': 'Hello'}}
    ),
    f'GET {SETTINGS}': [
        Case(),
        Case(params={'namespace': '<namespace>'}, ignored=('namespace',)),
    ],
    f'POST {SETTINGS}': Case(
        json={'namespace': '<namespace>', 'key': 'new', 'value': 1}
    ),
    f'GET {SETTINGS}/{{namespace}}/{{key}}': Case(A_SETTING),
    f'PUT {SETTINGS}/{{namespace}}/{{key}}': Case(
        A_SETTING, json={'value': 2}, ignored=('configuration',)
    ),
    f'DELETE {SETTINGS}/{{namespace}}/{{key}}': Case(A_SETTING),
    f'GET {SECRETS}': Case(),
    f'POST {SECRETS}': Case(json={'name': '<NEW>', 'value': 'secret'}),
    f'GET {SECRETS}/{{secret_id}}': Case(A_SECRET),
    f'PUT {SECRETS}/{{secret_id}}': Case(A_SECRET, json={'value': 'changed'}),
    f'DELETE {SECRETS}/{{secret_id}}': Case({'secret_id': '<spare_secret>'}),
    f'GET {MAIL}': Case(),
    f'POST {MAIL}': Case(
        json={'name': 'new', 'provider': 'gmail', 'oauth_app_id': '<oauth_app>'},
        alone='Only one mailbox at a time may wait for consent, in any namespace',
    ),
    f'GET {MAIL}/{{connection_id}}': Case(A_MAILBOX),
    f'POST {MAIL}/{{connection_id}}/authorize': Case(A_MAILBOX, json={}),
    f'POST {MAIL}/{{connection_id}}/verify': Case(A_MAILBOX),
    f'POST {MAIL}/{{connection_id}}/set-primary': Case(
        A_MAILBOX,
        status=403,
        why='The primary mailbox is one for the whole deployment',
    ),
    f'POST {MAIL}/{{connection_id}}/send': Case(
        A_MAILBOX, json={'to': ['a@example.com'], 'subject': 'Hello', 'body': 'Hello'}
    ),
    f'DELETE {MAIL}/{{connection_id}}': Case(A_MAILBOX),
    f'GET {OAUTH}': Case(),
    f'POST {OAUTH}': Case(
        json={'name': '<new>', 'provider': 'gmail', 'config': OAUTH_CONFIG}
    ),
    f'GET {OAUTH}/{{app_id}}': Case(AN_OAUTH_APP),
    f'PATCH {OAUTH}/{{app_id}}': Case(AN_OAUTH_APP, json={'description': 'Changed'}),
    f'POST {OAUTH}/{{app_id}}/enable': Case(AN_OAUTH_APP),
    f'POST {OAUTH}/{{app_id}}/disable': Case(AN_OAUTH_APP),
    f'DELETE {OAUTH}/{{app_id}}': Case(AN_OAUTH_APP),
    f'GET {JOBS}': [
        Case(),
        Case(params={'datasource_id': '<datasource>'}, ignored=('datasource',)),
        Case(params={'query_id': '<query>'}, ignored=('query',)),
    ],
    f'POST {JOBS}': [
        Case(json=job(), ignored=('query',)),
        Case(json=MAIL_JOB, ignored=('query',)),
    ],
    f'GET {JOBS}/{{job_id}}': Case(A_JOB),
    f'PATCH {JOBS}/{{job_id}}': Case(
        A_JOB, json={'payload': job()['payload']}, ignored=('query',)
    ),
    f'POST {JOBS}/{{job_id}}/pause': Case(A_JOB),
    f'POST {JOBS}/{{job_id}}/resume': Case(A_JOB),
    f'DELETE {JOBS}/{{job_id}}': Case(A_JOB, ignored=('job',)),
    f'GET {SERVICES}': Case(),
    f'POST {SERVICES}': Case(content=service('<me>-<new>')),
    f'GET {SERVICES}/{{service_id}}': Case(A_SERVICE),
    f'PUT {SERVICES}/{{id}}': Case(
        {'id': '<api_service>'},
        content=service('<api_service>'),
    ),
    f'DELETE {SERVICES}/{{id}}': Case({'id': '<api_service>'}),
    f'POST {SERVICES}/{{service_id}}/reload': Case(A_SERVICE),
    f'POST {SERVICES}/{{service_id}}/execute': Case(
        A_SERVICE, json={'api_id': 'orders'}
    ),
    f'POST {SERVICES}/{{service_id}}/authenticators/{{auth_version}}/{{auth_id}}': Case(
        A_SERVICE | {'auth_version': 'v1', 'auth_id': 'login'}, **NOBODYS
    ),
    # Not in the list of routes: made for each service when the app starts.
    f'POST {SERVICES}/{{service_id}}/apis/v1/orders': Case(A_SERVICE),
    f'GET {V1}/storage/signed-url': [
        Case(params={'resource_url': f'<url_of_{kind}>'})
        for kind in ('agent', 'document', 'run_output')
    ],
    f'GET {V1}/storage/read': Case(params={'resource_url': '<url_of_run_output>'}),
}


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_as_apple_about_zebra(route, case, world, database):
    await check(world, route, case, database)


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_without_a_header(route, case, world, database, apple_is_the_default):
    await check(world, route, case, database, HeaderlessCaller)
