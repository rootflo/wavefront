"""Jobs are claimed for the whole deployment; each one runs for its namespace."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from authz_module.scope import (
    current_scope,
    narrowed_to,
    system_scope,
    use_scope,
    whole_deployment,
)
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.namespace import Namespace
from db_repo_module.models.scheduled_job import ScheduledJob
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing.db import insert_minimal_row

from floware.services.scheduled_job_service import ScheduledJobService


def _job(namespace):
    return {
        'id': f'job-{namespace}',
        'job_type': 'scheduled_query',
        'payload': {},
        'cron_expr': '0 9 * * *',
        'timezone': 'UTC',
        'next_run_at': datetime.now(timezone.utc),
        'retry_count': 0,
        'max_retries': 3,
        'namespace': namespace,
    }


def _service(jobs):
    seen = {'jobs': []}
    service = ScheduledJobService.__new__(ScheduledJobService)

    async def claim(batch_size):
        seen['claim'] = current_scope()
        return jobs

    async def execute(payload, tz):
        seen['jobs'].append(current_scope())

    async def unlock(**kwargs):
        seen['unlock'] = current_scope()

    service.claim_due_jobs = claim
    service._execute_scheduled_query_job = execute
    service._create_execution_lock = AsyncMock(return_value=(True, 'key'))
    service._unlock_job = unlock
    service._complete_execution = AsyncMock()
    return service, seen


def test_each_job_runs_for_its_own_namespace():
    service, seen = _service([_job('one'), _job('two'), _job('default')])

    # A plain test: the scheduler's threads have no event loop either.
    service.process_due_jobs_sync()

    assert seen['claim'] == whole_deployment()
    assert seen['jobs'] == [
        narrowed_to('one'),
        narrowed_to('two'),
        narrowed_to('default'),
    ]
    assert seen['unlock'] == whole_deployment()
    assert current_scope() is None


async def test_a_failing_job_does_not_leave_its_scope_behind():
    service, seen = _service([])
    service._execute_scheduled_query_job = AsyncMock(side_effect=RuntimeError('boom'))

    with system_scope('test'):
        await service._run_job(_job('one'))

    assert seen['unlock'] == whole_deployment()


def test_stale_locks_are_recovered_for_the_whole_deployment():
    service, _ = _service([])
    seen = []

    async def recover():
        seen.append(current_scope())

    service.recover_stale_locks = recover
    service.recover_stale_locks_sync()

    assert seen == [whole_deployment()]


async def test_the_claim_returns_the_namespace():
    executed = []

    async def execute(statement, params):
        executed.append(str(statement))
        return MagicMock(fetchall=MagicMock(return_value=[]))

    session = MagicMock(execute=execute)
    session.begin.return_value.__aenter__ = AsyncMock()
    session.begin.return_value.__aexit__ = AsyncMock(return_value=False)
    service = ScheduledJobService.__new__(ScheduledJobService)
    service.worker_id = 'w1'
    service.db_client = MagicMock()
    service.db_client.session.return_value.__aenter__ = AsyncMock(return_value=session)
    service.db_client.session.return_value.__aexit__ = AsyncMock(return_value=False)

    await service.claim_due_jobs()

    assert 'sj.namespace' in executed[0].split('RETURNING')[1]


@pytest.mark.parametrize(
    'scope, listed',
    [
        (narrowed_to('ns-b'), {'ns-b'}),
        (narrowed_to('ns-a'), {'ns-a', 'ns-c'}),
        (whole_deployment(), {'ns-a', 'ns-c'}),
    ],
)
async def test_jobs_of_a_datasource_are_those_that_mean_it(
    scope, listed, test_session, db_client
):
    """``ns-a`` has the original, ``ns-b`` a copy, and ``ns-c`` uses the original."""
    datasource_id = uuid4()
    async with test_session() as session:
        session.add_all([Namespace(id=f'ns-{n}', name=n) for n in ('a', 'b', 'c')])
        await session.commit()
    async with test_session() as session:
        for namespace, is_original in (('ns-a', True), ('ns-b', False)):
            await insert_minimal_row(
                session,
                Datasource.__table__,
                id=datasource_id,
                namespace=namespace,
                is_original=is_original,
                name=f'in-{namespace}',
                config={},
            )
        for namespace in ('ns-a', 'ns-b', 'ns-c'):
            await insert_minimal_row(
                session,
                ScheduledJob.__table__,
                namespace=namespace,
                payload={'datasource_id': str(datasource_id)},
            )
        await session.commit()
    service = ScheduledJobService.__new__(ScheduledJobService)
    service.db_client = db_client
    service.datasource_repository = SQLAlchemyRepository(Datasource, db_client)

    with use_scope(scope):
        jobs = await service.list_jobs(
            payload_filters={'datasource_id': str(datasource_id)}
        )

    assert {job.namespace_id for job in jobs} == listed
