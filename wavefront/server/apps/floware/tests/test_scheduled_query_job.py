from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from floware.services.scheduled_job_service import ScheduledJobService


def _service(results_by_query_id):
    """A ScheduledJobService with only what the scheduled_query path touches."""
    service = ScheduledJobService.__new__(ScheduledJobService)
    service.dynamic_query_service = MagicMock()
    service.dynamic_query_service.get_dynamic_yaml_query = AsyncMock(
        side_effect=lambda datasource_id, query_id: ([{'id': query_id}], query_id)
    )

    plugin = MagicMock()

    async def execute(yaml_query, rls, filter_expr, offset, limit, params):
        outcome = results_by_query_id[yaml_query[0]['id']]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    plugin.execute_dynamic_query = AsyncMock(side_effect=execute)
    service._get_datasource_plugin = AsyncMock(return_value=(plugin, 'pg', 'ds-1'))
    service._validate_email_connection = AsyncMock()
    return service, plugin


def _ok(rows):
    return {'q': {'status': 'success', 'result': rows}}


async def test_runs_every_query_without_rls_and_discards_rows():
    service, plugin = _service({'a': _ok([{'x': 1}]), 'b': _ok([])})
    payload = {
        'datasource_id': 'ds-1',
        'queries': [{'query_id': 'a', 'limit': 5}, {'query_id': 'b'}],
    }

    await service._execute_scheduled_query_job(payload, 'UTC')

    assert plugin.execute_dynamic_query.await_count == 2
    first_call = plugin.execute_dynamic_query.await_args_list[0].args
    assert first_call[1] is None  # no RLS filter
    assert first_call[4] == 5  # per-query limit applied


async def test_one_failing_query_fails_the_run_but_others_still_run():
    service, plugin = _service({'a': RuntimeError('boom'), 'b': _ok([{'x': 1}])})
    payload = {
        'datasource_id': 'ds-1',
        'queries': [{'query_id': 'a'}, {'query_id': 'b'}],
    }

    with pytest.raises(ValueError, match='1/2 queries: a'):
        await service._execute_scheduled_query_job(payload, 'UTC')
    assert plugin.execute_dynamic_query.await_count == 2


async def test_validate_payload_skips_email_checks_for_scheduled_query():
    service, _ = _service({})
    await service._validate_payload(
        'scheduled_query', {'datasource_id': 'ds-1', 'queries': [{'query_id': 'a'}]}
    )
    service._validate_email_connection.assert_not_awaited()

    await service._validate_payload(
        'email_dynamic_query',
        {'datasource_id': 'ds-1', 'queries': [{'query_id': 'a'}]},
    )
    service._validate_email_connection.assert_awaited_once()


@pytest.mark.parametrize(
    'job_type, payload, message',
    [
        ('scheduled_query', {'datasource_id': 'ds-1', 'queries': []}, 'non-empty'),
        ('scheduled_query', {'queries': [{'query_id': 'a'}]}, 'datasource_id'),
        ('nope', {'datasource_id': 'ds-1', 'queries': [{'query_id': 'a'}]}, 'job_type'),
    ],
)
async def test_validate_payload_rejects_bad_payloads(job_type, payload, message):
    service, _ = _service({})
    with pytest.raises(ValueError, match=message):
        await service._validate_payload(job_type, payload)


async def test_unresolvable_queries_fail_the_run_but_others_still_run():
    service, plugin = _service({'ok': _ok([{'x': 1}]), 'later': _ok([])})
    service.dynamic_query_service.get_dynamic_yaml_query = AsyncMock(
        side_effect=lambda datasource_id, query_id: (
            (None, None) if query_id == 'missing' else ([{'id': query_id}], query_id)
        )
    )

    async def get_plugin(datasource_id):
        if datasource_id == 'ds-broken':
            raise RuntimeError('datasource unavailable')
        return plugin, 'pg', datasource_id

    service._get_datasource_plugin = AsyncMock(side_effect=get_plugin)
    payload = {
        'datasource_id': 'ds-1',
        'queries': [
            {'query_id': 'missing'},
            {'query_id': 'ok'},
            {'query_id': 'bad_ds', 'datasource_id': 'ds-broken'},
            {'query_id': 'later'},
        ],
    }

    with pytest.raises(ValueError, match='2/4 queries: missing, bad_ds'):
        await service._execute_scheduled_query_job(payload, 'UTC')

    # Both resolvable queries ran; ds-1 was loaded once and reused.
    ran = [
        call.args[0][0]['id'] for call in plugin.execute_dynamic_query.await_args_list
    ]
    assert ran == ['ok', 'later']
    loaded = [call.args[0] for call in service._get_datasource_plugin.await_args_list]
    assert loaded.count('ds-1') == 1


@pytest.mark.parametrize('operation', ['create', 'update'])
async def test_malformed_filter_returns_400_before_saving(operation):
    from fastapi import HTTPException
    from floware.utils.scheduled_job_schema import (
        CreateScheduledJobRequest,
        UpdateScheduledJobRequest,
    )

    service, _ = _service({})
    # Importing floware.di normally starts the entire application.
    with patch.dict('sys.modules', {'floware.di.application_container': MagicMock()}):
        from floware.controllers.scheduled_job_controller import (
            create_scheduled_job,
            update_scheduled_job,
        )

    repo = service.scheduled_job_repository = AsyncMock()
    repo.find_one.return_value = MagicMock(job_type='scheduled_query')
    payload = {
        'datasource_id': 'ds-1',
        'queries': [{'query_id': 'a', 'filter': "region eq 'north' junk"}],
    }

    with pytest.raises(HTTPException) as error:
        if operation == 'create':
            request = CreateScheduledJobRequest(
                job_type='scheduled_query', cron_expr='0 0 * * *', payload=payload
            )
            await create_scheduled_job(MagicMock(), request, service, MagicMock())
        else:
            await update_scheduled_job(
                MagicMock(),
                'job-1',
                UpdateScheduledJobRequest(payload=payload),
                service,
                MagicMock(),
            )

    assert error.value.status_code == 400
    assert 'Invalid filter for query_id=a' in error.value.detail
    repo.create.assert_not_awaited()
    repo.find_one_and_update.assert_not_awaited()


async def test_validate_payload_accepts_a_lowercase_and_filter():
    service, _ = _service({})
    payload = {
        'datasource_id': 'ds-1',
        'filter': "region eq 'north' and tier eq 'gold'",
        'queries': [{'query_id': 'a'}],
    }

    await service._validate_payload('scheduled_query', payload)


async def test_same_query_name_on_two_datasources_resolves_each_separately():
    """The YAML cache is keyed by (datasource, query): a name shared by two
    datasources is looked up, and answered, once per datasource."""
    service, _ = _service({})
    service.dynamic_query_service.get_dynamic_yaml_query = AsyncMock(
        side_effect=lambda datasource_id, query_id: (
            [{'id': f'{datasource_id}:{query_id}'}],
            query_id,
        )
    )
    service._get_datasource_plugin = AsyncMock(
        side_effect=lambda datasource_id: (MagicMock(), 'pg', datasource_id)
    )
    datasource_plugins, yaml_cache = {}, {}

    resolved = [
        (
            await service._resolve_query(
                {'query_id': 'sales', 'datasource_id': datasource_id},
                datasource_plugins,
                yaml_cache,
            )
        )[1][0]['id']
        for datasource_id in ('ds-a', 'ds-b', 'ds-a')
    ]

    assert resolved == ['ds-a:sales', 'ds-b:sales', 'ds-a:sales']
    looked_up = [
        call.args
        for call in service.dynamic_query_service.get_dynamic_yaml_query.await_args_list
    ]
    assert looked_up == [('ds-a', 'sales'), ('ds-b', 'sales')]  # repeat is cached
    assert set(yaml_cache) == {('ds-a', 'sales'), ('ds-b', 'sales')}


async def test_email_job_reads_each_query_from_its_own_datasource():
    service, _ = _service({})
    service._get_datasource_plugin = AsyncMock(
        side_effect=lambda datasource_id: (MagicMock(), 'pg', datasource_id)
    )
    payload = {
        'datasource_id': 'ds-a',
        'queries': [
            {'query_id': 'sales'},
            {'query_id': 'churn', 'datasource_id': 'ds-b'},
        ],
    }

    _, plugins, yaml_cache = await service._prepare_query_specs(payload)

    looked_up = [
        call.args
        for call in service.dynamic_query_service.get_dynamic_yaml_query.await_args_list
    ]
    assert looked_up == [('ds-a', 'sales'), ('ds-b', 'churn')]
    assert set(plugins) == {'ds-a', 'ds-b'}
    assert set(yaml_cache) == {('ds-a', 'sales'), ('ds-b', 'churn')}
