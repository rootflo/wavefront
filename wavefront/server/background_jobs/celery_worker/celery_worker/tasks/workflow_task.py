"""Celery task: async workflow inference."""

import asyncio
from typing import Dict
from uuid import UUID

from common_module.log.logger import logger

from celery_worker.celery_app import app
from celery_worker.event_loop import get_event_loop
from celery_worker.services import get_result_cache, get_services
from celery_worker.settings import MAX_RETRIES, RETRY_DELAY
from celery_worker.tasks.helpers import (
    build_history,
    checked_run_scope,
    now_iso,
    payload_scope,
    publish_failure,
    publish_result,
    reconstruct_inputs,
    save_json,
)


async def _run(task, payload: Dict) -> None:
    execution_id = payload['execution_id']
    in_progress_published = False

    try:
        cache = get_result_cache()
        publish_result(
            cache,
            execution_id,
            {
                'execution_id': execution_id,
                'status': 'in_progress',
                'started_at': now_iso(),
                'error': '',
            },
        )
        in_progress_published = True
        # Set up inside the try so a failure here still reports the run as
        # failed instead of leaving it pending.
        services = get_services()
        scope = await checked_run_scope(services.executions, payload, 'workflow')

        with scope:
            workflow = await services.workflow_inference.find_workflow(
                UUID(payload['entity_id'])
            )
            inputs = await asyncio.to_thread(
                reconstruct_inputs, payload, services.cloud_storage
            )

            (
                result,
                exec_time,
                trace,
            ) = await services.workflow_inference.perform_inference_v2(
                workflow_data={
                    'id': payload['entity_id'],
                    'name': workflow.name,
                    'namespace_id': workflow.namespace_id,
                    'version': payload.get('version'),
                },
                variables=payload.get('variables') or {},
                inputs=inputs if isinstance(inputs, list) else [inputs],
                output_json_enabled=payload.get('output_json_enabled', False),
                event_callback=None,
                events_filter=None,
                access_token=payload.get('access_token'),
                app_key=payload.get('app_key'),
            )

        output_key = f"{payload['output_prefix']}output.json"
        history_key = f"{payload['output_prefix']}history.json"
        bucket = payload['execution_bucket']

        save_json(
            services.cloud_storage,
            bucket,
            output_key,
            {
                'result': result,
                'execution_time_seconds': round(exec_time, 3),
            },
        )
        save_json(
            services.cloud_storage,
            bucket,
            history_key,
            build_history(payload, result, exec_time, trace),
        )

        publish_result(
            cache,
            execution_id,
            {
                'execution_id': execution_id,
                'status': 'completed',
                'output_file': output_key,
                'history_file': history_key,
                'input_bucket': bucket,
                'completed_at': now_iso(),
                'error': '',
            },
        )
        logger.info(f'Workflow execution completed: {execution_id} in {exec_time:.2f}s')

    except Exception as exc:
        error_msg = str(exc)
        logger.error(f'Workflow execution failed: {execution_id} — {error_msg}')

        # Avoid another Redis retry cycle if setup or the first publish failed.
        if in_progress_published:
            publish_failure(cache, execution_id, error_msg)
        raise  # triggers Celery retry if MAX_RETRIES > 0


@app.task(
    bind=True,
    name='celery_worker.tasks.workflow_task.execute_workflow_task',
    max_retries=MAX_RETRIES,
    default_retry_delay=RETRY_DELAY,
)
def execute_workflow_task(self, payload: Dict) -> None:
    # Shared process-lifetime loop — see get_event_loop().
    with payload_scope(payload):
        get_event_loop().run_until_complete(_run(self, payload))
