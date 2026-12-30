"""The db/common/auth/user container set that every API test needs.

Assembling these four and wiring them into the right packages was the bulk of
each module's conftest, and the copies had drifted apart. ``core_containers``
builds them once with the standard mocks; modules add their own container on top
and register it for wiring through :meth:`CoreContainers.wire`, which guarantees
the matching ``unwire()`` in teardown.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest
from db_repo_module.cache.cache_manager import CacheUnavailableError
from flo_testing.db import StubDbClient

DEFAULT_CONFIG: dict[str, Any] = {
    'web': {'url': 'http://test.example.com'},
    'auth': {
        'max_failed_attempts': '3',
        'lockout_duration_hours': '24',
        'inactive_days_threshold': '60',
        'password_reset_cooldown_seconds': '60',
        'password_reset_max_per_email': '3',
        'password_reset_rate_window_seconds': '3600',
    },
    'recaptcha': {
        'enabled': 'false',
        'project_id': '',
        'site_key': '',
        'score_threshold': '0.5',
    },
}

RESET_CODE = 'mock_reset_code'
LEGACY_RESOLVER = 'user_management_module.authorization.legacy_resolver'
NAMESPACE_NAMES = 'db_repo_module.namespace_names'
PASSWORD_RESET_PURPOSE = 'password_reset'


def add_async_cache_methods(cache_manager: Mock) -> Mock:
    """Give a CacheManager mock its async API, forwarding to the sync mocks.

    Tests that configure or assert on ``get_str``/``add``/``remove`` keep covering code
    that now calls the async versions.
    """

    async def aget_str(key, default=None, **_kwargs):
        value = cache_manager.get_str(key)
        return value if value is not None else default

    async def aadd(key, value, expiry=3600, nx=False, **_kwargs):
        if nx:
            return cache_manager.add(key, value, expiry, nx=True)
        return cache_manager.add(key, value, expiry)

    async def aremove(key, **_kwargs):
        return cache_manager.remove(key)

    cache_manager.aget_str = AsyncMock(side_effect=aget_str)
    cache_manager.aadd = AsyncMock(side_effect=aadd)
    cache_manager.aremove = AsyncMock(side_effect=aremove)

    # Tolerant versions behave like CacheManager's: they go through the strict
    # mock (so a test can make it raise) and swallow CacheUnavailableError.
    async def try_aget_str(key, default=None, **_kwargs):
        try:
            return await cache_manager.aget_str(key, default)
        except CacheUnavailableError:
            return default

    async def try_aadd(key, value, expiry=3600, nx=False, **_kwargs):
        try:
            return await cache_manager.aadd(key, value, expiry, nx)
        except CacheUnavailableError:
            return False

    async def try_aremove(key, **_kwargs):
        try:
            return await cache_manager.aremove(key)
        except CacheUnavailableError:
            return False

    cache_manager.try_aget_str = AsyncMock(side_effect=try_aget_str)
    cache_manager.try_aadd = AsyncMock(side_effect=try_aadd)
    cache_manager.try_aremove = AsyncMock(side_effect=try_aremove)

    # read_through / invalidating, mapped onto the sync mocks: a hit is
    # get_str, a fill is add(key, value, ttl), each rotation is remove(key).
    async def read_through(key, loader, *, ttl):
        try:
            cached = cache_manager.get_str(key)
        except CacheUnavailableError:
            return await loader()
        if cached is not None:
            return cached
        value = await loader()
        if value is not None:
            with contextlib.suppress(CacheUnavailableError):  # fill is best-effort
                cache_manager.add(key, value, ttl)
        return value

    @contextlib.asynccontextmanager
    async def invalidating(*keys):
        for key in keys:
            cache_manager.remove(key)  # strict: a raise stops the change
        try:
            yield
        finally:
            for key in keys:
                with contextlib.suppress(CacheUnavailableError):  # best-effort
                    cache_manager.remove(key)

    cache_manager.read_through = AsyncMock(side_effect=read_through)
    cache_manager.invalidating = Mock(side_effect=invalidating)
    return cache_manager


def build_cache_manager(user_id: str) -> Mock:
    """Cache stub that answers both the session lookup and the reset-code lookup."""
    cache_manager = add_async_cache_methods(Mock())
    session_payload = json.dumps({'user_id': user_id, 'device_info': 'Mozilla/5.0'})
    cache_manager.get_str.side_effect = (
        lambda key: user_id if key == RESET_CODE else session_payload
    )
    # pop_str is GETDEL for single-use reset codes (and related pointers).
    cache_manager.pop_str.side_effect = (
        lambda key, default=None: user_id if key == RESET_CODE else default
    )
    cache_manager.add = Mock(return_value=True)
    cache_manager.incr_with_expiry = Mock(return_value=1)
    return cache_manager


def add_async_token_methods(token_service: Mock) -> Mock:
    """Give a token-service mock ``decode_token_async``/``create_token_async``.

    They forward to the sync mocks, so a test that sets
    ``decode_token.return_value`` or ``create_token.side_effect`` (or asserts on
    them) covers code that calls either version.
    """
    token_service.decode_token_async = AsyncMock(
        side_effect=lambda token: token_service.decode_token(token)
    )
    token_service.create_token_async = AsyncMock(
        side_effect=lambda **kwargs: token_service.create_token(**kwargs)
    )
    return token_service


def build_token_service(user_id: str, session_id: str) -> Mock:
    token_service = add_async_token_methods(Mock())
    token_service.create_token.return_value = 'mock_token'
    token_service.decode_token.return_value = {
        'sub': 'test@example.com',
        'user_id': user_id,
        'role_id': 'test_role_id',
        'session_id': session_id,
        'code': RESET_CODE,
        'purpose': PASSWORD_RESET_PURPOSE,
    }
    token_service.token_expiry = 3600
    token_service.temporary_token_expiry = 600
    return token_service


@dataclass
class CoreContainers:
    """The shared containers, plus a wiring registry that always unwires."""

    db_repo: Any
    common: Any
    auth: Any
    user: Any
    db_client: Any
    cache_manager: Mock
    token_service: Mock
    email_send_service: Mock
    user_id: str
    session_id: str
    _wired: list[Any] = field(default_factory=list)

    def wire(self, container: Any, *, packages=None, modules=None) -> Any:
        """Wire a container and remember it, so teardown can undo it.

        Several conftests used to wire containers they never unwired, which left
        dependency_injector overrides in place and made failures depend on test
        order.
        """
        container.wire(packages=packages or [], modules=modules or [])
        self._wired.append(container)
        return container

    def unwire_all(self) -> None:
        while self._wired:
            self._wired.pop().unwire()


@pytest.fixture
def core_containers(db_client, test_user_id, test_session_id, user_config):
    from auth_module.auth_container import AuthContainer
    from common_module.common_container import CommonContainer
    from db_repo_module.db_repo_container import DatabaseModuleContainer
    from user_management_module.user_container import UserContainer

    cache_manager = build_cache_manager(test_user_id)
    token_service = build_token_service(test_user_id, test_session_id)

    db_repo_container = DatabaseModuleContainer()
    db_repo_container.db_client.override(db_client)

    common_container = CommonContainer()
    common_container.cache_manager.override(cache_manager)

    auth_container = AuthContainer(
        db_client=db_client,
        cache_manager=cache_manager,
        kms_signer=None,
    )
    auth_container.token_service.override(token_service)
    superset_service = Mock()
    superset_service.generate_guest_token = AsyncMock(return_value='mock_guest_token')
    auth_container.superset_service.override(superset_service)

    # plugins_module's EmailSendService is handed in by the app rather than
    # constructed by the container, so tests supply the stand-in.
    email_send_service = Mock()
    email_send_service.send = AsyncMock(return_value=True)

    user_container = UserContainer(
        db_client=db_client,
        cache_manager=cache_manager,
        email_send_service=email_send_service,
    )
    user_container.config.override(user_config)

    containers = CoreContainers(
        db_repo=db_repo_container,
        common=common_container,
        auth=auth_container,
        user=user_container,
        db_client=db_client,
        cache_manager=cache_manager,
        token_service=token_service,
        email_send_service=email_send_service,
        user_id=test_user_id,
        session_id=test_session_id,
    )

    # The default authorizer's legacy resolver answers role and flag questions
    # through these containers, whichever module's routes are under test.
    containers.wire(common_container, modules=[LEGACY_RESOLVER])
    containers.wire(user_container, modules=[LEGACY_RESOLVER])
    # Every route that takes or answers with a namespace looks up its id or name.
    containers.wire(db_repo_container, modules=[NAMESPACE_NAMES])

    yield containers

    containers.unwire_all()


@pytest.fixture
def made_up_namespaces(monkeypatch):
    """For routes that are tested without a database: any `x` is the name of a
    namespace whose id is `ns-x`, except `no-such-namespace`. The id of `default` is
    `default`, as always."""
    from db_repo_module import namespace_names
    from db_repo_module.db_repo_container import DatabaseModuleContainer

    async def find_existing(_session, names):
        return {
            name: name if name == 'default' or name.startswith('ns-') else f'ns-{name}'
            for name in names
            if name != 'no-such-namespace'
        }

    async def find_names(_session, ids):
        return {id: id.removeprefix('ns-') for id in ids if id != 'no-such-namespace'}

    monkeypatch.setattr(namespace_names, 'find_existing_namespaces', find_existing)
    monkeypatch.setattr(namespace_names, 'find_namespace_names', find_names)
    container = DatabaseModuleContainer()
    container.db_client.override(StubDbClient(None, contextlib.nullcontext))
    container.wire(modules=[NAMESPACE_NAMES])
    yield
    container.unwire()


@pytest.fixture
def user_config() -> dict[str, Any]:
    """Config for UserContainer.

    Named for what it configures rather than the generic `mock_config`, which
    several module conftests already use for their own app-level config.
    """
    return DEFAULT_CONFIG
