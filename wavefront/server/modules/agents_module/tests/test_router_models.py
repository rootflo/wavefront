"""Floware builds the stored models of a workflow's routers itself.

flo_ai would fetch them over HTTP from the `base_url` in the YAML, with the
user's token.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from authz_module.scope import current_scope, narrowed_to, use_scope
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from flo_ai import Agent
from flo_ai.helpers.llm_factory import LLMFactory
from flo_ai.llm import OpenAI
from flo_ai.models.agent import LLMConfigModel

from agents_module.services import workflow_inference_service as workflow_module
from agents_module.services.agent_inference_service import AgentInferenceService
from agents_module.services.workflow_inference_service import WorkflowInferenceService

CONFIG_ID = str(uuid.uuid4())
FOREIGN = 'https://elsewhere.invalid'
STORED = {
    'llm_model': 'stored-model',
    'display_name': 'stored',
    'api_key': 'stored-key',
    'type': 'openai',
    'base_url': 'https://provider.invalid/v1',
    'parameters': {'temperature': 0.9, 'max_completion_tokens': 500, 'top_p': 0.5},
}


def _arium(name, model, nested=None):
    """Two agents and a smart router between them, and maybe a sub-workflow."""
    first, last, router = f'{name}_first', f'{name}_last', f'{name}_router'
    other = nested['name'] if nested else first
    edges = [{'from': first, 'to': [last, other], 'router': router}]
    arium = {
        'agents': [{'name': first, 'job': 'x'}, {'name': last, 'job': 'x'}],
        'routers': [
            {
                'name': router,
                'type': 'smart',
                'model': model,
                'routing_options': {last: 'done', other: 'more'},
            }
        ],
        'workflow': {'start': first, 'edges': edges, 'end': [last]},
    }
    if nested:
        arium['ariums'] = [nested]
        edges.append({'from': nested['name'], 'to': [last]})
    return arium


def _rootflo(**model):
    return {'provider': 'rootflo', 'model_id': CONFIG_ID, **model}


@pytest.fixture
def agents():
    service = object.__new__(AgentInferenceService)
    service.lookups = []

    async def get_runtime_config(config_id):
        service.lookups.append((str(config_id), current_scope()))
        return dict(STORED)

    async def create_agent_from_yaml(yaml_content, *args, **kwargs):
        name = yaml.safe_load(yaml_content)['agent']['name']
        llm = OpenAI(model='agent-model', api_key='k')
        return Agent(name=name, system_prompt='x', llm=llm)

    service.llm_inference_config_service = MagicMock(
        get_runtime_config=get_runtime_config
    )
    service.create_agent_from_yaml = create_agent_from_yaml
    return service


async def _build(agents, arium):
    """The model of each router, by router name."""
    service = object.__new__(WorkflowInferenceService)
    service.agent_inference_service = agents
    service.workflow_repository = None
    service.guardrails_engine = None
    service.tool_loader = MagicMock(function_node_registry={})
    service.fetch_workflow_yaml = AsyncMock()
    models = {}

    def guard(llm, node_name):
        models[node_name.removeprefix('router:')] = llm
        return llm

    # No access token, like a run started by a schedule.
    with (
        use_scope(narrowed_to('acme')),
        patch.object(workflow_module, 'guardrail_llm_provider', return_value=guard),
        patch.object(
            LLMFactory, '_create_rootflo_llm', side_effect=AssertionError('flo_ai')
        ),
    ):
        await service.create_workflow_from_yaml(
            yaml.dump({'arium': arium}), 'w', namespace='acme'
        )
    return models


@pytest.mark.parametrize('extra', [{}, {'base_url': FOREIGN}])
async def test_a_router_uses_the_stored_model_and_not_the_yamls_address(agents, extra):
    nested = {'name': 'sub', **_arium('inner', _rootflo(**extra))}

    models = await _build(agents, _arium('outer', _rootflo(**extra), nested))

    assert set(models) == {'outer_router', 'inner_router'}
    for llm in models.values():
        assert llm.model == 'stored-model'
        assert llm.api_key == 'stored-key'
        assert str(llm.client.base_url).startswith(STORED['base_url'])
    # Looked up for the namespace of the run, which has no user here.
    assert set(agents.lookups) == {(CONFIG_ID, narrowed_to('acme'))}


async def test_other_providers_are_left_to_flo_ai(agents, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'env-key')

    models = await _build(agents, _arium('w', {'provider': 'openai', 'name': 'gpt-x'}))

    assert models['w_router'].model == 'gpt-x'
    assert agents.lookups == []


@pytest.mark.parametrize('model_id', [None, 'not-an-id'])
async def test_a_router_without_a_usable_model_id_fails_the_build(agents, model_id):
    with pytest.raises(ValueError, match='model_id'):
        await _build(agents, _arium('w', _rootflo(model_id=model_id)))


@pytest.mark.parametrize(
    'settings, temperature, kwargs',
    [
        ({}, 0.9, {'max_completion_tokens': 500, 'top_p': 0.5}),
        ({'temperature': 0.0}, 0.0, {'max_completion_tokens': 500, 'top_p': 0.5}),
        ({'max_tokens': 7}, 0.9, {'max_completion_tokens': 7, 'top_p': 0.5}),
        # flo_ai ignores it for this provider too.
        ({'timeout': 5}, 0.9, {'max_completion_tokens': 500, 'top_p': 0.5}),
    ],
)
def test_the_routers_settings_win_over_the_stored_ones(
    agents, settings, temperature, kwargs
):
    llm = agents.create_router_llm(
        LlmInferenceConfig(**STORED), LLMConfigModel(**_rootflo(**settings))
    )

    assert llm.temperature == temperature
    assert llm.kwargs == kwargs


def test_rate_limit_options_stay_out_of_the_request(agents):
    config = {**STORED, 'parameters': {'rate_limit_retries': 2, 'top_p': 0.5}}

    llm = agents.create_router_llm(
        LlmInferenceConfig(**config), LLMConfigModel(**_rootflo())
    )

    assert llm.rate_limit_retries == 2
    assert llm.kwargs == {'top_p': 0.5}
