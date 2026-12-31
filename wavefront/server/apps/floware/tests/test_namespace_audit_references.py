"""What the namespace audit finds in each kind of stored document."""

import json

import pytest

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
)
from agents_module.utils.entity_references import (
    AGENT_YAML,
    API_SERVICE_YAML,
    FUNCTION_YAML,
    JOB_PAYLOAD,
    TEXT,
    WORKFLOW_YAML,
    Document,
    extract,
    tool_id_parameters,
)

ID_1 = '11111111-1111-4111-8111-111111111111'
ID_2 = '22222222-2222-4222-8222-222222222222'
SOURCE = Entity(WORKFLOW, 'source', 'source', 'a')
TOOLS = tool_id_parameters()


def found(text, format):
    extraction = extract(Document(SOURCE, 'doc', text, format), TOOLS)
    assert extraction.errors == []
    return [(r.kind, r.key, r.path) for r in extraction.references]


def errors(text, format):
    return extract(Document(SOURCE, 'doc', text, format), TOOLS).errors


def test_the_real_registry_names_the_arguments_that_hold_ids():
    assert TOOLS['datasource_execute_query'] == ('datasource_id',)
    assert TOOLS['send_email'] == ('connection_id',)
    assert TOOLS['trigger_api_service'] == ('api_service_id',)
    assert TOOLS['trigger_message_processor'] == ('message_processor_id',)
    assert TOOLS['message_processor'] == ('message_processor_id',)
    assert TOOLS['passthrough'] == ()
    assert 'fetch_configuration' in TOOLS


def test_workflow_references_at_any_depth():
    text = """
arium:
  agents:
    - name: b/helper@3
    - name: inline
      job: Do it
  ariums:
    - name: b/sub@2
    - name: nested
      workflow: {start: x}
      ariums:
        - name: deeper
          agents:
            - name: c/deep
"""
    assert found(text, WORKFLOW_YAML) == [
        (AGENT, 'b/helper', 'arium.agents[0].name'),
        (WORKFLOW, 'b/sub', 'arium.ariums[0].name'),
        (AGENT, 'c/deep', 'arium.ariums[1].ariums[0].agents[0].name'),
    ]
    versions = [
        r.version
        for r in extract(Document(SOURCE, 'doc', text, WORKFLOW_YAML), TOOLS).references
    ]
    assert versions == [3, 2, None]


def test_function_nodes():
    text = f"""
arium:
  function_nodes:
    - name: query
      function_name: datasource_execute_query
      prefilled_params: {{datasource_id: {ID_1}, query_id: q}}
    - name: run
      function_name: trigger_message_processor
      prefilled_params: {{message_processor_id: {ID_2}}}
    - name: rules
      function_name: fetch_configuration
      prefilled_params: {{namespace: b, key: limits}}
    - name: call
      function_name: trigger_api_service
      prefilled_params: {{api_service_id: crm, api_id: get}}
    - name: pass
      function_name: passthrough
"""
    path = 'arium.function_nodes[{}].prefilled_params{}'
    assert found(text, WORKFLOW_YAML) == [
        (DATASOURCE, ID_1, path.format(0, '.datasource_id')),
        (FUNCTION, ID_2, path.format(1, '.message_processor_id')),
        (CONFIGURATION, 'b/limits', path.format(2, '')),
        (API_SERVICE, 'crm', path.format(3, '.api_service_id')),
    ]


@pytest.mark.parametrize(
    'function_name, params, kind',
    [
        ('datasource_execute_query', '{query_id: q}', DATASOURCE),
        ('datasource_execute_query', '{datasource_id: "{{ds}}"}', DATASOURCE),
        ('trigger_message_processor', '{}', FUNCTION),
        ('send_email', '{}', EMAIL_CONNECTION),
        ('trigger_api_service', '{api_service_id: "{{service}}"}', API_SERVICE),
        ('fetch_configuration', '{namespace: b}', CONFIGURATION),
        ('fetch_configuration', '{namespace: "{{ns}}", key: k}', CONFIGURATION),
    ],
)
def test_values_from_the_run_are_unresolved(function_name, params, kind):
    text = f"""
arium:
  function_nodes:
    - {{name: n, function_name: {function_name}, prefilled_params: {params}}}
"""
    assert [(k, key) for k, key, _ in found(text, WORKFLOW_YAML)] == [(kind, None)]


def test_agent_tools_and_model():
    text = f"""
agent:
  name: helper
  model: {{provider: rootflo, model_id: {ID_1}}}
  tools:
    - name: score_claim
    - crm_get
    - name: datasource_execute_query
      name_override: lookup
      prefilled_params: {{datasource_id: {ID_2}}}
"""
    assert found(text, AGENT_YAML) == [
        (TOOL, 'score_claim', 'agent.tools[0].name'),
        (TOOL, 'crm_get', 'agent.tools[1].name'),
        (DATASOURCE, ID_2, 'agent.tools[2].prefilled_params.datasource_id'),
        (LLM_CONFIG, ID_1, 'agent.model.model_id'),
    ]


def test_the_tool_that_the_console_writes():
    """By its name, which finds what it looks like, and by its id, which runs."""
    text = f"""
agent:
  tools:
    - name: score_claim
      prefilled_params: {{message_processor_id: {ID_1}, message: Hello}}
    - name: crm_get
      prefilled_params: {{api_service_id: crm, api_id: get, api_version: v1}}
"""
    path = 'agent.tools[{}].prefilled_params.{}'
    assert found(text, AGENT_YAML) == [
        (TOOL, 'score_claim', 'agent.tools[0].name'),
        (FUNCTION, ID_1, path.format(0, 'message_processor_id')),
        (TOOL, 'crm_get', 'agent.tools[1].name'),
        (API_SERVICE, 'crm', path.format(1, 'api_service_id')),
    ]


def test_what_a_tool_of_ones_own_calls_its_arguments():
    """It can use these words for something else. Only their ids are looked up."""
    text = f"""
agent:
  tools:
    - name: crm_sync
      prefilled_params: {{api_service_id: crm, connection_id: {ID_1}, datasource_id: x}}
"""
    assert found(text, AGENT_YAML) == [
        (TOOL, 'crm_sync', 'agent.tools[0].name'),
        (API_SERVICE, 'crm', 'agent.tools[0].prefilled_params.api_service_id'),
        (None, ID_1, 'line 5'),
    ]


def test_inline_agents_in_a_workflow():
    text = f"""
arium:
  agents:
    - name: one
      job: Do it
      model: {{provider: rootflo, model_id: {ID_1}}}
      tools: [{{name: score_claim}}]
    - name: two
      yaml_config: |
        agent:
          tools: [{{name: crm_get}}]
          model: {{provider: rootflo, model_id: {ID_2}}}
"""
    references = found(text, WORKFLOW_YAML)
    assert (TOOL, 'score_claim', 'arium.agents[0].tools[0].name') in references
    assert (LLM_CONFIG, ID_1, 'arium.agents[0].model.model_id') in references
    embedded = 'arium.agents[1].yaml_config.agent'
    assert (TOOL, 'crm_get', f'{embedded}.tools[0].name') in references
    assert (LLM_CONFIG, ID_2, f'{embedded}.model.model_id') in references


def test_other_providers_models_are_not_llm_configs():
    text = 'agent: {name: a, model: {provider: openai, model_id: gpt-5}}'
    assert found(text, AGENT_YAML) == []


def function(code):
    return json.dumps({'function': {'code': code}})


@pytest.mark.parametrize(
    'code, expected',
    [
        ("surfboard.configuration.get('b', 'limits')", (CONFIGURATION, 'b/limits')),
        ('context.surfboard.configuration.get("b", `k`)', (CONFIGURATION, 'b/k')),
        (
            "const NS = 'b';\nsurfboard.configuration.get(NS, 'k')",
            (CONFIGURATION, 'b/k'),
        ),
        ("surfboard.configuration.get(input.ns, 'k')", (CONFIGURATION, None)),
        ("surfboard.configuration.get('b', `k-${id}`)", (CONFIGURATION, None)),
        ("surfboard.configuration.get('b')", (CONFIGURATION, None)),
        (f"surfboard.datasource.insert('{ID_1}', 't', rows)", (DATASOURCE, ID_1)),
        (
            f"const DS = '{ID_1}';\nsurfboard.datasource.executeQuery(DS, 'q')",
            (DATASOURCE, ID_1),
        ),
        ('surfboard.datasource.update(input.ds, t, change)', (DATASOURCE, None)),
        (
            "const DS = 'x';\nconst DS = 'y';\nsurfboard.datasource.delete(DS, t, f)",
            (DATASOURCE, None),
        ),
    ],
)
def test_function_code(code, expected):
    typed = [r[:2] for r in found(function(code), FUNCTION_YAML) if r[0] is not None]
    assert typed == [expected]


def test_function_code_location_is_a_line_of_the_code():
    code = "const a = 1;\n\nsurfboard.configuration.get('b', 'k')"
    assert found(function(code), FUNCTION_YAML) == [
        (CONFIGURATION, 'b/k', 'function.code line 3')
    ]


def test_api_service_secrets():
    text = 'service:\n  auth:\n    token: Bearer ${secrets.CRM_TOKEN}\n'
    assert found(text, API_SERVICE_YAML) == [(SECRET, 'CRM_TOKEN', 'line 3')]


def test_job_payload():
    payload = {
        'datasource_id': ID_1,
        'email_connection_id': ID_2,
        'queries': [{'query_id': 'q'}, {'query_id': 'r', 'datasource_id': ID_2}],
    }
    assert found(json.dumps(payload), JOB_PAYLOAD) == [
        (DATASOURCE, ID_1, 'datasource_id'),
        (EMAIL_CONNECTION, ID_2, 'email_connection_id'),
        (DATASOURCE, ID_2, 'queries[1].datasource_id'),
    ]


def test_ids_in_free_text_have_no_kind():
    text = f'Use {ID_1.upper()}.\nNot x{ID_2} or crm.'
    assert found(text, TEXT) == [(None, ID_1, 'line 1')]


@pytest.mark.parametrize(
    'text',
    [
        'agent: [TOP-SECRET',
        'just TOP-SECRET text',
        'agent: {when: 2024-13-45, note: TOP-SECRET}',
    ],
)
def test_unreadable_yaml_is_an_error_that_does_not_quote_it(text):
    reported = errors(text, AGENT_YAML)
    assert len(reported) == 1
    assert 'TOP-SECRET' not in reported[0]


def test_ids_are_still_found_in_unreadable_yaml():
    text = f'agent: [{ID_1}'
    extraction = extract(Document(SOURCE, 'doc', text, AGENT_YAML), TOOLS)
    assert [r.key for r in extraction.references] == [ID_1]
    assert extraction.errors


@pytest.mark.parametrize('format', [AGENT_YAML, WORKFLOW_YAML, FUNCTION_YAML])
@pytest.mark.parametrize(
    'text',
    [
        '{agent: 1, arium: 1, function: 1}',
        '{agent: {tools: 5}, arium: {agents: x, ariums: [1]}, function: {code: 7}}',
        '{agent: {tools: [{name: 3}]}, arium: {agents: [{name: 3}]}, function: []}',
    ],
)
def test_oddly_shaped_yaml_does_not_break_the_audit(text, format):
    assert found(text, format) == []
