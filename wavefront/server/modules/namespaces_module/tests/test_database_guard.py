"""Every query and every save is held to the caller's namespace.

``a`` and ``b`` each have a workflow with a pipeline, and so does ``default``. These
are ids: here nothing knows a namespace by its name.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from authz_module import AccessDenied
from authz_module.scope import (
    narrowed_to,
    use_scope,
    whole_deployment,
    without_header,
)
from db_repo_module.copies import find_namespace_of
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.chat_session import ChatSession
from db_repo_module.models.chatbot import Chatbot
from db_repo_module.models.knowledge_base_documents import KnowledgeBaseDocuments
from db_repo_module.models.knowledge_bases import KnowledgeBase
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.scheduled_job import ScheduledJob
from db_repo_module.models.scheduled_job_execution import ScheduledJobExecution
from db_repo_module.models.secret import Secret
from db_repo_module.models.user import User
from db_repo_module.models.voice_agent import VoiceAgent
from db_repo_module.models.voice_agent_tool import VoiceAgentTool
from db_repo_module.models.voice_agent_tool_association import VoiceAgentToolAssociation
from db_repo_module.models.workflow import Workflow
from db_repo_module.models.workflow_pipeline import WorkflowPipeline
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row
from namespaces_module import enforcement as guard
from namespaces_module.enforcement import UncheckableStatement, start_enforcement
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.orm import Session, aliased, joinedload

A = narrowed_to('a')
B = narrowed_to('b')
DEFAULT = narrowed_to('default')
CHECKED = {'namespace_checked': True}


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    start_enforcement('off')


@pytest.fixture
async def rows(test_session):
    """Ids by namespace."""
    found = {}
    async with test_session() as session:
        session.add_all([Namespace(id=id, name=f'name-of-{id}') for id in ('a', 'b')])
        await session.flush()
        for name in ('a', 'b', 'default'):
            workflow = Workflow(id=uuid.uuid4(), name=f'w-{name}', namespace_id=name)
            session.add(workflow)
            await session.flush()
            pipeline = new_pipeline(workflow.id, name)
            session.add(pipeline)
            await session.flush()
            found[name] = SimpleNamespace(workflow=workflow.id, pipeline=pipeline.id)
        await session.commit()
    return found


@pytest.fixture
def run(test_session):
    """Run something in its own session and scope, and commit."""

    async def run_in(scope, work):
        async with test_session() as session:
            with use_scope(scope):
                result = await work(session)
                await session.commit()
                return result

    return run_in


def new_pipeline(workflow_id, namespace_id):
    return WorkflowPipeline(
        id=uuid.uuid4(),
        name='p',
        workflow_version=1,
        workflow_id=workflow_id,
        namespace_id=namespace_id,
    )


def add(*new):
    async def work(session):
        session.add_all(new)

    return work


def change(model, id, **values):
    async def work(session):
        row = await session.scalar(
            select(model).where(model.id == id), execution_options=CHECKED
        )
        for name, value in values.items():
            setattr(row, name, value)

    return work


def execute(statement):
    async def work(session):
        return (await session.execute(statement)).rowcount

    return work


def read(statement):
    async def work(session):
        return sorted(map(str, await session.scalars(statement)))

    return work


async def refused_with(run, scope, work):
    with pytest.raises(AccessDenied) as refused:
        await run(scope, work)
    return refused.value.decision.status_code


# --- The setting ---------------------------------------------------------------


def installed():
    return [event.contains(Session, *listener) for listener in guard._LISTENERS]


def test_off_checks_nothing_and_changing_the_setting_installs_it_once():
    start_enforcement('off')
    assert installed() == [False, False]

    start_enforcement('report')
    start_enforcement('enforce')
    assert installed() == [True, True]

    start_enforcement('off')
    assert installed() == [False, False]


def test_a_typo_stops_the_start_up():
    with pytest.raises(ValueError):
        start_enforcement('enforced')


# --- Reads ---------------------------------------------------------------------

W, P = Workflow, WorkflowPipeline
ALL = ['w-a', 'w-b', 'w-default']

NAMES = {
    'column': select(W.name),
    'function': select(func.lower(W.name)),
    'join': select(W.name).join(P, P.workflow_id == W.id),
    'child joined to its parent': select(W.name)
    .select_from(P)
    .join(W, W.id == P.workflow_id),
    'subquery': select(select(W.name).subquery().c.name),
    'cte': select(select(W.name).cte().c.name),
    'raw condition': select(W.name).where(text("name <> ''")),
}


@pytest.mark.parametrize('shape', NAMES)
async def test_a_query_sees_its_own_namespace_only(rows, run, shape):
    query = read(NAMES[shape])
    start_enforcement('enforce')

    assert await run(A, query) == ['w-a']
    assert await run(B, query) == ['w-b']
    assert await run(DEFAULT, query) == ['w-default']
    assert await run(whole_deployment(), query) == ALL


COUNTS = {
    'count of a model': select(func.count()).select_from(W),
    'count of a child': select(func.count()).select_from(P),
    'count in a subquery': select(
        select(func.count()).select_from(W).scalar_subquery()
    ),
}


@pytest.mark.parametrize('shape', COUNTS)
async def test_counts_leave_out_what_is_hidden(rows, run, shape):
    start_enforcement('enforce')

    assert await run(A, read(COUNTS[shape])) == ['1']
    assert await run(whole_deployment(), read(COUNTS[shape])) == ['3']


async def test_a_row_can_only_be_fetched_by_id_if_visible(rows, run):
    async def get(session):
        found = [
            await session.get(W, (rows[name].workflow, name)) for name in ('a', 'b')
        ]
        return [row and row.name for row in found]

    start_enforcement('enforce')

    assert await run(A, get) == ['w-a', None]


async def test_the_same_query_is_not_answered_from_another_namespaces_cache(rows, run):
    """SQLAlchemy keeps the SQL of a statement and reuses it."""
    start_enforcement('enforce')
    query = read(NAMES['column'])

    for _ in range(3):
        assert await run(A, query) == ['w-a']
        assert await run(B, query) == ['w-b']


other = aliased(W)
UNFILTERABLE = {
    'raw SQL': text('SELECT name FROM workflows'),
    'bare table': select(W.__table__.c.name),
    'alias': select(other.name),
    'union': select(W.name).union(select(W.name)),
    'only in the condition': select(User.id).where(W.name == 'w-b'),
    'only a window function': select(func.row_number().over(order_by=W.name)),
    'joined loading': select(P).options(joinedload(P.workflow)),
}


@pytest.mark.parametrize('shape', UNFILTERABLE)
async def test_what_cannot_be_filtered_is_refused_not_let_through(rows, run, shape):
    start_enforcement('enforce')
    query = read(UNFILTERABLE[shape])

    with pytest.raises(UncheckableStatement):
        await run(A, query)
    await run(whole_deployment(), query)


async def test_a_statement_checked_by_hand_is_left_alone(rows, run):
    start_enforcement('enforce')
    query = text('SELECT name FROM workflows').execution_options(**CHECKED)

    assert await run(A, read(query)) == ALL


async def test_without_a_scope_only_global_tables_can_be_read(rows, run):
    start_enforcement('enforce')

    assert await run(None, read(select(User.id))) == []
    assert await refused_with(run, None, read(select(W.name))) == 400
    assert await refused_with(run, None, read(select(P.id))) == 400


# --- Report --------------------------------------------------------------------


async def test_report_answers_as_today_and_logs_the_difference(rows, run, caplog):
    start_enforcement('report')

    assert await run(A, read(select(W.name))) == ALL
    assert 'would_refuse mode=report what=workflows' in caplog.text

    caplog.clear()
    own = select(W.name).where(W.name == 'w-a')
    assert await run(A, read(own)) == ['w-a']
    assert await run(None, read(select(User.id))) == []
    assert 'would_refuse' not in caplog.text


@pytest.mark.parametrize('shape', UNFILTERABLE)
async def test_report_never_refuses(rows, run, shape):
    start_enforcement('report')

    await run(A, read(UNFILTERABLE[shape]))
    await run(None, read(UNFILTERABLE[shape]))


async def test_a_failing_second_query_does_not_lose_the_callers_work(
    rows, run, monkeypatch, caplog
):
    fails = guard.with_loader_criteria(W, func.no_such_function(W.id).is_(True))
    monkeypatch.setattr(guard, '_read_criteria', lambda scope, tables: (fails,))
    start_enforcement('report')

    async def add_then_read(session):
        session.add(Workflow(id=uuid.uuid4(), name='new', namespace_id='a'))
        await session.flush()
        return sorted(await session.scalars(select(W.name)))

    assert await run(A, add_then_read) == ['new', *ALL]
    assert 'namespace_check_failed' in caplog.text
    start_enforcement('off')
    assert await run(None, read(select(W.name))) == ['new', *ALL]


async def test_report_saves_what_enforce_would_refuse(rows, run, caplog):
    start_enforcement('report')

    await run(A, change(W, rows['b'].workflow, name='changed'))

    assert 'would_refuse' in caplog.text
    start_enforcement('off')
    assert 'changed' in await run(None, read(select(W.name)))


SECRET, OTHER_SECRET = str(uuid.uuid4()), str(uuid.uuid4())


@pytest.fixture
async def secrets(rows, test_session, db_client):
    """`a` has the original and `b` a copy. `default` has another of that name."""
    async with test_session() as session:
        for day, (namespace, id, is_original) in enumerate(
            [
                ('a', SECRET, True),
                ('b', SECRET, False),
                ('default', OTHER_SECRET, True),
            ],
            1,
        ):
            await insert_minimal_row(
                session,
                Secret.__table__,
                id=id,
                name='KEY',
                namespace=namespace,
                is_original=is_original,
                created_at=datetime(2026, 1, day),
            )
        await session.commit()
    return SQLAlchemyRepository(model=Secret, db_client=db_client)


async def namespace_of(secrets, **how):
    async with secrets.session() as session:
        return await find_namespace_of(session, Secret, SECRET, **how)


def found(rows):
    return sorted(row.namespace_id for row in rows)


LOOKUPS = {
    'by id': lambda secrets: secrets.find_one(id=SECRET),
    'by name': lambda secrets: secrets.find_one(name='KEY'),
    'to change it': lambda secrets: secrets.find_one(id=SECRET, changing=True),
    'several': lambda secrets: secrets.find(id=[SECRET, OTHER_SECRET]),
    'only where': namespace_of,
    'only where, to change it': lambda secrets: namespace_of(secrets, changing=True),
}
# In `report`, and what the same request gets in `enforce`.
SCOPES = {
    'the original': (A, A),
    'a copy': (B, B),
    'neither': (DEFAULT, DEFAULT),
    'no header': (without_header(), DEFAULT),
    'an address of the original': (without_header('a'), A),
    'an address of a copy': (without_header('b'), B),
}


@pytest.mark.parametrize('reported, enforced', SCOPES.values(), ids=SCOPES)
@pytest.mark.parametrize('lookup', LOOKUPS.values(), ids=LOOKUPS)
async def test_report_logs_a_lookup_if_enforce_finds_another(
    secrets, caplog, lookup, reported, enforced
):
    """Not because another namespace has the same id or name."""

    async def look_up(scope):
        with use_scope(scope):
            try:
                answer = await lookup(secrets)
            except AccessDenied:
                return 'refused'
        if isinstance(answer, Secret):
            return answer.namespace_id
        return found(answer) if isinstance(answer, list) else answer

    start_enforcement('report')
    today = await look_up(reported)
    logged = 'would_refuse' in caplog.text
    start_enforcement('enforce')

    assert logged == (await look_up(enforced) != today)
    assert 'namespace_check_failed' not in caplog.text


async def test_report_logs_neither_all_nor_nothing(secrets, caplog):
    """Or the test above could pass with a check that does nothing."""
    start_enforcement('report')
    for scope, logged in ((A, False), (B, False), (DEFAULT, True)):
        caplog.clear()
        with use_scope(scope):
            assert await secrets.find_one(id=SECRET)
        assert ('would_refuse' in caplog.text) == logged


# --- Creating ------------------------------------------------------------------


def new_workflow(**values):
    return Workflow(id=uuid.uuid4(), name='new', **values)


MODES = pytest.mark.parametrize('mode', ['off', 'report', 'enforce'])
WHERE_IT_IS = select(W.namespace_id).where(W.name == 'new')


@MODES
async def test_a_new_row_gets_the_callers_namespace(rows, run, caplog, mode):
    start_enforcement(mode)

    await run(A, add(new_workflow()))

    assert 'would_refuse' not in caplog.text
    assert await run(whole_deployment(), read(WHERE_IT_IS)) == ['a']


@MODES
async def test_a_new_row_keeps_the_namespace_it_names(rows, run, mode):
    start_enforcement(mode)

    await run(B, add(new_workflow(namespace_id='b')))

    assert await run(whole_deployment(), read(WHERE_IT_IS)) == ['b']


@pytest.mark.parametrize('mode', ['off', 'report'])
@pytest.mark.parametrize('scope', [None, whole_deployment(), without_header()])
async def test_without_a_namespace_a_new_row_goes_to_default(rows, run, mode, scope):
    start_enforcement(mode)

    # Workflows always name one.
    await run(scope, add(KnowledgeBase(name='new', type='text')))

    query = select(KnowledgeBase.namespace_id)
    assert await run(whole_deployment(), read(query)) == ['default']


@MODES
async def test_a_new_row_never_goes_to_a_mistyped_namespace(rows, run, mode):
    start_enforcement(mode)

    assert await refused_with(run, narrowed_to('mistyped'), add(new_workflow())) == 404


@pytest.mark.parametrize(
    'scope, values, status',
    [
        (A, {'namespace_id': 'default'}, 404),
        (A, {'namespace_id': 'b'}, 404),
        (A, {'namespace_id': 'mistyped'}, 404),
        (A, {'namespace_id': 'name-of-a'}, 404),
        (whole_deployment(), {}, 400),
        (whole_deployment(), {'namespace_id': 'mistyped'}, 404),
        (None, {'namespace_id': 'a'}, 400),
        (None, {}, 400),
    ],
)
async def test_a_new_row_is_refused(rows, run, scope, values, status):
    start_enforcement('enforce')

    assert await refused_with(run, scope, add(new_workflow(**values))) == status


# --- Changing and deleting -----------------------------------------------------


@pytest.mark.parametrize(
    'owner, values',
    [
        ('default', {'name': 'x'}),
        ('b', {'name': 'x'}),
        ('a', {'namespace_id': 'b'}),
        ('b', {'namespace_id': 'a'}),
        ('default', {'namespace_id': 'a'}),
    ],
)
async def test_edits_and_moves_need_both_sides(rows, run, owner, values):
    start_enforcement('enforce')

    work = change(W, rows[owner].workflow, **values)

    assert await refused_with(run, A, work) == 404


async def test_a_namespace_may_edit_and_delete_its_own(rows, run):
    start_enforcement('enforce')

    await run(A, change(W, rows['a'].workflow, name='renamed'))
    assert await run(A, execute(delete(P).where(P.id == rows['a'].pipeline))) == 1
    assert await run(A, execute(delete(W).where(W.name == 'renamed'))) == 1


async def test_deleting_a_loaded_row_of_another_is_refused(rows, run):
    async def remove(session):
        theirs = select(P).where(P.id == rows['b'].pipeline)
        await session.delete(await session.scalar(theirs, execution_options=CHECKED))

    start_enforcement('enforce')

    assert await refused_with(run, A, remove) == 404


async def test_bulk_writes_only_touch_ones_own_rows(rows, run):
    """What is hidden is simply not there."""
    start_enforcement('enforce')
    rename = update(W).values(name='x')

    assert await run(A, execute(rename.where(W.name == 'w-b'))) == 0
    assert await run(A, execute(rename)) == 1
    assert await run(A, execute(delete(P))) == 1

    assert await run(whole_deployment(), read(select(W.name))) == [*ALL[1:], 'x']
    left = await run(whole_deployment(), read(select(P.namespace_id)))
    assert left == ['b', 'default']


async def test_report_says_when_a_bulk_write_would_change_less(rows, run, caplog):
    start_enforcement('report')
    rename = update(W).values(name='x')

    assert await run(A, execute(rename.where(W.name == 'w-a'))) == 1
    assert 'would_refuse' not in caplog.text
    assert await run(A, execute(rename)) == 3
    assert 'would_refuse mode=report what=workflows' in caplog.text


@pytest.mark.parametrize('column', ['namespace_id', W.__table__.c.namespace])
async def test_bulk_writes_cannot_move_rows(rows, run, column):
    start_enforcement('enforce')
    move = update(W).where(W.name == 'w-a').values({column: 'b'})

    with pytest.raises(UncheckableStatement):
        await run(A, execute(move))


# --- Children ------------------------------------------------------------------


@pytest.mark.parametrize('owner', ['default', 'b'])
async def test_a_child_needs_a_parent_that_can_be_used(rows, run, owner):
    start_enforcement('enforce')
    await run(A, add(new_pipeline(rows['a'].workflow, 'a')))

    theirs = new_pipeline(rows[owner].workflow, owner)
    assert await refused_with(run, A, add(theirs)) == 404
    # Taking someone else's child is no different.
    move = change(P, rows[owner].pipeline, workflow_id=rows['a'].workflow)
    assert await refused_with(run, A, move) == 404


async def test_a_child_can_be_saved_together_with_its_parent(rows, run):
    start_enforcement('enforce')
    parent = new_workflow()

    await run(A, add(new_pipeline(parent.id, 'a'), parent))
    by_object = WorkflowPipeline(
        id=uuid.uuid4(),
        name='p',
        workflow_version=1,
        workflow=Workflow(name='by-object', namespace_id='a'),
    )
    await run(A, add(by_object))


@pytest.fixture
async def others(rows, test_session):
    """Ids of things in `default`, and of a few in `a` and `b`."""
    ids = SimpleNamespace(
        chatbot=uuid.uuid4(),
        knowledge_base=uuid.uuid4(),
        document=uuid.uuid4(),
        job=uuid.uuid4(),
        voice_agent=uuid.uuid4(),
        own_voice_agent=uuid.uuid4(),
        own_tool=uuid.uuid4(),
        hidden_tool=uuid.uuid4(),
        user=uuid.uuid4(),
    )
    async with test_session() as session:

        async def insert(model, id, **values):
            await insert_minimal_row(session, model.__table__, id=id, **values)

        await insert(User, ids.user)
        await insert(Chatbot, ids.chatbot, namespace='default')
        await insert(KnowledgeBase, ids.knowledge_base, type='text')
        await insert(
            KnowledgeBaseDocuments,
            ids.document,
            knowledge_base_id=ids.knowledge_base,
            namespace='default',
        )
        await insert(ScheduledJob, ids.job, namespace='a')
        await insert(VoiceAgent, ids.voice_agent, name='of default')
        await insert(VoiceAgent, ids.own_voice_agent, name='own', namespace='a')
        await insert(VoiceAgentTool, ids.own_tool, name='own', namespace='a')
        await insert(VoiceAgentTool, ids.hidden_tool, name='hidden', namespace='b')
        await session.commit()
    return ids


async def test_a_chatbot_is_used_from_its_own_namespace(others, run):
    start_enforcement('enforce')
    chat_id = uuid.uuid4()

    def chat(id):
        return ChatSession(
            id=id,
            chatbot_id=others.chatbot,
            namespace_id='default',
            user_id=others.user,
            system_prompt_snapshot='',
        )

    await run(DEFAULT, add(chat(chat_id)))
    await run(DEFAULT, change(ChatSession, chat_id, title='renamed'))

    assert await refused_with(run, A, add(chat(uuid.uuid4()))) == 404
    rename = change(ChatSession, chat_id, title='again')
    assert await refused_with(run, A, rename) == 404


async def test_documents_are_added_and_deleted_from_their_own_namespace(others, run):
    start_enforcement('enforce')

    def document():
        return KnowledgeBaseDocuments(
            id=uuid.uuid4(),
            knowledge_base_id=others.knowledge_base,
            namespace_id='default',
            file_path='p',
            file_name='n',
            file_type='t',
            file_size=1,
        )

    remove = delete(KnowledgeBaseDocuments).where(
        KnowledgeBaseDocuments.id == others.document
    )

    assert await refused_with(run, A, add(document())) == 404
    assert await run(A, execute(remove)) == 0
    await run(DEFAULT, add(document()))
    assert await run(DEFAULT, execute(remove)) == 1


async def test_a_voice_agent_link_follows_the_agent_and_needs_a_visible_tool(
    others, run
):
    def link(agent, tool, namespace_id='a'):
        return add(
            VoiceAgentToolAssociation(
                id=uuid.uuid4(),
                voice_agent_id=agent,
                tool_id=tool,
                namespace_id=namespace_id,
            )
        )

    start_enforcement('enforce')

    await run(A, link(others.own_voice_agent, others.own_tool))
    of_default = link(others.voice_agent, others.own_tool, 'default')
    assert await refused_with(run, A, of_default) == 404
    hidden = link(others.own_voice_agent, others.hidden_tool)
    assert await refused_with(run, A, hidden) == 404


async def test_only_the_system_records_job_runs(others, run, caplog):
    start_enforcement('enforce')
    execution = ScheduledJobExecution(scheduled_job_id=others.job)
    every = delete(ScheduledJobExecution)

    assert await refused_with(run, A, add(execution)) == 403
    assert await refused_with(run, A, execute(every)) == 403
    assert await run(whole_deployment(), execute(every)) == 0

    start_enforcement('report')
    caplog.clear()
    assert await run(A, execute(every)) == 0
    assert 'Only the system may change this' in caplog.text


# --- Records -------------------------------------------------------------------


def new_run(namespace_id):
    return AsyncAgenticExecution(
        id=uuid.uuid4(),
        namespace_id=namespace_id,
        entity_type='agent',
        entity_id=uuid.uuid4(),
        status='pending',
    )


async def test_run_history_is_the_callers_own(rows, run):
    start_enforcement('enforce')
    # Saying that something happened is never refused.
    await run(A, add(*map(new_run, ('a', 'b', 'default', None))))
    history = read(select(AsyncAgenticExecution.namespace_id))

    assert await run(A, history) == ['a']
    assert await run(DEFAULT, history) == ['default']
    assert await run(whole_deployment(), history) == ['None', 'a', 'b', 'default']


async def test_report_without_a_header_answers_as_today(rows, run, caplog):
    """And says what `enforce`, which holds it to `default`, would do."""
    start_enforcement('report')
    nobody = without_header()

    assert await run(nobody, read(select(W.name).where(W.name == 'w-default'))) == [
        'w-default'
    ]
    await run(nobody, change(Workflow, rows['default'].workflow, name='new'))
    # Would go to `default` as well.
    await run(nobody, add(KnowledgeBase(name='new', type='text')))
    assert 'would_refuse' not in caplog.text

    assert await run(nobody, read(select(W.name))) == ['new', 'w-a', 'w-b']
    assert 'scope=default,no-header' in caplog.text
    caplog.clear()
    await run(nobody, change(Workflow, rows['a'].workflow, name='changed'))
    assert 'scope=default,no-header' in caplog.text
    assert 'changed' in await run(whole_deployment(), read(select(W.name)))
