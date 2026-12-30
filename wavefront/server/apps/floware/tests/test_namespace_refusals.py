"""How a refusal reaches the caller, and that every program reads the setting."""

import ast
import configparser
import importlib.util
from pathlib import Path

import pytest
from authz_module.enforcement import not_named, not_visible
from common_module.errors import ResourceNotFound
from fastapi import FastAPI
from fastapi.testclient import TestClient

SERVER = Path(__file__).resolve().parents[3]

# Load the module from its file: importing the floware.app package builds the DI
# container, which needs the full deployment environment.
_spec = importlib.util.spec_from_file_location(
    'floware_exception_handlers_for_refusals',
    SERVER / 'apps' / 'floware' / 'floware' / 'app' / 'exception_handlers.py',
)
_handlers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_handlers)


@pytest.mark.parametrize(
    'error, status, message',
    [
        (not_visible(), 404, 'Not found'),
        (not_named(), 400, 'header'),
        (ResourceNotFound('Agent not found: x'), 404, 'Agent not found: x'),
    ],
)
def test_each_refusal_has_its_status(error, status, message):
    app = FastAPI()
    _handlers.register_exception_handlers(app, is_dev=False)

    @app.get('/boom')
    async def boom():
        raise error

    response = TestClient(app, raise_server_exceptions=False).get('/boom')

    assert response.status_code == status
    assert message in response.json()['meta']['error']


# Their `except Exception` answers 500 or 400, or drops a tool, so a refusal has
# to be let through first. The functions named here do nothing that is refused.
CATCH_ALL = {
    'agents_module/services/agent_inference_service.py': {
        'stream_agent_inference',
    },
    # Deleting the files of something already deleted.
    'agents_module/services/agent_crud_service.py': {
        'delete_agent',
        '_delete_version_yaml',
    },
    'agents_module/services/workflow_crud_service.py': {
        'delete_workflow',
        '_delete_version_yaml',
    },
    'agents_module/services/workflow_inference_service.py': set(),
    'api_services_module/secrets/secret_controller.py': set(),
    'guardrails_module/controllers/guardrails_controller.py': {
        'list_pii_entities',
        'preview_pii_policy',
        '_effective_stream_mode',
    },
    'knowledge_base_module/controllers/rag_retreival_controller.py': set(),
    'llm_inference_config_module/controllers/inference_proxy_controller.py': set(),
    'llm_inference_config_module/controllers/llm_inference_config_controller.py': set(),
    'plugins_module/controllers/cloud_storage_controller.py': set(),
    'plugins_module/controllers/message_processor_controller.py': set(),
    'plugins_module/controllers/oauth_app_controller.py': set(),
    'tools_module/utils/api_service_tool_loader.py': set(),
    'voice_agents_module/controllers/voice_agent_controller.py': set(),
}


def swallowing(source):
    """Functions with an `except Exception` that would keep a refusal."""

    def names(handler):
        return {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)}

    found = set()
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Try):
                continue
            caught = set()
            for handler in node.handlers:
                if handler.type is None:
                    continue
                last = handler.body[-1]
                raises_again = isinstance(last, ast.Raise) and last.exc is None
                if (
                    'Exception' in names(handler)
                    and 'AccessDenied' not in caught
                    and not raises_again
                ):
                    found.add(function.name)
                caught |= names(handler)
    return found


@pytest.mark.parametrize('path', CATCH_ALL)
def test_a_refusal_passes_the_catch_all_handlers(path):
    source = (SERVER / 'modules' / path.split('/')[0] / path).read_text('utf-8')

    assert swallowing(source) == CATCH_ALL[path]


@pytest.mark.parametrize(
    'program',
    [
        'apps/floware/floware/server.py',
        'apps/floware/floware/app_migrations/context.py',
        'background_jobs/celery_worker/celery_worker/celery_app.py',
    ],
)
def test_every_program_installs_the_guard(program):
    calls = [
        node.func.id
        for node in ast.walk(ast.parse((SERVER / program).read_text('utf-8')))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert calls.count('start_enforcement') == 1


@pytest.mark.parametrize(
    'config',
    [
        'apps/floware/floware/config.ini',
        'apps/call_processing/call_processing/config.ini',
        'background_jobs/celery_worker/celery_worker/config.ini',
    ],
)
def test_enforcement_is_off_unless_asked_for(config):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(SERVER / config)

    assert parser['namespaces']['enforcement'] == '${NAMESPACE_ENFORCEMENT:off}'
