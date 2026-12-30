import asyncio

import pytest
from authz_module.scope import (
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)
from namespaces_module.enforcement import start_enforcement
from namespaces_module.errors import (
    InvalidNamespaceNameError,
    NamespaceAlreadyExistsError,
    NamespaceNotFoundError,
    NamespaceProtectedError,
)
from namespaces_module.names import namespace_for_new
from namespaces_module.services.namespace_service import NamespaceService


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    start_enforcement('off')


async def listed(service):
    """All but `default`, which there always is."""
    found = await service.list_namespaces()
    assert found.pop([each['name'] for each in found].index('default'))
    return found


async def names(service):
    return [namespace['name'] for namespace in await listed(service)]


async def test_first_use_creates_the_namespace_and_later_uses_return_it(
    namespace_service,
):
    created = await namespace_service.get_or_create_namespace('support')
    again = await namespace_service.get_or_create_namespace('support')

    assert created['id'] == again['id'] != 'support'
    assert await names(namespace_service) == ['support']


@pytest.mark.parametrize('name', ['my ns', 'a/b', 'Default'])
async def test_a_bad_new_name_is_refused_and_nothing_is_created(
    namespace_service, name
):
    with pytest.raises(InvalidNamespaceNameError):
        await namespace_service.get_or_create_namespace(name)

    assert await names(namespace_service) == []


@pytest.mark.parametrize('name', ['my ns', 'a/b', 'Support', 'x' * 200])
async def test_an_existing_name_is_never_checked(
    namespace_service, namespace_repository, name
):
    await namespace_repository.create(name=name)

    namespace = await namespace_service.get_or_create_namespace(name)

    assert namespace['name'] == name


async def test_shared_is_a_name_like_any_other(namespace_service):
    made = await namespace_service.create_namespace('shared')
    assert made['id'] != 'shared'

    await namespace_service.update_namespace('shared', name='common')
    await namespace_service.delete_namespace('common')

    assert await names(namespace_service) == []


async def test_a_new_name_differing_only_by_case_is_refused(
    namespace_service, namespace_repository
):
    await namespace_repository.create(name='Orders')

    with pytest.raises(InvalidNamespaceNameError, match="Use 'Orders' instead"):
        await namespace_service.get_or_create_namespace('orders')


async def test_existing_names_differing_only_by_case_both_keep_working(
    namespace_service, namespace_repository
):
    await namespace_repository.create(name='Orders')
    await namespace_repository.create(name='orders')

    for name in ('Orders', 'orders'):
        namespace = await namespace_service.get_or_create_namespace(name)
        assert namespace['name'] == name


@pytest.fixture
def racing_service(namespace_repository):
    """Neither insert starts until both callers have seen the name as missing."""
    both_ready = asyncio.Barrier(2)

    class RacingService(NamespaceService):
        async def _create(self, *args):
            await both_ready.wait()
            return await super()._create(*args)

    return RacingService(namespace_repository)


async def test_two_racing_first_uses_both_succeed(racing_service):
    async with asyncio.timeout(30):
        results = await asyncio.gather(
            racing_service.get_or_create_namespace('support'),
            racing_service.get_or_create_namespace('support'),
        )

    assert [result['name'] for result in results] == ['support', 'support']
    assert await names(racing_service) == ['support']


async def test_two_racing_creates_leave_one_winner(racing_service):
    async with asyncio.timeout(30):
        results = await asyncio.gather(
            racing_service.create_namespace('support'),
            racing_service.create_namespace('support'),
            return_exceptions=True,
        )

    errors = [result for result in results if isinstance(result, Exception)]
    assert len(errors) == 1
    assert isinstance(errors[0], NamespaceAlreadyExistsError)
    assert await names(racing_service) == ['support']


async def test_create_keeps_the_description(namespace_service):
    created = await namespace_service.create_namespace('support', 'Help desk')

    assert created['description'] == 'Help desk'
    assert await listed(namespace_service) == [created]


@pytest.mark.parametrize('name', ['my ns', 'Default'])
async def test_create_checks_the_name(namespace_service, name):
    with pytest.raises(InvalidNamespaceNameError):
        await namespace_service.create_namespace(name)


async def test_create_refuses_a_name_differing_only_by_case(namespace_service):
    await namespace_service.create_namespace('Orders')

    with pytest.raises(InvalidNamespaceNameError, match="Use 'Orders' instead"):
        await namespace_service.create_namespace('orders')


@pytest.mark.parametrize('description', ['New', None])
async def test_update_replaces_or_clears_the_description(
    namespace_service, description
):
    await namespace_service.create_namespace('support', 'Old')

    updated = await namespace_service.update_namespace(
        'support', description=description
    )

    assert updated['description'] == description
    assert await listed(namespace_service) == [updated]


async def test_update_of_a_missing_namespace(namespace_service):
    with pytest.raises(NamespaceNotFoundError):
        await namespace_service.update_namespace('missing', description='x')


async def test_require_namespace(namespace_service, namespace_repository):
    await namespace_repository.create(id='ns-support', name='support')

    assert await namespace_service.require_namespace('support') == 'ns-support'
    with pytest.raises(NamespaceNotFoundError, match="'missing' does not exist"):
        await namespace_service.require_namespace('missing')


async def test_the_id_of_default_is_its_name(namespace_service):
    """The code finds it by its id."""
    found = await namespace_service.get_or_create_namespace('default')

    assert found['id'] == 'default'
    with pytest.raises(NamespaceAlreadyExistsError):
        await namespace_service.create_namespace('default')


# --- Renaming ------------------------------------------------------------------


async def test_everything_a_namespace_was_called_leads_to_it(namespace_service):
    made = await namespace_service.create_namespace('support', 'Help desk')
    await namespace_service.update_namespace('support', name='helpdesk')
    # By a name that is no longer its own.
    renamed = await namespace_service.update_namespace('support', name='care')

    assert renamed['id'] == made['id']
    assert (renamed['name'], renamed['description']) == ('care', 'Help desk')
    assert renamed['old_names'] == ['helpdesk', 'support']
    assert await listed(namespace_service) == [renamed]
    for name in ('support', 'helpdesk', 'care', made['id']):
        assert await namespace_service.require_namespace(name) == made['id']
        # Saving an agent under an old name does not bring back a namespace.
        found = await namespace_service.get_or_create_namespace(name)
        assert found['id'] == made['id']
    assert await names(namespace_service) == ['care']


@pytest.mark.parametrize(
    'steps, old_names',
    [
        (['support'], []),
        (['helpdesk', 'support'], ['helpdesk']),
        (['Support'], ['support']),
        (['Support', 'support'], ['Support']),
    ],
)
async def test_a_namespace_may_get_its_own_names_back(
    namespace_service, steps, old_names
):
    await namespace_service.create_namespace('support')
    for name in steps:
        renamed = await namespace_service.update_namespace('support', name=name)

    assert (renamed['name'], renamed['old_names']) == (steps[-1], old_names)


@pytest.mark.parametrize(
    'name, error',
    [
        ('orders', NamespaceAlreadyExistsError),
        ('Orders', InvalidNamespaceNameError),
        ('sales', InvalidNamespaceNameError),
        ('SALES', InvalidNamespaceNameError),
        ('ns-orders', InvalidNamespaceNameError),
        ('default', NamespaceAlreadyExistsError),
        ('Default', InvalidNamespaceNameError),
        ('my ns', InvalidNamespaceNameError),
    ],
)
async def test_a_name_that_leads_elsewhere_can_be_neither_given_nor_taken(
    namespace_service, namespace_repository, name, error
):
    await namespace_repository.create(id='ns-orders', name='sales')
    await namespace_service.update_namespace('sales', name='orders')
    support = await namespace_service.create_namespace('support')

    with pytest.raises(error):
        await namespace_service.update_namespace(
            'support', name=name, description='Not saved either'
        )
    with pytest.raises(error):
        await namespace_service.create_namespace(name)

    assert (await listed(namespace_service))[1] == support


async def test_a_name_is_free_again_once_its_namespace_is_deleted(namespace_service):
    await namespace_service.create_namespace('support')
    await namespace_service.update_namespace('support', name='helpdesk')
    await namespace_service.delete_namespace('support')

    for name in ('support', 'helpdesk'):
        await namespace_service.create_namespace(name)


async def test_default_is_never_renamed(namespace_service):
    with pytest.raises(NamespaceProtectedError, match='cannot be renamed'):
        await namespace_service.update_namespace('default', name='other')

    # Sending the name it has, along with something else, is fine.
    changed = await namespace_service.update_namespace(
        'default', name='default', description='x'
    )
    assert changed['description'] == 'x'


async def test_two_racing_renames_do_not_share_a_name(namespace_service):
    for name in ('a', 'b'):
        await namespace_service.create_namespace(name)

    async with asyncio.timeout(30):
        results = await asyncio.gather(
            *(
                namespace_service.update_namespace(name, name='support')
                for name in ('a', 'b')
            ),
            return_exceptions=True,
        )

    errors = [result for result in results if isinstance(result, Exception)]
    assert [type(error) for error in errors] == [NamespaceAlreadyExistsError]
    assert 'support' in await names(namespace_service)


async def test_a_mistyped_name_no_longer_creates_a_namespace_when_enforced(
    namespace_service, caplog
):
    with use_scope(whole_deployment()):
        start_enforcement('report')
        await namespace_service.get_or_create_namespace('support')
        assert 'namespace_would_refuse' in caplog.text

        start_enforcement('enforce')
        assert await namespace_service.get_or_create_namespace('support')
        with pytest.raises(NamespaceNotFoundError, match='does not exist'):
            await namespace_service.get_or_create_namespace('suport')

    assert await names(namespace_service) == ['support']


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
def test_where_a_new_agent_goes(mode):
    start_enforcement(mode)
    with use_scope(narrowed_to('a')):
        assert namespace_for_new('b') == 'b'
        assert namespace_for_new(None) == 'a'
    for scope in (whole_deployment(), without_header()):
        with use_scope(scope):
            assert namespace_for_new(None) == 'default'
