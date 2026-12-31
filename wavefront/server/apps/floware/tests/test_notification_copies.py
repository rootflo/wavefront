"""A notification of a datasource that two namespaces have under one id."""

import uuid

import pytest
from authz_module import enforcement
from authz_module.scope import narrowed_to, use_scope
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.notification_users import NotificationUser
from db_repo_module.models.notifications import Notification
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from floware.services.notification_service import NotificationService
from flo_testing.db import insert_minimal_row


@pytest.fixture(autouse=True)
def enforce():
    enforcement.configure('enforce')
    yield
    enforcement.configure('off')


async def test_an_old_one_is_of_whose_the_original_is(test_session, db_client):
    datasource = uuid.uuid4()
    async with test_session() as session:
        for namespace, original in (('home', True), ('a', False)):
            await insert_minimal_row(
                session,
                Datasource.__table__,
                id=datasource,
                namespace=namespace,
                is_original=original,
            )
        await insert_minimal_row(
            session,
            Notification.__table__,
            data={'datasource_id': str(datasource)},
        )
        await session.commit()
    service = NotificationService(
        SQLAlchemyRepository(Notification, db_client),
        SQLAlchemyRepository(NotificationUser, db_client),
    )

    for namespace, seen in (('home', 1), ('a', 0)):
        with use_scope(narrowed_to(namespace)):
            assert await service.count_notifications(uuid.uuid4()) == seen
