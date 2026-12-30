"""Agents, workflows, their runs, LLM configs, chatbots and guardrail policies."""

import pytest
from route_check import Case, HeaderlessCaller, check, ids_and_cases

ASK = {
    'inputs': [{'role': 'user', 'content': 'Hello'}],
    'output_json_enabled': False,
}
MODEL = """
      model: {provider: rootflo, model_id: <llm>, base_url: 'https://llm.example'}"""
AGENT = f"""
agent:
      name: new-agent
      job: Help
{MODEL}
"""
AGENT_WITH_TOOL = f"""
agent:
      name: new-agent
      job: Help
      tools: [{{name: <function_name>}}]
{MODEL}
"""


# Arguments that the author fixed, so that the model does not choose them.
AGENT_WITH_FIXED_IDS = f"""
agent:
      name: new-agent
      job: Help
      tools:
        - name: datasource_execute_query
          prefilled_params: {{datasource_id: <datasource>}}
        - name: send_email
          prefilled_params: {{connection_id: <email>}}
{MODEL}
"""


def workflow(first='writer', more=''):
    """A workflow of two agents; the first may be one that is stored."""
    body = '' if '/' in first else f'\n      job: Write{MODEL}'
    return f"""
arium:
  agents:
    - name: {first}{body}
    - name: editor
      job: Edit{MODEL}
{more}
  workflow:
    start: {first}
    edges:
      - from: {first}
        to: [editor]
    end: [editor]
"""


def routed(model):
    """A router is built by flo_ai, which asks floware for its model over HTTP."""
    return f"""
arium:
  agents:
    - name: writer
      job: Write{MODEL}
    - name: editor
      job: Edit{MODEL}
    - name: reviewer
      job: Review{MODEL}
  routers:
    - name: pick
      type: smart
      routing_options: {{editor: Needs edits, reviewer: Ready}}
      model: {{provider: rootflo, model_id: {model}, base_url: 'https://llm.example'}}
  workflow:
    start: writer
    edges:
      - from: writer
        to: [editor, reviewer]
        router: pick
    end: [editor, reviewer]
"""


NESTED = f"""
arium:
  agents:
    - name: editor
      job: Edit{MODEL}
  ariums:
    - name: <workflow_ref>
  workflow:
    start: editor
    edges:
      - from: editor
        to: [<workflow_name>]
    end: [<workflow_name>]
"""

V1 = '/floware/v1'
AGENTS = f'{V1}/agent-management/agents'
WORKFLOWS = f'{V1}/workflow-management/workflows'
RUNS = f'{V1}/agentic-executions'
LLMS = f'{V1}/llm-inference-configs'
BOTS = f'{V1}/chatbots'
CHATS = f'{V1}/chat-sessions'
POLICIES = f'{V1}/guardrails/policies'

AN_AGENT = {'agent_id': '<agent>'}
A_WORKFLOW = {'workflow_id': '<workflow>'}
A_CHAT = {'session_id': '<chat>'}
LISTS_ERRORS = {'refused': 200, 'why': 'Answers with a list of errors'}
A_POLICY = {'is_enabled': True, 'mode': 'MONITOR', 'adapters': []}

CASES = {
    f'GET {AGENTS}': [
        Case(),
        Case(params={'namespace': '<namespace>'}, ignored=('namespace',)),
    ],
    f'POST {AGENTS}/{{name}}': [
        Case({'name': 'new-agent'}, content=AGENT),
        Case({'name': 'new-agent'}, content=AGENT_WITH_TOOL),
        Case({'name': 'new-agent'}, content=AGENT_WITH_FIXED_IDS),
        Case({'name': 'new-agent'}, {'namespace': '<namespace>'}, content=AGENT),
    ],
    f'POST {AGENTS}:validate': Case(content=AGENT_WITH_TOOL, **LISTS_ERRORS),
    f'GET {AGENTS}/{{agent_id}}': Case(AN_AGENT),
    f'PUT {AGENTS}/{{agent_id}}': [
        Case(AN_AGENT, content=AGENT),
        Case(AN_AGENT, {'create_new_version': 'true'}, content=AGENT_WITH_TOOL),
    ],
    f'DELETE {AGENTS}/{{agent_id}}': Case(AN_AGENT),
    f'GET {AGENTS}/{{agent_id}}/versions': Case(AN_AGENT),
    f'PATCH {AGENTS}/{{agent_id}}/current-version': Case(AN_AGENT, {'version': '2'}),
    f'DELETE {AGENTS}/{{agent_id}}/versions/{{version}}': Case(
        AN_AGENT | {'version': '2'}
    ),
    f'POST {V1}/agents/{{namespace}}/{{agent_id}}/inference': Case(
        {'namespace': '<namespace>', 'agent_id': '<agent_name>'},
        json=ASK
        | {'llm_inference_config_id': '<llm>', 'tool_names': ['<function_name>']},
        ignored=('function_name',),
    ),
    'POST /floware/v2/agents/{agent_id}/inference': [
        Case(
            AN_AGENT,
            params,
            json=ASK
            | {'llm_inference_config_id': '<llm>', 'tool_names': ['<function_name>']},
            # v2 always uses the agent's own model.
            ignored=('llm', 'function_name'),
        )
        for params in ({}, {'stream': 'true'})
    ],
    'POST /floware/v3/agents/{agent_id}/inference': Case(
        AN_AGENT,
        json=ASK
        | {'llm_inference_config_id': '<llm>', 'tool_names': ['<function_name>']},
        ignored=('function_name',),
    ),
    f'GET {WORKFLOWS}': [
        Case(),
        Case(params={'namespace': '<namespace>'}, ignored=('namespace',)),
    ],
    f'POST {WORKFLOWS}/{{name}}': [
        Case({'name': 'new-workflow'}, content=workflow()),
        Case({'name': 'new-workflow'}, content=workflow('<agent_ref>')),
        Case({'name': 'new-workflow'}, content=NESTED),
        Case({'name': 'new-workflow'}, content=routed('<bare_llm>')),
        Case(
            {'name': 'new-workflow'}, {'namespace': '<namespace>'}, content=workflow()
        ),
    ],
    f'POST {WORKFLOWS}:validate': [
        Case(content=workflow('<agent_ref>'), **LISTS_ERRORS),
        Case(content=NESTED, **LISTS_ERRORS),
    ],
    f'GET {WORKFLOWS}/{{workflow_id}}': Case(A_WORKFLOW),
    f'PUT {WORKFLOWS}/{{workflow_id}}': [
        Case(A_WORKFLOW, content=workflow('<agent_ref>')),
        Case(A_WORKFLOW, content=NESTED),
    ],
    f'DELETE {WORKFLOWS}/{{workflow_id}}': Case(A_WORKFLOW),
    f'GET {WORKFLOWS}/{{workflow_id}}/versions': Case(A_WORKFLOW),
    f'PATCH {WORKFLOWS}/{{workflow_id}}/current-version': Case(
        A_WORKFLOW, {'version': '2'}
    ),
    f'DELETE {WORKFLOWS}/{{workflow_id}}/versions/{{version}}': Case(
        A_WORKFLOW | {'version': '2'}
    ),
    f'POST {V1}/workflows/{{namespace}}/{{workflow_id}}/inference': Case(
        {'namespace': '<namespace>', 'workflow_id': '<workflow_name>'}, json=ASK
    ),
    'POST /floware/v2/workflows/{workflow_id}/inference': [
        Case(A_WORKFLOW, json=ASK),
        Case(A_WORKFLOW, {'listen_events': 'true'}, json=ASK),
    ],
    'POST /floware/v3/workflows/{workflow_id}/inference': Case(A_WORKFLOW, json=ASK),
    f'GET {V1}/tools/tool-details': Case(),
    f'GET {RUNS}': [Case(), Case(params={'entity_id': '<agent>'}, ignored=('agent',))],
    f'GET {RUNS}/{{execution_id}}': [
        Case({'execution_id': '<run>'}),
        Case({'execution_id': '<failed_run>'}, {'show_error': 'true'}),
    ],
    f'POST {RUNS}/{{execution_id}}/cancel': Case({'execution_id': '<new_run>'}),
    f'POST {RUNS}/{{execution_id}}/retry': Case({'execution_id': '<failed_run>'}),
    f'GET {LLMS}': Case(),
    f'POST {LLMS}': Case(
        json={
            'llm_model': 'gpt',
            'display_name': 'new llm',
            'api_key': 'key',
            'type': 'openai',
        }
    ),
    f'GET {LLMS}/{{config_id}}': [
        Case({'config_id': '<llm>'}),
        Case({'config_id': '<llm>'}, {'include_secrets': 'true'}, by_service=True),
    ],
    f'PATCH {LLMS}/{{config_id}}': Case(
        {'config_id': '<llm>'}, json={'display_name': 'renamed'}
    ),
    f'DELETE {LLMS}/{{config_id}}': Case({'config_id': '<llm>'}),
    f'POST {V1}/llm-inference/{{model_id}}/{{model_call_path:path}}': Case(
        {'model_id': '<llm>', 'model_call_path': 'v1/chat/completions'},
        json={
            'model': '<me>-model',
            'messages': [{'role': 'user', 'content': 'Hello'}],
        },
    ),
    f'GET {BOTS}': [
        Case(),
        Case(params={'namespace': '<namespace>'}, ignored=('namespace',)),
    ],
    f'POST {BOTS}': [
        Case(
            json={'name': 'new-bot', 'system_prompt': 'Chat', 'llm_config_id': '<llm>'}
        ),
        Case(
            json={
                'name': 'new-bot',
                'system_prompt': 'Chat',
                'llm_config_id': '<llm>',
                'namespace': '<namespace>',
            }
        ),
    ],
    f'GET {BOTS}/{{chatbot_id}}': Case({'chatbot_id': '<chatbot>'}),
    f'PATCH {BOTS}/{{chatbot_id}}': Case(
        {'chatbot_id': '<chatbot>'}, json={'llm_config_id': '<llm>'}
    ),
    f'DELETE {BOTS}/{{chatbot_id}}': Case({'chatbot_id': '<chatbot>'}),
    f'POST {BOTS}/{{chatbot_id}}/sessions': Case(
        {'chatbot_id': '<chatbot>'}, json={'title': 'New chat'}
    ),
    f'GET {CHATS}': [
        Case(),
        Case(params={'chatbot_id': '<chatbot>'}, ignored=('chatbot',)),
    ],
    f'GET {CHATS}/{{session_id}}': Case(A_CHAT),
    f'PATCH {CHATS}/{{session_id}}': Case(A_CHAT, json={'title': 'Renamed'}),
    f'DELETE {CHATS}/{{session_id}}': Case(A_CHAT),
    f'GET {CHATS}/{{session_id}}/messages': Case(A_CHAT),
    f'POST {CHATS}/{{session_id}}/messages': [
        Case(A_CHAT, json={'content': 'Hello'}),
        Case(A_CHAT, {'stream': 'true'}, json={'content': 'Hello'}),
    ],
    f'GET {V1}/guardrails/adapters': Case(exempt='A fixed list'),
    f'GET {V1}/guardrails/pii/entities': Case(exempt='A fixed list'),
    f'POST {V1}/guardrails/pii/preview': Case(exempt='Reads only the text it is sent'),
    f'POST {POLICIES}/preview': Case(
        exempt='Tries a policy that is sent, not a stored one'
    ),
    f'GET {POLICIES}': Case(),
    f'GET {POLICIES}/{{namespace}}': Case({'namespace': '<namespace>'}),
    f'PUT {POLICIES}/{{namespace}}': Case({'namespace': '<namespace>'}, json=A_POLICY),
    f'DELETE {POLICIES}/{{namespace}}': Case({'namespace': '<namespace>'}),
}


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_as_apple_about_zebra(route, case, world, database):
    await check(world, route, case, database)


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_without_a_header(route, case, world, database, apple_is_the_default):
    await check(world, route, case, database, HeaderlessCaller)
