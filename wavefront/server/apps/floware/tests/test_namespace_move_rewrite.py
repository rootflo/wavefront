"""Changing the names in a workflow's YAML, and nothing else in it."""

import pytest
import yaml

from agents_module.utils.entity_model import AGENT, WORKFLOW
from floware.namespace_move.rewrite import CannotRewrite, rewrite_names

AGENTS = {AGENT: {'a/triage': 'b/triage'}}
WORKFLOWS = {WORKFLOW: {'a/triage': 'b/triage'}}

# Every place a name can stand. NAME is an agent's, FLOW a workflow's, and KEEP
# looks like either and is neither.
EVERYWHERE = """\
# KEEP and why
metadata:
  description: Calls KEEP
arium:
  agents:
    - name: NAME   # the first one
    - {name: "NAME", input_filter: ['NAME', KEEP2]}
    - name: helper
      job: Ask KEEP
      role: KEEP
      input_filter:
        - NAME
  function_nodes:
    - name: KEEP
      function_name: KEEP
      input_filter: [NAME]
      prefilled_params: {agent: KEEP}
  ariums:
    - name: FLOW
      inherit_variables: true
      input_filter: [NAME]
    - name: FLOW
      agents: null
    - name: KEEP
      agents:
        - name: NAME
      ariums:
        - name: FLOW
      iterators:
        - name: each
          execute_node: NAME
      workflow:
        start: NAME
        edges:
          - from: NAME
            to: [NAME, end]
        end: [NAME]
  iterators:
    - name: KEEP
      execute_node: NAME
      input_filter: [NAME]
  foreach_nodes:
    - name: KEEP
      execute_node: NAME
  routers:
    - name: KEEP
      type: smart
      routing_options:
        NAME: Ask KEEP
      settings:
        context_description: KEEP
        planner_agent: NAME
        executor_agent: NAME
        reviewer_agent: NAME
    - name: other
      type: task_classifier
      task_categories:
        NAME: {description: KEEP, keywords: [KEEP]}
      routing_logic: {NAME: KEEP}
      agents: {NAME: KEEP}
      flow_pattern: [NAME, NAME]
      field: KEEP
      routes:
        KEEP: NAME
      default: NAME
  workflow:
    start: NAME
    edges:
      - from: NAME
        to:
          - NAME
        router: KEEP
    end:
      - NAME
"""


def everywhere(agent, workflow, neither='a/triage'):
    text = EVERYWHERE.replace('KEEP2', 'a/triager')
    return (
        text.replace('NAME', agent).replace('FLOW', workflow).replace('KEEP', neither)
    )


def test_an_agent_and_a_workflow_of_the_same_name():
    text = everywhere('a/triage', 'a/triage')

    assert rewrite_names(text, AGENTS) == everywhere('b/triage', 'a/triage')
    assert rewrite_names(text, WORKFLOWS) == everywhere('a/triage', 'b/triage')
    both = {**AGENTS, **WORKFLOWS}
    assert rewrite_names(text, both) == everywhere('b/triage', 'b/triage')
    assert rewrite_names(text, {}) == text


def test_versions():
    text = everywhere('a/triage@2', 'a/triage@13')
    both = {**AGENTS, **WORKFLOWS}
    assert rewrite_names(text, both) == everywhere('b/triage@2', 'b/triage@13')


def arium(agent):
    return f'arium:\n  agents:\n    - name: {agent}\n'


@pytest.mark.parametrize(
    'written, expected',
    [
        ("'a/triage'", "'b/triage'"),
        ('"a/triage"  # why', '"b/triage"  # why'),
        ('&one a/triage', '&one b/triage'),
        ('!!str a/triage', '!!str b/triage'),
        ('|-\n        a/triage', '|-\n        b/triage'),
        # Only similar.
        ('a/triage2', 'a/triage2'),
        ('aa/triage', 'aa/triage'),
        ('a/triage/x', 'a/triage/x'),
        ('triage', 'triage'),
        ('{is: a/triage}', '{is: a/triage}'),
    ],
)
def test_ways_to_write_a_name(written, expected):
    assert rewrite_names(arium(written), AGENTS) == arium(expected)


def test_layout_stays():
    text = (
        '\ufeff---\r\narium: {agents: [ {name:   a/triage} ]}\r\n\r\n# é 🙂\r\n...\r\n'
    )
    assert rewrite_names(text, AGENTS) == text.replace('a/triage', 'b/triage')


def test_an_alias_and_a_merged_mapping_are_changed_once():
    text = """\
defaults: &shared
  name: &who a/triage
  input_filter: [*who]
arium:
  agents:
    - <<: *shared
    - <<: [*shared]
      name: *who
  workflow:
    start: *who
"""
    changed = rewrite_names(text, AGENTS)
    assert changed == text.replace('a/triage', 'b/triage')
    assert yaml.safe_load(changed)['arium']['workflow']['start'] == 'b/triage'


@pytest.mark.parametrize(
    'text, reason',
    [
        # Not there as written.
        (arium(r'"a\/triage"'), 'not written out'),
        (arium(r'"\x61/triage"'), 'not written out'),
        (arium('!<a/triage> a/triage'), 'not written out'),
        (
            'arium: {routers: [{agents: {a/triage: one, b/triage: two}}]}',
            'there already',
        ),
        ('arium: [', 'ParserError'),
        ('one: 1\n---\ntwo: 2', 'ComposerError'),
    ],
)
def test_when_it_cannot(text, reason):
    with pytest.raises(CannotRewrite) as refused:
        rewrite_names(text, AGENTS)
    assert reason in str(refused.value)
    assert 'triage' not in str(refused.value)


def test_a_namespace_that_does_not_fit_in_there():
    names = {AGENT: {'a/triage': 'b: c/triage'}}
    with pytest.raises(CannotRewrite):
        rewrite_names(arium('a/triage'), names)
    assert rewrite_names(arium('"a/triage"'), names) == arium('"b: c/triage"')


# Where a configuration is fetched. WHOSE is its namespace, and KEEP looks like it.
SETTINGS = """\
agent:
  name: KEEP
  tools:
    - fetch_configuration
    - name: fetch_configuration  # KEEP
      prefilled_params: {namespace: WHOSE, key: limits}
    - name: fetch_configuration
      prefilled_params: {namespace: WHOSE, key: "{{key}}"}
    - name: fetch_configuration
      prefilled_params: {namespace: KEEP, key: other}
    - name: fetch_configuration
      prefilled_params: {key: limits}
    - name: other_tool
      prefilled_params: {namespace: KEEP, key: limits}
"""
IN_A_WORKFLOW = """\
arium:
  agents:
    - name: x
      tools:
        - name: fetch_configuration
          prefilled_params: {namespace: WHOSE, key: limits}
  function_nodes:
    - name: KEEP
      function_name: fetch_configuration
      prefilled_params:
        namespace: "WHOSE"
        key: limits
  ariums:
    - name: inner
      function_nodes:
        - {function_name: fetch_configuration, prefilled_params: {namespace: WHOSE, key: limits}}
"""
CODE = """\
function:
  name: KEEP
  code: |
    // KEEP
    const key = 'limits';
    surfboard.configuration.get('WHOSE', 'limits');
    surfboard.configuration.get( "WHOSE" , key );
    surfboard?.configuration?.get(`WHOSE`, input.key);
    surfboard.configuration.get('KEEP', 'other');
    surfboard.configuration.get(namespace, 'limits');
    surfboard.datasource.insert('KEEP', 'limits');
"""


@pytest.mark.parametrize('text', [SETTINGS, IN_A_WORKFLOW, CODE])
def test_the_namespace_of_a_configuration(text):
    settings = {('a', 'limits'): 'pear', ('a', None): 'pear'}
    text = text.replace('KEEP', 'a')

    changed = rewrite_names(text.replace('WHOSE', 'a'), {}, settings)

    assert changed == text.replace('WHOSE', 'pear')
    assert rewrite_names(changed, {}, {('a', 'x'): 'pear'}) == changed


@pytest.mark.parametrize(
    'written, changed',
    [
        (r'"get: surfboard.configuration.get(\"a\", \"k\")"', None),
        (
            "'surfboard.configuration.get(''a'', ''k'')'",
            None,
        ),
        (
            "\"surfboard.configuration.get('a', 'k')\"",
            "\"surfboard.configuration.get('pear', 'k')\"",
        ),
    ],
)
def test_code_that_yaml_escapes(written, changed):
    """Refused, not left as it was: it would read the original's."""
    text = 'function: {code: %s}\n'
    if changed is None:
        with pytest.raises(CannotRewrite):
            rewrite_names(text % written, {}, {('a', 'k'): 'pear'})
    else:
        rewritten = rewrite_names(text % written, {}, {('a', 'k'): 'pear'})
        assert rewritten == text % changed


@pytest.mark.parametrize('text', ['', 'null', '[]', 'arium:', 'arium: {agents: 3}'])
def test_nothing_in_it(text):
    assert rewrite_names(text, AGENTS) == text
