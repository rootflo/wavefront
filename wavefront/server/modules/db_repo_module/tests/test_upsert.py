"""`upsert` saves through the session, so the namespace checks see the row."""

import pytest
from db_repo_module.models.config import Config
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from sqlalchemy import event
from sqlalchemy.orm import Session


@pytest.fixture
def repository(db_client):
    return SQLAlchemyRepository(model=Config, db_client=db_client)


@pytest.fixture
def flushed():
    seen = []

    def record(session, _context, _instances):
        seen.extend([*session.new, *session.dirty])

    event.listen(Session, 'before_flush', record)
    yield seen
    event.remove(Session, 'before_flush', record)


async def test_creates_then_updates_through_the_session(repository, flushed):
    await repository.upsert({'key': 'k'}, value={'n': 1})
    await repository.upsert({'key': 'k'}, value={'n': 2})

    assert len(flushed) == 2
    saved = await repository.find()
    assert [(row.key, row.value) for row in saved] == [('k', {'n': 2})]


async def test_saving_the_same_values_still_counts_as_an_update(repository):
    await repository.upsert({'key': 'k'}, value={'n': 1})
    before = await repository.find_one(key='k')

    await repository.upsert({'key': 'k'}, value={'n': 1})

    after = await repository.find_one(key='k')
    assert after.updated_at > before.updated_at
    assert after.created_at == before.created_at
