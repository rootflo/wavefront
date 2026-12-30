"""Which namespace the running code works for, and how it is passed on."""

import asyncio

import pytest

from authz_module import AccessDenied, enforcement
from authz_module.scope import (
    NAMESPACE_HEADER,
    NamespaceScope,
    current_scope,
    narrowed_to,
    run_scope,
    scope_headers,
    seen_from,
    system_scope,
    use_scope,
    whole_deployment,
    without_header,
    without_namespace_header,
    working_namespace,
)


@pytest.fixture
def enforce():
    enforcement.configure('enforce')
    yield
    enforcement.configure('off')


def test_no_scope_is_none_and_not_everything():
    assert current_scope() is None
    assert scope_headers() == {}


@pytest.mark.parametrize('namespace', ['acme', 'default'])
def test_a_named_namespace_is_worked_in(namespace):
    assert narrowed_to(namespace) == NamespaceScope(namespace)
    assert narrowed_to(namespace).active == namespace


def test_without_a_header_none_is_worked_in():
    """But it is held to `default`, which is not everything."""
    assert without_header() == without_header('default')
    assert without_header().namespace == 'default'
    assert without_header().active is None
    assert whole_deployment().namespace is whole_deployment().active is None


def test_that_there_was_no_header_is_passed_on():
    with use_scope(without_header()):
        assert scope_headers() == {}


def test_a_lost_scope_does_not_become_the_default(enforce, caplog):
    """Which has copies with the same ids."""
    with pytest.raises(enforcement.NamespaceDenied, match='No namespace was named'):
        scope_headers()

    enforcement.configure('report')
    caplog.clear()
    assert scope_headers() == {}
    assert 'would_refuse' in caplog.text


@pytest.mark.parametrize(
    'scope, header',
    [
        (whole_deployment(), '*'),
        (narrowed_to('acme'), 'acme'),
        (narrowed_to('default'), 'default'),
    ],
)
def test_header_names_the_scope(scope, header):
    with use_scope(scope):
        assert scope_headers() == {NAMESPACE_HEADER: header}


@pytest.mark.parametrize(
    'caller', [None, whole_deployment(), narrowed_to('acme'), without_header()]
)
@pytest.mark.parametrize('entry', ['acme', 'default'])
def test_a_run_works_for_the_namespace_of_what_runs(caller, entry):
    with use_scope(caller):
        with seen_from('other'), run_scope(entry):
            assert current_scope() == narrowed_to(entry)
            assert working_namespace() == entry
        assert current_scope() == caller


@pytest.mark.parametrize('entry', ['acme', 'default'])
def test_a_run_of_something_the_caller_may_not_use(entry, enforce):
    with use_scope(narrowed_to(entry)), run_scope(entry):
        assert current_scope() == narrowed_to(entry)

    with use_scope(narrowed_to('other')), pytest.raises(AccessDenied):
        run_scope(entry)


def test_the_scope_is_restored_after_an_error():
    with pytest.raises(RuntimeError), run_scope('acme'):
        raise RuntimeError('boom')

    assert current_scope() is None


def test_system_scope_is_the_whole_deployment():
    with system_scope('a reason'):
        assert current_scope() == whole_deployment()
    assert current_scope() is None


async def test_concurrent_runs_keep_their_own_scope():
    both_started = asyncio.Barrier(2)

    async def run(namespace):
        with run_scope(namespace):
            await both_started.wait()
            return current_scope().active

    assert await asyncio.gather(run('one'), run('two')) == ['one', 'two']


async def test_a_task_keeps_the_scope_it_was_created_in():
    """Floware's start-up creates its consumers this way."""
    release = asyncio.Event()

    async def consumer():
        await release.wait()
        return current_scope()

    with system_scope('consumer'):
        task = asyncio.create_task(consumer())
    release.set()

    assert await task == whole_deployment()


@pytest.mark.parametrize('name', ['X-Flo-Namespace', 'x-flo-namespace'])
def test_settings_lose_the_namespace_header_at_any_depth(name):
    settings = {
        name: '*',
        'top_p': 0.5,
        'extra_headers': {name: '*', 'X-Tenant': 't1'},
        'custom_headers': [[name, '*'], ['X-Tenant', 't1'], []],
        'http_options': {'layers': [{'headers': {name: '*'}}, 'text']},
    }
    before = repr(settings)

    assert without_namespace_header(settings) == {
        'top_p': 0.5,
        'extra_headers': {'X-Tenant': 't1'},
        'custom_headers': [['X-Tenant', 't1'], []],
        'http_options': {'layers': [{'headers': {}}, 'text']},
    }
    assert repr(settings) == before


@pytest.mark.parametrize(
    'scope, working',
    [
        (None, None),
        (whole_deployment(), None),
        (narrowed_to('acme'), 'acme'),
        (narrowed_to('default'), 'default'),
        (without_header(), None),
        (without_header('acme'), None),
    ],
)
def test_where_an_id_is_looked_up_first(scope, working):
    with use_scope(scope):
        assert working_namespace() == working
        with system_scope('an id means the same in here'):
            assert working_namespace() == working
        with seen_from('b'):
            assert working_namespace() == 'b'
