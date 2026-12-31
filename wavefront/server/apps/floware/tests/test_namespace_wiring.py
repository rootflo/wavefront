"""The real container hands on the bucket name, which the namespace checks need.

It is easy to lose without an error: then no datasource matches it.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

DI = Path(__file__).resolve().parents[1] / 'floware' / 'di'


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, DI / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def container(monkeypatch):
    # Loaded by path: importing the floware.di package starts logging and
    # telemetry, and needs the full deployment environment.
    package = ModuleType('floware.di')
    monkeypatch.setitem(sys.modules, 'floware.di', package)
    monkeypatch.setitem(sys.modules, 'floware.di.helpers', _load('helpers'))
    return _load('application_container').ApplicationContainer()


def test_the_bucket_name_reaches_the_file_checks(container):
    container.config.from_dict({'storage': {'application_bucket': 'own'}})

    assert container.plugins.config.storage.application_bucket() == 'own'
    knowledge_base = container.knowledge_base.config()
    assert knowledge_base['storage']['application_bucket'] == 'own'
