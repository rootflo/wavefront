"""What datasource audit, its feed and email do once namespaces are enforced."""

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from authz_module import AccessDenied, enforcement
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)
from common_module.feature.feature_flag import FeatureFlags
from db_repo_module.models.datasource_audit_log import DatasourceAuditLog
from plugins_module.controllers.datasource_audit_controller import (
    _build_where,
    _visible_namespaces,
)
from plugins_module.services.change_notification_service import (
    ChangeNotificationService,
)
from plugins_module.services.datasource_audit_service import AuditActor
from plugins_module.services.email_connection_service import (
    EmailConnectionService,
    MailboxMismatch,
)

A = narrowed_to('a')
WHOLE = whole_deployment()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.mark.parametrize(
    'mode, scope, namespaces',
    [
        ('off', A, None),
        ('report', A, ['a']),
        ('enforce', A, ['a']),
        ('report', without_header(), ['default']),
        ('enforce', WHOLE, None),
    ],
)
def test_whose_audit_rows_are_listed(mode, scope, namespaces):
    enforcement.configure(mode)
    with use_scope(scope):
        assert _visible_namespaces() == namespaces


def test_audit_rows_are_not_listed_without_a_scope():
    enforcement.configure('enforce')
    with use_scope(None), pytest.raises(AccessDenied):
        _visible_namespaces()


@pytest.mark.parametrize('namespaces', [["a' OR 1=1"], []])
def test_the_namespaces_are_a_bound_condition(namespaces):
    where, params = _build_where({'namespaces': namespaces})

    assert 'namespace = ANY(:namespaces)' in where
    assert params['namespaces'] == namespaces


def test_no_condition_for_the_whole_deployment():
    where, params = _build_where({'namespaces': None})

    assert 'namespace' not in where
    assert params == {}


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
def test_the_feed_everyone_reads_has_no_row_data_when_enforced(mode, monkeypatch):
    monkeypatch.setattr(FeatureFlags, 'enabled', lambda self, feature: True)
    enforcement.configure(mode)
    record = DatasourceAuditLog(
        table_name='orders',
        rows_affected=2,
        filter="customer = 'x'",
        filter_params={'customer': 'x'},
        meta={'patch': {'status': 'paid'}},
        changes={'rows': [{'status': 'paid'}]},
    )

    title, data = ChangeNotificationService(AsyncMock()).build_payload(
        datasource_id=uuid.uuid4(),
        datasource_type='postgresql',
        operation='update',
        actor=AuditActor(user_id='u', role_id='r', request_id='q'),
        occurred_at=datetime(2026, 9, 8),
        batch_id=uuid.uuid4(),
        records=[record],
        patches=[{'status': 'paid'}],
    )

    (table,) = data['tables']
    assert (table['table_name'], table['rows_affected']) == ('orders', 2)
    assert title
    row_data = [table[key] for key in ('filter', 'filter_params', 'meta', 'changes')]
    if mode == 'enforce':
        assert row_data == [None] * 4
    else:
        assert None not in row_data


def email_service(**connections):
    service = object.__new__(EmailConnectionService)
    service._connections = SimpleNamespace(**connections)
    return service


async def test_a_refreshed_token_is_saved_for_a_caller_who_may_only_use_it():
    scopes = []

    async def save(filters, **updates):
        scopes.append(current_scope())

    with use_scope(A):
        await email_service(find_one_and_update=save)._save_token_state(
            uuid.uuid4(), status='active'
        )

    assert scopes == [WHOLE]


@pytest.mark.parametrize(
    'mode, owner, named',
    [
        ('off', 'b', True),
        ('enforce', 'a', True),
        ('enforce', 'default', False),
        ('enforce', 'b', False),
    ],
)
async def test_a_taken_mailbox_does_not_name_a_hidden_connection(mode, owner, named):
    enforcement.configure(mode)
    holder = SimpleNamespace(
        id=1, status='active', name='their inbox', namespace_id=owner
    )
    service = email_service(find_one=AsyncMock(return_value=holder))
    mine = SimpleNamespace(id=2, provider='gmail', namespace_id='a')

    with use_scope(WHOLE), pytest.raises(MailboxMismatch) as refused:
        await service._assert_mailbox_available(mine, 'me@example.test')

    assert ('their inbox' in str(refused.value)) == named


async def test_the_primary_mailbox_is_not_chosen_from_one_namespace():
    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(AccessDenied) as refused:
        await email_service().set_primary(uuid.uuid4())

    assert refused.value.decision.status_code == 403
