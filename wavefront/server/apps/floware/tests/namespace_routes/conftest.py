"""One app for each file here, and a filled database for each test."""

from uuid import uuid4

import namespace_app
import pytest
import sqlalchemy as sa
from flo_testing.db import (
    TEMPLATE_DATABASE,
    _database_url,
    _run_admin_statements,
)
from floware.authorization import namespace_scope
from namespace_seeds import A, B, documents, namespace_id, seed
from namespaces_module import enforcement
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

SEEDED = 'two_namespaces'


@pytest.fixture(scope='module')
def floware():
    with namespace_app.floware() as app:
        yield app


@pytest.fixture(scope='session')
def make_template(postgres_template):
    """Makes a database to copy for each test, and answers with its name."""

    def make(name, fill):
        _run_admin_statements(
            postgres_template,
            f'DROP DATABASE IF EXISTS {name}',
            f'CREATE DATABASE {name} TEMPLATE {TEMPLATE_DATABASE}',
        )
        engine = sa.create_engine(_database_url(postgres_template, name))
        with engine.begin() as connection:
            fill(connection)
        engine.dispose()
        return name

    return make


@pytest.fixture(scope='session')
def seeded_database(make_template):
    """One of everything for each of the two namespaces."""
    return make_template(SEEDED, seed)


@pytest.fixture
async def database(postgres_template, seeded_database):
    name = f'test_{uuid4().hex}'
    _run_admin_statements(
        postgres_template, f'CREATE DATABASE {name} TEMPLATE {seeded_database}'
    )
    engine = create_async_engine(_database_url(postgres_template, name))
    yield engine
    await engine.dispose()
    _run_admin_statements(postgres_template, f'DROP DATABASE IF EXISTS {name}')


@pytest.fixture
def mode():
    return 'enforce'


@pytest.fixture
def files():
    return documents(A) | documents(B)


@pytest.fixture
async def world(floware, database, mode, files):
    enforcement.start_enforcement(mode)
    async with namespace_app.running(
        floware, async_sessionmaker(autocommit=False, bind=database), files
    ) as world:
        yield world
    enforcement.start_enforcement('off')


@pytest.fixture
def apple_is_the_default(monkeypatch):
    """What a request without a header is for."""
    monkeypatch.setattr(namespace_scope, 'DEFAULT_NAMESPACE', namespace_id(A))
