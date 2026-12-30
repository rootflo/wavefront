"""The setting, and the checks every module calls."""

import logging

import pytest
from authz_module import (
    ANONYMOUS,
    AccessDenied,
    enforcement,
    service_principal,
    user_principal,
)
from authz_module.context import reset_current, set_current
from authz_module.scope import (
    current_scope,
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)

A = narrowed_to('a')


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def status_of(check, *args):
    with pytest.raises(AccessDenied) as refused:
        check(*args)
    return refused.value.decision.status_code


@pytest.mark.parametrize('value', [None, '', '  ', 'off', 'OFF'])
def test_empty_means_off(value):
    assert enforcement.configure(value) == 'off'
    assert not enforcement.checking()


@pytest.mark.parametrize('value', ['on', 'true', 'enforced'])
def test_a_typo_raises_instead_of_meaning_off(value):
    with pytest.raises(ValueError, match='NAMESPACE_ENFORCEMENT'):
        enforcement.configure(value)


@pytest.mark.parametrize('scope', [None, A])
def test_off_allows_everything_and_logs_nothing(scope, caplog):
    with use_scope(scope):
        assert enforcement.is_usable('b')
        enforcement.check_usable('b')
        enforcement.check_whole_deployment('primary')

    assert not caplog.records


@pytest.mark.parametrize('scope', [None, A])
def test_report_allows_everything_and_logs_each_refusal(scope, caplog):
    enforcement.configure('report')
    with use_scope(scope), enforcement.serving_route('GET /v1/agents/{id}'):
        assert enforcement.is_usable('b', 'agents', 'id-1')
        enforcement.check_usable('b', 'agents', 'id-1')

    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    for message in messages:
        assert message.startswith('namespace_would_refuse mode=report what=agents')
        assert 'id=id-1' in message
        assert 'route=GET /v1/agents/{id}' in message


def test_enforce_refuses_with_the_right_status():
    enforcement.configure('enforce')
    with use_scope(A):
        assert enforcement.is_usable('a')
        enforcement.check_usable('a')
        # `default` is a namespace like any other.
        for other in ('b', 'default', None):
            assert not enforcement.is_usable(other)
            assert status_of(enforcement.check_usable, other) == 404
        assert status_of(enforcement.check_whole_deployment, 'primary') == 403


def test_what_is_hidden_is_not_named():
    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(AccessDenied) as refused:
        enforcement.check_usable('b')

    assert str(refused.value) == 'Not found'


def test_a_forgotten_scope_is_an_error_not_a_missing_thing():
    enforcement.configure('enforce')
    with use_scope(None):
        for check in (
            enforcement.is_usable,
            enforcement.check_usable,
            enforcement.check_whole_deployment,
        ):
            assert status_of(check, 'a') == 400


def test_whole_deployment_may_do_everything(caplog):
    enforcement.configure('enforce')
    with use_scope(whole_deployment()), caplog.at_level(logging.WARNING):
        assert enforcement.is_usable('b')
        enforcement.check_usable('default')
        enforcement.check_whole_deployment('primary')

    assert not caplog.records


MESH = service_principal('service-mesh', attributes={'spiffe_id': 'spiffe://c/own'})
CLIENT = service_principal('hmac-service', attributes={'client_key': 'hmac_k'})


@pytest.mark.parametrize(
    'principal, listed, expected',
    [
        (service_principal('passthrough'), (), True),
        (MESH, ('spiffe://c/own',), True),
        (MESH, (), False),
        # Exactly this one, and not what it starts with.
        (MESH, ('spiffe://c/own2', 'spiffe://c'), False),
        (service_principal('service-mesh'), ('spiffe://c/own',), False),
        (CLIENT, ('hmac_k',), False),
        (user_principal('passthrough'), (), False),
        (ANONYMOUS, (), False),
    ],
)
def test_which_callers_are_our_own_services(principal, listed, expected):
    assert enforcement.is_platform_service(principal, listed) is expected


@pytest.mark.parametrize(
    'principal, scope, expected',
    [
        (user_principal('u1'), A, 'scope=a caller=u1 '),
        (CLIENT, without_header(), 'scope=default,no-header caller=hmac_k '),
        (MESH, A, 'scope=a caller=spiffe://c/own '),
        (None, narrowed_to('default'), 'scope=default caller=None '),
    ],
)
def test_the_log_says_who_called(principal, scope, expected, caplog):
    enforcement.configure('report')
    tokens = set_current(principal, None)
    try:
        with use_scope(scope):
            enforcement.check_usable('z')
    finally:
        reset_current(tokens)

    assert expected in caplog.text


@pytest.mark.parametrize(
    'mode, scope, everything',
    [
        ('off', A, True),
        ('off', None, True),
        ('report', A, False),
        ('enforce', A, False),
        ('enforce', None, False),
        ('enforce', whole_deployment(), True),
    ],
)
def test_who_may_use_a_list_that_holds_every_namespace(mode, scope, everything):
    enforcement.configure(mode)
    with use_scope(scope):
        assert enforcement.sees_everything() is everything


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
def test_a_cached_copy_from_before_is_a_miss(mode):
    """Also when nothing is checked: whoever reads it expects the id to be there."""
    enforcement.configure(mode)
    assert not enforcement.can_be_checked({'id': 1, 'namespace': 'a'})
    assert enforcement.can_be_checked({'id': 1, 'namespace_id': None})


@pytest.mark.parametrize(
    'mode, scope, namespace',
    [
        ('off', A, 'a'),
        ('enforce', A, 'a'),
        ('report', A, 'a'),
        ('off', None, 'default'),
        ('report', whole_deployment(), 'default'),
        ('report', without_header(), 'default'),
        ('report', without_header('a'), 'default'),
    ],
)
def test_where_a_new_row_goes(mode, scope, namespace):
    enforcement.configure(mode)
    with use_scope(scope):
        assert enforcement.namespace_of_new_row() == namespace


@pytest.mark.parametrize('scope', [None, whole_deployment()])
def test_a_new_row_needs_a_namespace_when_enforced(scope):
    enforcement.configure('enforce')
    with use_scope(scope):
        assert status_of(enforcement.namespace_of_new_row) == 400


OWNERS = {
    ('llm', '1'): {'a'},
    ('llm', '2'): {'b'},
    ('llm', 'both'): {'a', 'b'},
    ('tool', 'x'): {'default'},
}


async def find_owners(references):
    # The lookup must see everything, or B's things would look missing.
    assert current_scope() == whole_deployment()
    return {ref: OWNERS[ref] for ref in references if ref in OWNERS}


async def refused_references(owner, references):
    with pytest.raises(AccessDenied) as refused:
        await enforcement.check_references(owner, 'agents', references, find_owners)
    assert refused.value.decision.status_code == 400
    return str(refused.value)


async def test_references_are_compared_with_the_owner_not_the_caller():
    enforcement.configure('enforce')
    own, of_default = ('model', 'llm', '1'), ('tool', 'tool', 'x')
    for scope in (A, whole_deployment()):
        with use_scope(scope):
            await enforcement.check_references('a', 'agents', [own], find_owners)
            message = await refused_references('a', [own, of_default])
        assert message == 'Not found in its own namespace: tool (x)'
    with use_scope(whole_deployment()):
        await enforcement.check_references('default', 'x', [of_default], find_owners)
        message = await refused_references('default', [own, of_default])
    assert message == 'Not found in its own namespace: model (1)'


async def test_a_copy_in_ones_own_namespace_is_enough():
    enforcement.configure('enforce')
    with use_scope(whole_deployment()):
        for owner in ('a', 'b'):
            await enforcement.check_references(
                owner, 'agents', [('model', 'llm', 'both')], find_owners
            )
        await refused_references('c', [('model', 'llm', 'both')])


@pytest.mark.parametrize('key', ['2', '404'])
async def test_an_owner_the_caller_may_not_see_answers_the_same_for_any_reference(key):
    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(enforcement.NamespaceDenied) as refused:
        await enforcement.check_references(
            'b', 'agents', [('model', 'llm', key)], find_owners
        )

    assert refused.value.decision.status_code == 404
    assert str(refused.value) == 'Not found'


async def test_every_bad_reference_is_listed_and_missing_looks_like_someone_elses():
    enforcement.configure('enforce')
    with use_scope(A):
        message = await refused_references(
            'a', [('one', 'llm', '2'), ('two', 'llm', '404')]
        )

    assert message == 'Not found in its own namespace: one (2), two (404)'


async def test_two_references_at_the_same_place_are_both_checked():
    enforcement.configure('enforce')
    with use_scope(A):
        for keys in ('12', '21'):
            message = await refused_references('a', [('m', 'llm', key) for key in keys])
            assert message == 'Not found in its own namespace: m (2)'


async def test_references_when_reporting_and_when_off(caplog):
    async def never(_references):
        raise AssertionError('looked up while off')

    with use_scope(A):
        await enforcement.check_references('a', 'x', [('m', 'llm', '2')], never)
        assert not caplog.records

        enforcement.configure('report')
        await enforcement.check_references('a', 'x', [('m', 'llm', '2')], find_owners)
    assert 'namespace_would_refuse' in caplog.text


FILES = {
    'agents/a/x/1.yaml': 'a',
    'agents/b/x/1.yaml': 'b',
    'agents/default/x/1.yaml': 'default',
    'executions/agents/1/a/out': 'a',
    'executions/agents/1/old/out': None,
    'other': None,
}


async def find_file_owner(path):
    assert current_scope() == whole_deployment()
    return FILES[path]


async def open_file(path, bucket='own'):
    await enforcement.check_file(bucket, path, 'own', find_file_owner)


async def test_files_a_namespace_may_open():
    enforcement.configure('enforce')
    with use_scope(A):
        await open_file('agents/a/x/1.yaml')
        await open_file('executions/agents/1/a/out')


@pytest.mark.parametrize(
    'path, bucket',
    [
        ('agents/b/x/1.yaml', 'own'),
        ('agents/default/x/1.yaml', 'own'),
        ('executions/agents/1/old/out', 'own'),
        ('other', 'own'),
        ('agents/a/x/1.yaml', 'another'),
    ],
)
async def test_files_a_namespace_may_not_open(path, bucket, caplog):
    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(AccessDenied) as refused:
        await open_file(path, bucket)
    assert refused.value.decision.status_code == 404

    with use_scope(whole_deployment()):
        await open_file(path, bucket)
    enforcement.configure('report')
    with use_scope(A):
        await open_file(path, bucket)


async def test_no_file_without_a_scope():
    enforcement.configure('enforce')
    with use_scope(None), pytest.raises(AccessDenied) as refused:
        await open_file('agents/a/x/1.yaml')
    assert refused.value.decision.status_code == 400


async def test_the_log_does_not_hold_the_whole_path(caplog):
    enforcement.configure('report')
    with use_scope(A):
        await open_file('executions/agents/1/old/out')

    assert 'id=executions ' in caplog.text
    assert 'agents/1' not in caplog.text
