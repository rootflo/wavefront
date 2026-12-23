from pathlib import Path

import yaml

COMPOSE_SAMPLE = Path(__file__).resolve().parents[5] / 'docker-compose.sample.yml'


def test_compose_sample_runs_uvicorn_without_the_file_watcher():
    """server.py reloads on file changes unless APP_ENV is production, and the
    sample runs with APP_ENV=self-hosted, so it has to start uvicorn itself."""
    compose = yaml.safe_load(COMPOSE_SAMPLE.read_text())
    service = compose['services']['inference_app']

    command = service.get('command')
    assert command is not None, 'runs the image default, python server.py'
    assert command[:4] == ['/app/.venv/bin/python', '-m', 'uvicorn', 'server:app']
    assert '--port=8003' in command
    assert '--reload' not in command
    assert service.get('working_dir') == '/app/apps/inference_app/inference_app'
