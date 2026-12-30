"""Copying a workflow with everything it uses, and running the copy.

The chain has every way in which one thing leads to another: an agent by its path, a
configuration by its namespace and key, a function, an API service and its secret by
their names, a model and a datasource by their ids.
"""

import pytest
from namespace_app import settle
from namespace_seeds import A, B, BUCKET, name_of, namespace_id, stored_path
from namespaces_module import enforcement
from route_check import HEADER
from test_copied_things import delete_apple
from test_copying import copy, of
from test_moving import C, V1, execute, off, tables  # noqa: F401 (off is a fixture)

ASK = {'inputs': [{'role': 'user', 'content': 'Hello'}], 'output_json_enabled': False}
FLOW = """
# Asks apple/apple-agent
arium:
  agents:
    - name: apple/apple-agent
  function_nodes:
    - name: settings
      function_name: fetch_configuration
      prefilled_params: {namespace: apple, key: apple-settings}
  workflow:
    start: settings
    edges:
      - from: settings
        to: [apple/apple-agent]
    end: [apple/apple-agent]
"""
HELPER = """
agent:
  name: helper
  job: Help the apple team
  model: {{provider: rootflo, model_id: {llm}, base_url: 'https://llm.example'}}
  tools:
    - name: apple-function
      name_override: apple-function
      prefilled_params: {{message_processor_id: {function}}}
    - name: apple-orders_orders
      name_override: apple-orders_orders
      prefilled_params:
        api_service_id: apple-orders
        api_id: orders
        api_version: {version}
    - name: datasource_execute_query
      name_override: datasource_execute_query
      prefilled_params: {{datasource_id: {datasource}}}
"""
READER = """
type: javascript
description: Reads what apple-settings has
function:
  code: |
    export default () => surfboard.configuration.get('apple', 'apple-settings');
input_schema:
  required: [message]
  properties:
    message: {type: string}
"""
CHAIN = {
    'workflow': FLOW,
    'agent': HELPER.format(
        version='v1',
        **{kind: name_of(kind, A) for kind in ('llm', 'function', 'datasource')},
    ),
    'function': READER,
}
KINDS = {
    'workflow',
    'agent',
    'llm_config',
    'function',
    'api_service',
    'secret',
    'datasource',
    'configuration',
}
# What the model asks for, one after the other.
TOOL_CALLS = [
    ('apple-function', {'message': 'Hello'}),
    ('apple-orders_orders', {}),
    ('datasource_execute_query', {'query_id': 'apple-sales', 'params': {}}),
]


@pytest.fixture(autouse=True)
def chain(world, off):  # noqa: F811
    for kind, body in CHAIN.items():
        world.files[BUCKET, stored_path(kind, A)] = body.encode()


async def run(world, ns):
    """What left floware during a run of the workflow of ``ns``."""
    world.cache.values.clear()
    world.outside.calls.clear()
    world.outside.tool_calls = [*TOOL_CALLS]
    response = await world.client.post(
        f'/floware/v2/workflows/{name_of("workflow", A)}/inference',
        headers={HEADER: ns},
        json=ASK,
    )
    await settle()
    assert response.status_code == 201, response.text
    assert world.outside.tool_calls == [], 'It did not get to every tool'
    return [*world.outside.calls]


def heard(calls, *what):
    """Whether something was called with all of this in it."""
    return any(all(each in call for each in what) for call in calls)


def assert_all_of_it_ran(calls, ns):
    """With what ``ns`` has. A tool that fails is only told to the model."""
    assert not heard(calls, 'Tool execution error')
    assert heard(calls, 'hermes.example', f"get('{ns}', 'apple-settings')")
    assert heard(calls, 'https://apple.example/apple/orders', 'apple-secret-value')
    assert heard(calls, 'datasource', 'SELECT * FROM apple_sales')
    # The answers of all three are what the model is sent last.
    assert calls[-1].count('"role":"tool"') == len(TOOL_CALLS)


async def set_settings(database, ns, value):
    await execute(
        database,
        'UPDATE agentic_configurations SET value = '
        "jsonb_build_object('of', CAST(:value AS text)) WHERE namespace = :ns",
        value=value,
        ns=namespace_id(ns),
    )


async def test_everything_it_uses(world, database):
    before, files = await tables(database), dict(world.files)

    answer = await copy(world, [('workflow', 'workflow')], with_uses=True)

    assert {each['kind'] for each in answer['copied']} == KINDS
    assert {each['kind'] for each in answer['rewritten']} == {'workflow', 'function'}
    (function,) = await of(database, 'message_processors', C)
    new = {
        'workflow': f'workflows/{namespace_id(C)}/apple-workflow/1.yaml',
        'function': f'message_processors/v1/{function["source"]}',
    }
    comment = '# Asks apple/apple-agent\n'
    assert world.files[BUCKET, new['workflow']].decode() == FLOW.replace(
        'apple/', 'pear/'
    ).replace('namespace: apple', 'namespace: pear').replace(
        comment.replace('apple/', 'pear/'), comment
    )
    assert world.files[BUCKET, new['function']].decode() == READER.replace(
        "'apple'", "'pear'"
    )

    # Told apart from here on.
    await set_settings(database, C, 'pear only')
    enforcement.start_enforcement('enforce')
    calls = await run(world, C)
    assert_all_of_it_ran(calls, C)
    assert heard(calls, '/chat/completions', 'pear only')
    assert not heard(calls, "get('apple'")

    # And the original does what it did.
    calls = await run(world, A)
    assert_all_of_it_ran(calls, A)
    assert not heard(calls, 'pear')
    after = await tables(database)
    assert all({*before[table]} <= {*after[table]} for table in COPIED_TABLES)
    assert files.items() <= world.files.items()


COPIED_TABLES = ('workflows', 'agents', 'message_processors', 'datasource', 'secrets')


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_without_the_originals(world, database, mode):
    await copy(world, [('workflow', 'workflow')], with_uses=True)
    for path in [path for path in world.files if path[1] in OLD_PATHS]:
        del world.files[path]
    async with database.begin() as connection:
        await delete_apple(connection)
    enforcement.start_enforcement(mode)

    assert_all_of_it_ran(await run(world, C), C)


OLD_PATHS = {
    stored_path(kind, A)
    for kind in ('workflow', 'agent', 'function', 'api_service', 'query')
}


async def test_changing_and_deleting_the_copy(world, database):
    """The original runs as before. `test_copied_things.py` has every route that changes
    something."""
    await copy(world, [('workflow', 'workflow')], with_uses=True)
    enforcement.start_enforcement('enforce')
    before, files = await run(world, A), dict(world.files)
    assert_all_of_it_ran(before, A)
    apples = {path: body for path, body in files.items() if path[1] in OLD_PATHS}
    assert len(apples) == len(OLD_PATHS)

    pear = {HEADER: C}
    response = await world.client.put(
        f'{V1}/agent-management/agents/{name_of("agent", A)}',
        content=CHAIN['agent'].replace('apple team', 'pear team').encode(),
        headers=pear,
    )
    assert response.is_success, response.text
    assert heard(await run(world, C), 'Help the pear team')
    assert await run(world, A) == before

    for path in (
        f'workflow-management/workflows/{name_of("workflow", A)}',
        f'agent-management/agents/{name_of("agent", A)}',
        f'message-processors/{name_of("function", A)}',
        f'api-services/{name_of("api_service", A)}',
        f'secrets/{name_of("secret", A)}',
        f'datasources/{name_of("datasource", A)}',
        f'llm-inference-configs/{name_of("llm", A)}',
    ):
        response = await world.client.delete(f'{V1}/{path}', headers=pear)
        assert response.is_success, f'{path}: {response.text}'
        again = await world.client.get(f'{V1}/{path}', headers=pear)
        assert again.status_code in (404, 405), f'{path}: {again.text}'

    assert await run(world, A) == before
    assert apples.items() <= world.files.items()


async def test_without_what_it_uses_it_says_what_is_missing(world):
    answer = await copy(world, [('workflow', 'workflow')], status=409)

    missing = {finding['target']['kind'] for finding in answer['blockers']}
    assert missing == {'agent', 'configuration'}
    assert {finding['problem'] for finding in answer['blockers']} == {'would_break'}
    assert answer['copied'] == []


async def test_into_a_namespace_with_an_agent_of_that_id(world, database):
    """The one that is there is used. It brought the configuration."""
    await copy(world, [('agent', 'agent')], B, with_uses=True)

    answer = await copy(world, [('workflow', 'workflow')], B, with_uses=True)

    assert [each['kind'] for each in answer['copied']] == ['workflow']
    enforcement.start_enforcement('enforce')
    assert_all_of_it_ran(await run(world, B), B)
