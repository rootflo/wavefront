"""Functions run for their own namespace; the email OAuth callback, which has no
caller, runs for the whole deployment."""

import json
from types import SimpleNamespace

import pytest
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
)
from common_module.response_formatter import ResponseFormatter
from plugins_module.controllers.email_connection_controller import (
    email_oauth_callback,
)
from plugins_module.controllers.message_processor_controller import (
    ExecuteMessageProcessorPayload,
    execute_message_processor,
)

FUNCTION_YAML = """
type: javascript
function: {code: 'export default () => 1'}
input_schema: {required: []}
"""


@pytest.mark.parametrize('caller', [whole_deployment(), narrowed_to('other')])
async def test_a_function_runs_for_its_namespace(caller):
    seen = []

    async def get(**kwargs):
        return SimpleNamespace(namespace_id='acme')

    async def get_yaml(processor):
        return FUNCTION_YAML

    async def execute(**kwargs):
        seen.append(current_scope())
        return 1

    with use_scope(caller):
        response = await execute_message_processor(
            processor_id='p1',
            payload=ExecuteMessageProcessorPayload(input_data={}),
            response_formatter=ResponseFormatter(),
            processor_service=SimpleNamespace(
                get_message_processor=get,
                get_message_processor_yaml_content=get_yaml,
                execute_message_processor=execute,
            ),
        )

    assert json.loads(response.body)['data']['result'] == 1
    assert seen == [narrowed_to('acme')]


async def test_the_oauth_callback_covers_the_whole_deployment():
    seen = []

    async def complete_oauth(state, code):
        seen.append(current_scope())
        raise ValueError('stop here')

    response = await email_oauth_callback(
        state='s',
        code='c',
        email_connection_service=SimpleNamespace(complete_oauth=complete_oauth),
        response_formatter=ResponseFormatter(),
        config={},
    )

    assert response.status_code == 400
    assert seen == [whole_deployment()]
    assert current_scope() is None
