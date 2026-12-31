"""The change log records whose data was changed, in every mode."""

import uuid
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from authz_module import enforcement, user_principal
from authz_module.scope import narrowed_to, use_scope, whole_deployment
from common_module.feature.feature_flag import (
    DATASOURCE_AUDIT_ENABLED_FLAG,
    FeatureFlags,
)
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.datasource_audit_log import DatasourceAuditLog
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from plugins_module.services.datasource_audit_service import (
    AuditActor,
    AuditEntry,
    DatasourceAuditService,
)


@pytest.fixture(autouse=True)
def audit_on(monkeypatch):
    monkeypatch.setattr(
        FeatureFlags,
        'enabled',
        lambda self, feature: feature == DATASOURCE_AUDIT_ENABLED_FLAG,
    )
    yield
    enforcement.configure('off')


@pytest.fixture
async def datasource(test_session):
    id = uuid.uuid4()
    async with test_session() as session:
        await insert_minimal_row(session, Datasource.__table__, id=id, namespace='b')
        await session.commit()
    return str(id)


ENTRY = AuditEntry(table_name='t', snapshot='after', rows=[{'id': 1}], rows_affected=1)


async def record(service, datasource, **extra):
    await service.record(
        datasource_id=datasource,
        datasource_type='postgres',
        operation='update',
        entries=[ENTRY],
        actor=AuditActor(user_id='u', role_id='r', request_id='q'),
        occurred_at=datetime(2026, 12, 1),
        **extra,
    )


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
@pytest.mark.parametrize('named, recorded', [('a', 'a'), (None, 'b')])
async def test_whose_change(mode, named, recorded, datasource, db_client):
    enforcement.configure(mode)
    logs = SQLAlchemyRepository(DatasourceAuditLog, db_client)
    with use_scope(whole_deployment()):
        await record(DatasourceAuditService(logs), datasource, namespace=named)
        (row,) = await logs.find()
    assert row.namespace_id == recorded


async def test_a_failed_lookup_still_records_the_change(datasource):
    logs = MagicMock(
        create_all=AsyncMock(), session=MagicMock(side_effect=RuntimeError('db'))
    )
    await record(DatasourceAuditService(logs), datasource)
    ((rows,), _) = logs.create_all.await_args
    assert rows[0].namespace_id is None


@pytest.mark.parametrize(
    'scope, namespace',
    [(narrowed_to('a'), 'a'), (whole_deployment(), None), (None, None)],
)
def test_the_namespace_is_taken_when_the_change_is_made(scope, namespace):
    service = DatasourceAuditService(MagicMock())
    service.record = MagicMock()
    service._spawn = MagicMock()
    request = MagicMock()
    request.state.principal = user_principal('u', role_id='r')
    with use_scope(scope):
        service.record_from_request(
            request,
            datasource_id='x',
            datasource_type='postgres',
            operation='update',
            entries=[ENTRY],
        )
    assert service.record.call_args.kwargs['namespace'] == namespace
