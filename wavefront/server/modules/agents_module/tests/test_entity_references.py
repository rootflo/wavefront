"""Tests for how references are read out of workflow YAML, above all with aliases."""

import pytest

from agents_module.utils.entity_model import (
    AGENT,
    CONFIGURATION,
    LLM_CONFIG,
    WORKFLOW,
    Entity,
)
from agents_module.utils.entity_references import (
    WORKFLOW_YAML,
    Document,
    Extraction,
    extract,
    tool_id_parameters,
)

SOURCE = Entity(WORKFLOW, 'source', 'source', 'a')
MODEL_ID = '11111111-1111-1111-1111-111111111111'
MODEL = f'{{provider: rootflo, model_id: {MODEL_ID}}}'


def _extract(text: str) -> Extraction:
    return extract(Document(SOURCE, 'doc', text, WORKFLOW_YAML), tool_id_parameters())


def _found(extraction: Extraction) -> list:
    """Without what was only found by searching the text."""
    return [
        (reference.kind, reference.path, reference.key)
        for reference in extraction.references
        if reference.kind is not None
    ]


def _model_id(number: int) -> str:
    return f'00000000-0000-0000-0000-{number:012d}'


def _anchors(key: str, bottom: str, step: str, levels: int) -> str:
    """A list of anchors, each made from the one before by ``step``."""
    lines = [f'{key}:', f'  - &n0 {bottom}']
    lines += [
        f'  - &n{level} {step.format(previous=f"*n{level - 1}")}'
        for level in range(1, levels)
    ]
    return '\n'.join(lines) + '\n'


def test_doubling_aliases_report_a_model_once():
    text = _anchors('levels', MODEL, '[{previous}, {previous}]', 60)

    extraction = _extract(text)

    assert _found(extraction) == [(LLM_CONFIG, 'levels[0].model_id', MODEL_ID)]
    assert extraction.errors == []


def test_a_mapping_that_contains_itself():
    extraction = _extract(f'metadata: &loop {{self: *loop}}\nmodel: {MODEL}\n')

    assert _found(extraction) == [(LLM_CONFIG, 'model.model_id', MODEL_ID)]
    assert extraction.errors == []


def test_a_long_chain_of_aliases():
    # A repeated key keeps its last value, so the only way to the model is down
    # the whole chain.
    lines = [f'chain: &n0 {MODEL}']
    lines += [f'chain: &n{level} {{x: *n{level - 1}}}' for level in range(1, 3000)]

    extraction = _extract('\n'.join(lines))

    path = 'chain' + '.x' * 2999 + '.model_id'
    assert _found(extraction) == [(LLM_CONFIG, path, MODEL_ID)]
    assert extraction.errors == []


@pytest.mark.parametrize(
    'step, levels, path',
    [
        ('{{ariums: [{previous}, {previous}]}}', 60, 'arium' + '.ariums[0]' * 60),
        ('{{ariums: [{previous}]}}', 3000, 'arium' + '.ariums[0]' * 3000),
    ],
    ids=['doubling', 'deep'],
)
def test_nested_ariums_made_of_aliases(step, levels, path):
    text = _anchors('levels', '{agents: [{name: a/agent}]}', step, levels)
    text += f'arium: {{ariums: [*n{levels - 1}]}}\n'

    extraction = _extract(text)

    agents = [ref for ref in _found(extraction) if ref[0] == AGENT]
    assert agents == [(AGENT, f'{path}.agents[0].name', 'a/agent')]
    assert extraction.errors == []


def test_an_arium_that_contains_itself():
    extraction = _extract(
        'arium: &loop\n  agents: [{name: a/agent}]\n  ariums: [*loop, *loop]\n'
    )

    assert _found(extraction) == [(AGENT, 'arium.agents[0].name', 'a/agent')]
    assert extraction.errors == []


def test_equal_model_blocks_are_both_reported():
    extraction = _extract(f'first: {MODEL}\nsecond: {MODEL}\n')

    assert _found(extraction) == [
        (LLM_CONFIG, 'first.model_id', MODEL_ID),
        (LLM_CONFIG, 'second.model_id', MODEL_ID),
    ]


def test_references_come_in_document_order():
    text = f"""
arium:
  agents:
    - name: a/first
    - name: a/second
  function_nodes:
    - function_name: fetch_configuration
      prefilled_params: {{namespace: a, key: one}}
  ariums:
    - name: inner
      agents:
        - name: a/third
      ariums:
        - name: deepest
          agents:
            - name: a/fourth
        - name: a/deep-sub
      function_nodes:
        - function_name: fetch_configuration
          prefilled_params: {{namespace: a, key: two}}
    - name: a/sub
    - name: last
      agents:
        - name: a/fifth
models:
  child: {{provider: rootflo, model_id: {_model_id(1)}}}
  provider: rootflo
  model_id: {_model_id(2)}
after: [{{provider: rootflo, model_id: {_model_id(3)}}}]
"""

    assert _found(_extract(text)) == [
        (AGENT, 'arium.agents[0].name', 'a/first'),
        (AGENT, 'arium.agents[1].name', 'a/second'),
        (CONFIGURATION, 'arium.function_nodes[0].prefilled_params', 'a/one'),
        (AGENT, 'arium.ariums[0].agents[0].name', 'a/third'),
        (CONFIGURATION, 'arium.ariums[0].function_nodes[0].prefilled_params', 'a/two'),
        (AGENT, 'arium.ariums[0].ariums[0].agents[0].name', 'a/fourth'),
        (WORKFLOW, 'arium.ariums[0].ariums[1].name', 'a/deep-sub'),
        (WORKFLOW, 'arium.ariums[1].name', 'a/sub'),
        (AGENT, 'arium.ariums[2].agents[0].name', 'a/fifth'),
        (LLM_CONFIG, 'models.model_id', _model_id(2)),
        (LLM_CONFIG, 'models.child.model_id', _model_id(1)),
        (LLM_CONFIG, 'after[0].model_id', _model_id(3)),
    ]


def test_every_embedded_config_is_walked():
    agents = ''.join(
        f'    - name: agent-{number}\n'
        f"      yaml_config: 'model: {{provider: rootflo, "
        f"model_id: {_model_id(number)}}}'\n"
        for number in range(20)
    )

    extraction = _extract(f'arium:\n  agents:\n{agents}')

    assert _found(extraction) == [
        (
            LLM_CONFIG,
            f'arium.agents[{number}].yaml_config.model.model_id',
            _model_id(number),
        )
        for number in range(20)
    ]
    assert extraction.errors == []


def test_an_aliased_sub_workflow_reference_is_reported_twice():
    extraction = _extract('arium:\n  ariums: [&sub {name: a/sub}, *sub]\n')

    assert _found(extraction) == [
        (WORKFLOW, 'arium.ariums[0].name', 'a/sub'),
        (WORKFLOW, 'arium.ariums[1].name', 'a/sub'),
    ]
