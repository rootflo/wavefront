"""One id in two namespaces: which one it means, wherever it is looked up.

``home`` has the original and ``other`` a copy. ``plain`` has neither.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from authz_module import enforcement
from authz_module.scope import (
    narrowed_to,
    seen_from,
    system_scope,
    use_scope,
    whole_deployment,
    without_header,
)
from db_repo_module import copies
from db_repo_module.copies import choose, find_namespace_of, from_cache, to_cache
from db_repo_module.models.agent import Agent
from db_repo_module.models.agent_version import AgentVersion
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.email_connection import EmailConnection
from db_repo_module.models.knowledge_bases import KnowledgeBase
from db_repo_module.models.llm_inference_config import LlmInferenceConfig
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.oauth_app import OAuthApp
from db_repo_module.models.secret import Secret
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from sqlalchemy import select

HOME, OTHER, PLAIN = (narrowed_to(name) for name in ('home', 'other', 'plain'))
ID = uuid.uuid4()


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    enforcement.configure('off')


@pytest.fixture
def enforce():
    enforcement.configure('enforce')


def copy(namespace, is_original=False, day=1, **more):
    return SimpleNamespace(
        namespace_id=namespace,
        is_original=is_original,
        created_at=datetime(2026, 1, day),
        **more,
    )


ORIGINAL, COPY = copy('home', True), copy('other')
BOTH = [COPY, ORIGINAL]


# --- The rule ------------------------------------------------------------------


@pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
@pytest.mark.parametrize(
    'scope, meant',
    [
        (None, ORIGINAL),
        (whole_deployment(), ORIGINAL),
        (HOME, ORIGINAL),
        (OTHER, COPY),
    ],
)
@pytest.mark.parametrize('changing', [False, True])
def test_the_one_in_our_namespace_and_otherwise_the_original(
    mode, scope, meant, changing
):
    enforcement.configure(mode)
    with use_scope(scope):
        assert choose(BOTH, changing) is meant


@pytest.mark.parametrize('mode', ['off', 'report'])
def test_reading_falls_back_to_the_original_but_changing_does_not(mode):
    """Or deleting a copy twice would delete the original."""
    enforcement.configure(mode)
    with use_scope(OTHER):
        assert choose([ORIGINAL]) is ORIGINAL
        assert choose([ORIGINAL], changing=True) is None


@pytest.mark.parametrize('namespace', ['home', 'default'])
@pytest.mark.parametrize('changing', [False, True])
def test_in_enforce_only_what_can_be_used_is_chosen(namespace, changing, enforce):
    with use_scope(OTHER):
        assert choose([copy(namespace, True)], changing) is None


def test_without_a_header_an_id_means_the_original_until_enforced():
    """So that nothing that works today stops."""
    for mode in ('off', 'report'):
        enforcement.configure(mode)
        for scope in (without_header(), without_header('other')):
            with use_scope(scope):
                assert choose(BOTH) is choose(BOTH, changing=True) is ORIGINAL


def test_without_an_original_an_id_alone_means_nothing():
    assert choose([COPY]) is None
    assert choose([]) is None


def test_of_two_things_with_one_name_the_older_is_meant():
    older, newer = copy('home', True, day=1), copy('other', True, day=2)
    for order in ([older, newer], [newer, older]):
        assert choose(order) is older
        with use_scope(OTHER):
            assert choose(order) is newer


def test_links_are_followed_from_what_they_are_in():
    with use_scope(HOME):
        with seen_from('other'):
            assert choose(BOTH) is COPY
            # An id means the same to system code as to who called it.
            with system_scope('test'):
                assert choose(BOTH) is COPY
            # A new scope starts over.
            with use_scope(whole_deployment()):
                assert choose(BOTH) is ORIGINAL
        assert choose(BOTH) is ORIGINAL


def test_a_program_without_scopes_gets_the_original(monkeypatch):
    monkeypatch.setattr(copies, '_view', lambda: (None, None))
    with use_scope(OTHER):
        assert choose(BOTH) is ORIGINAL


# --- Caches and files ------------------------------------------------------------


def test_a_cache_entry_holds_every_copy():
    entry = to_cache(
        [copy('home', True, text='original'), copy('other', text='copy')],
        lambda row: {'text': row.text},
    )

    assert from_cache(entry) == {'text': 'original'}
    with use_scope(OTHER):
        assert from_cache(entry) == {'text': 'copy'}


def test_a_deleted_copy_in_a_cache_does_not_lead_to_the_original():
    entry = to_cache(
        [
            copy('home', True, is_deleted=False),
            copy('other', is_deleted=True),
        ],
        lambda row: {},
    )

    assert from_cache(entry) == {}
    with use_scope(OTHER):
        assert from_cache(entry) is None


def test_only_the_original_keeps_its_path():
    assert copies.file_path(ORIGINAL, 'kb_1/x') == 'kb_1/x'
    assert copies.file_path(COPY, 'kb_1/x') == 'namespaces/other/kb_1/x'


# --- The repository ----------------------------------------------------------------


@pytest.fixture
async def insert(test_session):
    async with test_session() as session:
        for name in ('home', 'other', 'plain'):
            session.add(Namespace(id=name, name=f'name-of-{name}'))
        await session.commit()

    async def insert(model, **values):
        async with test_session() as session:
            await insert_minimal_row(session, model.__table__, **values)
            await session.commit()

    return insert


@pytest.fixture
async def agents(insert, db_client):
    await insert(Agent, id=ID, name='x', namespace='home', current_version=1)
    await insert(
        Agent, id=ID, name='x', namespace='other', is_original=False, current_version=2
    )
    return SQLAlchemyRepository(model=Agent, db_client=db_client)


async def left(repository, id=ID):
    return {row.namespace_id for row in await repository.find_copies(id)}


async def test_finding_by_id(agents):
    async def version(**filters):
        found = await agents.find_one(id=ID, **filters)
        return found and found.current_version

    assert await version() == 1
    assert await version(namespace_id='other') == 2
    assert await version(namespace_id='plain') is None
    with use_scope(OTHER):
        assert await version() == 2
        assert [row.current_version for row in await agents.find(id=[ID])] == [2]
        assert await agents.count(id=ID) == 1
        # What a copy fails, the original does not make up for.
        assert await version(current_version=1) is None
    with use_scope(PLAIN):
        assert await version() == 1
        assert await agents.find_one(id=ID, changing=True) is None


async def test_changing_by_id(agents):
    with use_scope(OTHER):
        changed = await agents.find_one_and_update(
            {'id': ID}, refresh=True, current_version=5
        )
        assert changed.namespace_id == 'other'
    with use_scope(PLAIN):
        assert not await agents.find_one_and_update({'id': ID}, current_version=6)

    versions = {row.namespace_id: row.current_version for row in await agents.find()}
    assert versions == {'home': 1, 'other': 5}


async def test_deleting_a_copy_twice_leaves_the_original(agents):
    for _ in range(2):
        with use_scope(OTHER):
            await agents.delete_all(id=ID)
    assert await left(agents) == {'home'}


async def test_deleting_without_a_namespace_deletes_the_original(agents):
    for _ in range(2):
        await agents.delete_all(id=ID)
    assert await left(agents) == {'other'}
    assert await agents.find_one(id=ID) is None


async def test_deleting_in_the_callers_transaction(agents, test_session):
    async with test_session() as session:
        with use_scope(OTHER):
            await agents.delete_all(id=ID, session=session)
        await session.commit()
    assert await left(agents) == {'home'}


async def test_each_of_several_ids_means_one(agents, insert):
    only_in_other = uuid.uuid4()
    await insert(Agent, id=only_in_other, name='y', namespace='other')

    found = await agents.find(id=[ID, only_in_other], order_by=('name', 'desc'))

    assert [(row.name, row.namespace_id) for row in found] == [
        ('y', 'other'),
        ('x', 'home'),
    ]


async def test_a_deleted_copy_does_not_lead_to_the_original(insert, db_client):
    await insert(LlmInferenceConfig, id=ID, namespace='home')
    await insert(
        LlmInferenceConfig,
        id=ID,
        namespace='other',
        is_original=False,
        is_deleted=True,
    )
    configs = SQLAlchemyRepository(model=LlmInferenceConfig, db_client=db_client)

    with use_scope(OTHER):
        assert await configs.find_one(id=ID, is_deleted=False) is None
    assert (await configs.find_one(id=ID, is_deleted=False)).namespace_id == 'home'


async def test_finding_by_name(insert, db_client):
    apps = SQLAlchemyRepository(model=OAuthApp, db_client=db_client)

    async def add(namespace, day):
        created = datetime(2026, 1, day)
        await insert(OAuthApp, name='x', namespace=namespace, created_at=created)

    await add('other', 1)
    await add('home', 2)

    async def found(**filters):
        row = await apps.find_one(name='x', **filters)
        return row and row.namespace_id

    assert await found() == 'other'
    with use_scope(HOME):
        assert await found() == 'home'
        assert [row.namespace_id for row in await apps.find(name=['x'])] == ['home']
    with use_scope(PLAIN):
        assert await found() == 'other'
        assert await found(namespace_id='plain') is None

    # One that is deleted does not hide another that has its name.
    await apps.find_one_and_update(
        {'name': 'x', 'namespace_id': 'other'}, is_deleted=True
    )
    assert await found(is_deleted=False) == 'home'


async def test_names_that_nothing_is_found_by_still_match_everything(insert, db_client):
    for _ in range(2):
        await insert(Datasource, id=uuid.uuid4(), name='same', namespace='home')
    datasources = SQLAlchemyRepository(model=Datasource, db_client=db_client)

    assert len(await datasources.find(name='same')) == 2


async def test_a_child_has_to_say_which_parent(agents, db_client):
    versions = SQLAlchemyRepository(model=AgentVersion, db_client=db_client)
    for version, namespace_id in ((1, 'home'), (2, 'other')):
        await versions.create(agent_id=ID, version=version, namespace_id=namespace_id)

    found = await versions.find(agent_id=ID, namespace_id='other')

    assert [row.version for row in found] == [2]
    for lookup in (versions.find, versions.find_one, versions.count):
        with pytest.raises(TypeError):
            await lookup(agent_id=ID)
    with pytest.raises(TypeError):
        await versions.delete_all(agent_id=ID)
    with pytest.raises(TypeError):
        await versions.create(agent_id=ID, version=3)

    # The database takes the children along, and only its own.
    await agents.delete_all(id=ID, namespace_id='other')
    assert [row.version for row in await versions.find()] == [1]


async def test_saving_has_to_say_in_which_namespace(insert, db_client):
    secrets = SQLAlchemyRepository(model=Secret, db_client=db_client)

    with pytest.raises(TypeError):
        await secrets.upsert({'name': 'KEY'}, value='v')

    for namespace_id in ('home', 'other'):
        await secrets.upsert(
            {'name': 'KEY', 'namespace_id': namespace_id}, value=namespace_id
        )
    assert {row.value for row in await secrets.find()} == {'home', 'other'}


async def test_in_enforce_a_caller_only_gets_their_own(agents, enforce):
    with use_scope(OTHER):
        assert (await agents.find_one(id=ID)).namespace_id == 'other'
    with use_scope(PLAIN):
        assert await agents.find_one(id=ID) is None


# --- Queries written by hand ----------------------------------------------------------


async def test_whose_copy_an_id_means(agents, test_session):
    async with test_session() as session:

        async def whose(id=ID, **options):
            return await find_namespace_of(session, Agent, id, **options)

        assert await whose() == 'home'
        assert await whose(uuid.uuid4()) is None
        with use_scope(OTHER):
            assert await whose() == 'other'
        with use_scope(PLAIN):
            assert await whose() == 'home'
            assert await whose(changing=True) is None


async def test_which_links_mean_a_row(insert, db_client, test_session):
    """A connection's app is the one in its namespace, or else the original."""
    await insert(OAuthApp, id=ID, name='x', namespace='home')
    await insert(OAuthApp, id=ID, name='x', namespace='other', is_original=False)
    for namespace in ('home', 'other', 'plain'):
        await insert(
            EmailConnection,
            oauth_app_id=ID,
            namespace=namespace,
            mailbox_email=namespace,
        )
    apps = SQLAlchemyRepository(model=OAuthApp, db_client=db_client)
    expected = {'home': {'home', 'plain'}, 'other': {'other'}}

    async with test_session() as session:
        for app in await apps.find_copies(ID):
            found = await session.scalars(
                select(EmailConnection.namespace_id).where(
                    EmailConnection.oauth_app_id == app.id,
                    copies.leads_to(EmailConnection.namespace_id, app),
                )
            )
            assert set(found) == expected[app.namespace_id]

        joined = await session.execute(
            select(EmailConnection.namespace_id, OAuthApp.namespace_id).join(
                OAuthApp,
                (OAuthApp.id == EmailConnection.oauth_app_id)
                & copies.leads_to_target(EmailConnection.namespace_id, OAuthApp),
            )
        )
        assert set(joined.tuples()) == {
            ('home', 'home'),
            ('plain', 'home'),
            ('other', 'other'),
        }


async def test_knowledge_bases_can_share_a_name(insert, db_client):
    for namespace in ('home', 'other'):
        await insert(KnowledgeBase, name='faq', type='text', namespace=namespace)
    bases = SQLAlchemyRepository(model=KnowledgeBase, db_client=db_client)

    with use_scope(OTHER):
        assert (await bases.find_one(name='faq')).namespace_id == 'other'
