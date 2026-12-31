"""One registry serves every namespace, so each use of a service is checked."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from api_services_module.config.registry import ServiceRegistry
from api_services_module.core.proxy import ApiProxy
from api_services_module.secrets import secret_controller
from authz_module import AccessDenied, enforcement
from authz_module.scope import current_scope, narrowed_to, use_scope, whole_deployment
from db_repo_module.copies import choose
from fastapi import HTTPException

A = narrowed_to('a')
WHOLE = whole_deployment()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


def definition(service_id):
    return yaml.safe_dump(
        {
            'service': {
                'id': service_id,
                'base_url': 'https://x.test',
                'auth': {'id': 'x', 'type': 'bearer', 'token': '${secrets.TOKEN}'},
                'apis': [
                    {'id': 'g', 'path': '/g', 'backend_path': '/g', 'method': 'GET'}
                ],
            }
        }
    )


class Manager:
    """Services ``of_a``, ``of_b`` and ``of_default``, each of that namespace."""

    def __init__(self):
        self.rows = {f'of_{ns}': ns for ns in ('a', 'b', 'default')}
        self.update_api_service = AsyncMock()
        self.delete_api_service = AsyncMock()
        self.create_api_service = AsyncMock()

    async def get_all_api_services(self):
        return [await self.get_api_service(id) for id in self.rows]

    async def get_api_service(self, id, changing=False):
        namespace = self.rows.get(id)
        if not namespace:
            return None
        row = SimpleNamespace(id=id, namespace_id=namespace, is_original=True)
        return choose([row], changing=True) if changing else row

    async def get_api_service_copies(self, id):
        row = await self.get_api_service(id)
        return [row] if row else []

    async def fetch_service_def(self, service):
        return definition(service.id)


class Secrets:
    """Remembers for which namespace each was read."""

    encryption_enabled = False

    def __init__(self):
        self.read_for = []
        self.missing_in = ()

    async def resolve(self, names):
        self.read_for.append(current_scope().active or 'default')
        return dict.fromkeys(names, 'value')

    async def missing(self, names):
        namespace = current_scope().active or 'default'
        self.read_for.append(namespace)
        return list(names) if namespace in self.missing_in else []


@pytest.fixture
async def proxy():
    manager, secrets = Manager(), Secrets()
    registry = ServiceRegistry(manager, secrets)
    await registry.load_from_db()
    proxy = ApiProxy(registry, manager, Mock(), secrets)
    proxy.manager, proxy.secrets = manager, secrets
    return proxy


def shown(proxy):
    return {info['service_id'] for info in proxy.get_all_services_info()['services']}


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
async def test_what_a_sees(mode, proxy):
    enforcement.configure(mode)
    everything = {'of_a', 'of_b', 'of_default'}
    with use_scope(A):
        assert shown(proxy) == ({'of_a'} if mode == 'enforce' else everything)
        assert proxy.get_service_info('of_a')
        if mode == 'enforce':
            with pytest.raises(HTTPException) as hidden:
                proxy.get_service_info('of_b')
            with pytest.raises(HTTPException) as missing:
                proxy.get_service_info('of_c')
            assert hidden.value.status_code == missing.value.status_code == 404
        else:
            assert proxy.get_service_info('of_b')
    with use_scope(WHOLE):
        assert shown(proxy) == everything


async def test_a_service_of_b_is_not_called_for_a(proxy):
    enforcement.configure('enforce')
    proxy._get_or_build_pipeline = Mock(side_effect=AssertionError('called'))
    with use_scope(A), pytest.raises(HTTPException) as refused:
        await proxy.process_request('of_b', 'g', method='GET', path='/g')
    assert refused.value.status_code == 404


async def test_secrets_are_read_for_the_services_own_namespace(proxy):
    assert sorted(proxy.secrets.read_for) == ['a', 'b', 'default']

    # Even when someone who sees everything causes the load
    proxy.secrets.read_for.clear()
    with use_scope(WHOLE):
        await proxy.reload_service('of_b')
    assert proxy.secrets.read_for == ['b']


@pytest.mark.parametrize('service', ['of_b', 'of_default'])
async def test_nothing_is_written_before_the_check(service, proxy):
    enforcement.configure('enforce')
    with use_scope(A):
        for change in (
            proxy.update_api_services(service, definition(service)),
            proxy.delete_api_services(service),
            proxy.check_may_change(service),
        ):
            with pytest.raises((AccessDenied, HTTPException)) as refused:
                await change
            error = refused.value
            assert getattr(error, 'decision', error).status_code == 404

    proxy.manager.update_api_service.assert_not_awaited()
    proxy.manager.delete_api_service.assert_not_awaited()


async def test_its_own_service_can_be_changed(proxy):
    enforcement.configure('enforce')
    with use_scope(A):
        await proxy.update_api_services('of_a', definition('of_a'))
        await proxy.delete_api_services('of_a')
    proxy.manager.update_api_service.assert_awaited_once()
    proxy.manager.delete_api_service.assert_awaited_once()


async def test_a_service_cannot_use_a_secret_its_own_namespace_cannot(proxy):
    """Not even when changed by someone who sees every secret."""
    enforcement.configure('enforce')
    proxy.secrets.missing_in = ('a',)
    for scope, save in (
        (WHOLE, proxy.update_api_services('of_a', definition('of_a'))),
        (A, proxy.create_api_services(definition('new'))),
    ):
        with use_scope(scope), pytest.raises(HTTPException) as refused:
            await save
        assert refused.value.status_code == 400
        assert 'TOKEN' in refused.value.detail
    proxy.manager.update_api_service.assert_not_awaited()
    proxy.manager.create_api_service.assert_not_awaited()


async def test_an_id_that_b_uses_can_be_used_here_too(proxy):
    enforcement.configure('enforce')
    proxy.reload_service = AsyncMock()
    with use_scope(A):
        await proxy.create_api_services(definition('of_b'))
    created = proxy.manager.create_api_service.await_args.kwargs
    assert (created['namespace_id'], created['is_original']) == ('a', False)
    # Its own one only: `b`'s is left as it is.
    proxy.reload_service.assert_awaited_once_with('of_b', 'a')


@pytest.mark.parametrize('mode', ['off', 'report'])
async def test_without_enforcement_an_id_that_nobody_uses_is_needed(mode, proxy):
    """By that id one would open, and delete, the service of `b`."""
    enforcement.configure(mode)
    proxy.reload_service = AsyncMock()
    with use_scope(A), pytest.raises(HTTPException) as taken:
        await proxy.create_api_services(definition('of_b'))
    assert taken.value.status_code == 400
    proxy.manager.create_api_service.assert_not_awaited()
    proxy.reload_service.assert_awaited_once_with('of_b', 'b')


async def test_an_id_is_taken_in_its_own_namespace(proxy):
    enforcement.configure('enforce')
    with use_scope(A), pytest.raises(HTTPException) as taken:
        await proxy.create_api_services(definition('of_a'))
    assert taken.value.status_code == 400
    proxy.manager.create_api_service.assert_not_awaited()


async def test_a_secret_does_not_name_services_of_others(proxy):
    enforcement.configure('enforce')
    with use_scope(A):
        assert secret_controller._usable([('a', 'of_a'), ('b', 'of_b')]) == ['of_a']
