"""Ways to another namespace's things that no route's inputs show, and what must
keep working: the settings that only report or are off.
"""

import json
import logging

import pytest
from namespace_app import settle
from namespace_seeds import A, B, BUCKET, NOBODY, name_of, namespace_id, stored_path
from namespaces_module import enforcement
from route_check import HEADER, comparable, shows
from sqlalchemy import text

AS_APPLE = {HEADER: A}
ASK = {
    'inputs': [{'role': 'user', 'content': 'Hello'}],
    'output_json_enabled': False,
}
TOOL = 'datasource_execute_query'
MODEL = 'model: {{provider: rootflo, model_id: {llm}, base_url: https://llm.example}}'
AGENT = f"""
agent:
  name: apple-agent
  job: Help
  {MODEL}
  tools: [{{{{name: {{tool}}}}}}]
"""
WORKFLOW = f"""
arium:
  agents:
    - {{{{name: editor, job: Edit, {MODEL}}}}}
    - name: {{agent_ref}}
  workflow:
    start: editor
    edges: [{{{{from: editor, to: [{{agent_ref}}]}}}}]
    end: ['{{agent_ref}}']
"""


def without_names(answer, ns):
    """Without what was asked for, which is all that may differ."""
    kinds = (
        'llm',
        'bare_llm',
        'function_name',
        'agent_ref',
        'datasource',
        'query',
    )
    return comparable(answer, dict.fromkeys(kinds, ns))


async def run(world, kind, ns=A):
    response = await world.client.post(
        f'/floware/v2/{kind}s/{name_of(kind, ns)}/inference',
        headers=AS_APPLE,
        json=ASK,
    )
    await settle()
    return response


def store(world, kind, template, **names):
    """Apple's definition, as if saved before anything was checked."""
    path = stored_path(kind, A)
    world.files[BUCKET, path] = template.format(**names).encode()
    world.cache.values.clear()
    world.outside.calls.clear()


def routed(model):
    """A workflow whose router uses ``model``, which flo_ai gets from floware."""
    return f"""
arium:
  agents:
    - {{{{name: writer, job: Write, {MODEL}}}}}
    - {{{{name: editor, job: Edit, {MODEL}}}}}
    - {{{{name: reviewer, job: Review, {MODEL}}}}}
  routers:
    - name: pick
      type: smart
      routing_options: {{{{editor: Needs edits, reviewer: Ready}}}}
      model:
        provider: rootflo
        model_id: "{model}"
        base_url: https://floware.example/floware
  workflow:
    start: writer
    edges: [{{{{from: writer, to: [editor, reviewer], router: pick}}}}]
    end: [editor, reviewer]
"""


# A key that reads like the path of the router's model, with one of apple's.
LOOKALIKE = """
"arium.routers[0].model":
  provider: rootflo
  model_id: "{llm}"
"""


async def test_a_tool_gets_what_the_agents_namespace_may_see(world):
    """The model chooses the arguments, so it can name anything."""
    heard = {}
    for ns in (A, B, NOBODY):
        store(world, 'agent', AGENT, llm=name_of('llm', A), tool=TOOL)
        arguments = {
            'datasource_id': name_of('datasource', ns),
            'query_id': name_of('query', ns),
        }
        world.outside.tool_calls = [(TOOL, arguments)]
        assert (await run(world, 'agent')).is_success
        first, second = [
            call for call in world.outside.calls if '/chat/completions' in call
        ]
        heard[ns] = second.partition('"role":"tool"')[2] or second

    assert 'apple.example' in heard[A], heard[A]
    assert without_names(heard[B], B) == without_names(heard[NOBODY], NOBODY)


@pytest.mark.parametrize(
    'kind, template, names',
    [
        ('agent', AGENT, {'llm': 'llm', 'tool': None}),
        ('agent', AGENT, {'llm': None, 'tool': 'function_name'}),
        ('workflow', WORKFLOW, {'llm': 'llm', 'agent_ref': None}),
        ('workflow', WORKFLOW, {'llm': None, 'agent_ref': 'agent_ref'}),
        ('workflow', routed('{router}'), {'llm': None, 'router': 'llm'}),
        ('workflow', routed('{router}'), {'llm': None, 'router': 'bare_llm'}),
        (
            'workflow',
            routed('{router}') + LOOKALIKE,
            {'llm': None, 'router': 'llm'},
        ),
    ],
    ids=[
        'model',
        'function',
        'model in a workflow',
        'agent in a workflow',
        "a router's model",
        "a router's model, spelled differently",
        "a router's model, behind a lookalike key",
    ],
)
async def test_a_stored_definition_that_names_zebras(world, kind, template, names):
    own = {
        'llm': name_of('llm', A),
        'tool': TOOL,
        'agent_ref': name_of('agent_ref', A),
    }
    answers = {}
    for ns in (A, B, NOBODY):
        named = {
            place: own[place] if of is None else name_of(of, ns)
            for place, of in names.items()
        }
        store(world, kind, template, **named)
        answers[ns] = await run(world, kind)
        # Not even the model was called with something of zebra's.
        assert not shows(''.join(world.outside.calls))

    assert answers[A].is_success, answers[A].text
    assert answers[B].status_code == answers[NOBODY].status_code
    assert 400 <= answers[B].status_code < 500, answers[B].text
    assert without_names(answers[B].text, B) == without_names(
        answers[NOBODY].text, NOBODY
    )


@pytest.mark.parametrize('model', ['{llm}?of=zebra', '{llm}/../{llm}', '{{llm}}', 'x'])
async def test_a_routers_model_that_is_no_id_is_never_asked_for(world, model):
    store(
        world,
        'workflow',
        routed('{router}'),
        llm=name_of('llm', A),
        router=model.format(llm=name_of('llm', B)),
    )

    assert (await run(world, 'workflow')).status_code == 400
    assert not shows(''.join(world.outside.calls))


@pytest.mark.parametrize(
    'type, place',
    [
        ('aws_s3', {'bucket_name': 'zebra-files'}),
        ('aws_s3', {'bucket_name': 'zebra-files', 'base_path': 'reports'}),
        ('aws_s3', {'bucket_name': 'zebra-files\n'}),
        ('gcs', {'bucket_name': 'zebra-files/o#new'}),
        ('gcs', {'bucket_name': f'{BUCKET}/o?prefix=agents/zebra/#new'}),
    ],
)
async def test_a_datasource_cannot_open_zebras_bucket(world, type, place):
    """With the server's own credentials, which open every bucket of ours."""

    async def create(place):
        return await world.client.post(
            '/floware/v1/datasources',
            headers=AS_APPLE,
            json={'name': 'new', 'type': type, 'config': json.dumps(place)},
        )

    refused = await create(place)
    assert refused.status_code == 400, refused.text
    if place['bucket_name'] != 'zebra-files':
        # Not a bucket's name at all, so its own credentials don't matter either.
        return
    assert not shows(refused.text)

    assert (await create({'bucket_name': 'new-files'})).is_success
    # Its own credentials decide what they open.
    keys = {'aws_access_key_id': 'new', 'aws_secret_access_key': 'new'}
    assert (await create(place | keys)).is_success


async def test_the_feed_counts_only_what_it_shows(world, database):
    async with database.begin() as connection:
        await connection.execute(text('DELETE FROM notification'))
    for ns in (B, A):
        changed = await world.client.patch(
            f'/floware/v1/datasources/{name_of("datasource", ns)}'
            f'/resources/{ns}_customers',
            headers={HEADER: ns},
            json={'data': {'name': 'new'}, 'filter': "id eq '1'"},
        )
        assert changed.is_success, changed.text
        await settle()

    feed = '/floware/v1/notifications'
    answer = await world.client.get(feed, headers=AS_APPLE)
    everyone = await world.client.get(feed, headers={HEADER: '*'})

    assert 'apple_customers' in answer.text
    assert 'zebra_customers' not in answer.text
    assert 'zebra_customers' in everyone.text
    assert [each.json()['data']['total'] for each in (answer, everyone)] == [1, 2]


async def test_a_mistyped_namespace_is_not_created(world, database):
    response = await world.client.post(
        '/floware/v1/secrets',
        headers={HEADER: 'appel'},
        json={'name': 'NEW_SECRET', 'value': 'new'},
    )

    assert response.status_code == 404, response.text
    async with database.connect() as connection:
        names = await connection.scalars(text('SELECT name FROM namespaces'))
        assert 'appel' not in names.all()


async def test_report_answers_as_off_does_and_says_so(world, caplog):
    path = f'/floware/v1/agent-management/agents/{name_of("agent", B)}'
    lists = '/floware/v1/agent-management/agents'
    answers = {}
    for mode in ('off', 'report'):
        caplog.clear()
        enforcement.start_enforcement(mode)
        world.cache.values.clear()
        with caplog.at_level(logging.WARNING):
            one, every = [
                await world.client.get(each, headers=AS_APPLE) for each in (path, lists)
            ]
        answers[mode] = (one.status_code, one.json(), every.json())
        logged = [each for each in caplog.records if 'namespace' in each.getMessage()]
        assert bool(logged) == (mode == 'report')

    assert answers['off'][0] == 200
    assert answers['report'] == answers['off']


LISTS = {
    'agent-management/agents': 'agent',
    'workflow-management/workflows': 'workflow',
    'llm-inference-configs': 'llm',
    'chatbots': 'chatbot',
    'datasources': 'datasource',
    'knowledge-bases': 'kb',
    'message-processors': 'function',
    'configurations': 'configuration',
    'secrets': 'secret',
    'email-connections': 'email',
    'oauth-apps': 'oauth_app',
    'scheduled-jobs': 'job',
    'api-services': 'api_service',
    'voice-agents': 'voice_agent',
    'tools': 'tool',
    'tts-configs': 'tts',
    'stt-configs': 'stt',
    'telephony-configs': 'telephony',
}


def listed(answer, name):
    """The entry with this id or name, wherever the answer keeps its list."""
    if isinstance(answer, dict):
        if name in (answer.get('id'), answer.get('service_id'), answer.get('key')):
            return answer
        answer = list(answer.values())
    if isinstance(answer, list):
        return next(filter(None, (listed(each, name) for each in answer)), None)
    return None


@pytest.mark.parametrize('path, kind', LISTS.items())
async def test_a_list_of_every_namespace_says_whose_each_is(world, path, kind):
    # The second time, some come from a cache.
    for _ in range(2):
        response = await world.client.get(f'/floware/v1/{path}', headers={HEADER: '*'})
        assert response.is_success, response.text
        for ns in (A, B):
            entry = listed(response.json(), name_of(kind, ns))
            assert entry is not None, response.text
            assert entry['namespace'] == ns
            assert entry['namespace_id'] == namespace_id(ns)
