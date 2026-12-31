"""Shared helpers for agent and workflow Celery tasks."""

import base64
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, ContextManager, Dict, List, Optional
from uuid import UUID

from agents_module.utils.input_processing_utils import process_inference_inputs
from authz_module.enforcement import NamespaceDenied, checking, refuse
from authz_module.scope import (
    narrowed_to,
    system_scope,
    use_scope,
    whole_deployment,
)
from common_module.log.logger import logger
from db_repo_module.models.llm_inference_config import LlmInferenceConfig

from celery_worker.settings import STREAM_NAME


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def payload_scope(payload: Dict) -> ContextManager[None]:
    """The scope of the run this task was queued for.

    A payload queued before `namespace_id` existed starts with the whole
    deployment. The run narrows itself once its agent or workflow is loaded.
    """
    namespace = payload.get('namespace_id')
    return use_scope(narrowed_to(namespace) if namespace else whole_deployment())


async def checked_run_scope(
    executions, payload: Dict, entity_type: str
) -> ContextManager[None]:
    """The scope to run in, once the job is known to match its run's row.

    The queue decides which namespace a run works for, so a changed or replayed
    job could otherwise run anything as anyone. The row is what floware wrote. A
    job that names no namespace gets the row's; a row from before runs had one
    can't disagree with the job.
    """
    if not checking():
        return nullcontext()
    execution_id = payload['execution_id']
    with system_scope('compare a job with the run it was queued for'):
        run = await executions.find_one(id=UUID(execution_id))
    named = payload.get('namespace_id')
    recorded = run.namespace_id if run else None
    if (
        run is None
        or run.entity_type != entity_type
        or str(run.entity_id) != str(payload['entity_id'])
        or (named and recorded and named != recorded)
    ):
        refuse(
            NamespaceDenied('The job does not match the run it was queued for', 403),
            'async_agentic_executions',
            execution_id,
        )
    if named or not recorded:
        return nullcontext()
    return use_scope(narrowed_to(recorded))


def build_llm_config(llm_config_dict: Optional[Dict]) -> Optional[LlmInferenceConfig]:
    if not llm_config_dict:
        return None
    return LlmInferenceConfig(**llm_config_dict)


def reconstruct_inputs(payload: Dict, cloud_storage) -> Any:
    """
    Rebuild inputs from the clean JSON in the task payload.
    Stored binary entries are fetched from cloud storage and re-encoded to base64
    so that process_inference_inputs() can handle them normally.

    Blocking: each stored file is read from cloud storage synchronously and
    base64-encoded whole, so the tasks call it through `asyncio.to_thread` to
    keep that off the event loop. (Document parsing no longer happens here --
    flo_ai does it, off the loop, when it formats the message.)
    """
    raw_inputs = payload['inputs']

    if isinstance(raw_inputs, str):
        return process_inference_inputs(raw_inputs)

    rebuilt: List[Dict] = []
    for entry in raw_inputs:
        if not isinstance(entry, dict) or not entry.get('stored'):
            rebuilt.append(entry)
            continue

        file_bytes = cloud_storage.read_file(entry['bucket'], entry['key'])
        b64 = base64.b64encode(file_bytes).decode('utf-8')
        input_type = entry.get('input_type', 'document')
        mime_type = entry.get('mime_type')
        file_name = entry.get('file_name')

        content: Dict = (
            {'document_base64': b64}
            if input_type == 'document'
            else {'image_base64': b64}
        )
        if mime_type:
            content['mime_type'] = mime_type
        if file_name:
            content['file_name'] = file_name

        rebuilt.append({'role': 'user', 'content': content})

    # The request's own scope was checked before the run was queued. The run's is
    # narrower, and would refuse an address the caller was allowed to give.
    with system_scope('inputs were checked when the run was queued'):
        return process_inference_inputs(rebuilt)


def publish_result(cache, execution_id: str, fields: Dict) -> str:
    """Publish a status transition to the results stream, observably.

    Completion events have gone missing in production with no trace on either
    side, so log the attempt and the outcome. The returned stream message id is
    the important part: it proves the XADD reached Redis and gives an exact key
    to look up with XRANGE when a row is stuck.
    """
    status = fields.get('status')
    # Log the RESOLVED key. CacheManager prepends its namespace inside xadd, so
    # a worker and a consumer configured with different APP_NAMEs write and read
    # different Redis keys while logging the same stream name.
    resolved_key = f'{cache.namespace}/{STREAM_NAME}'
    logger.info(
        f'Publishing result event: execution_id={execution_id}, '
        f'status={status}, key={resolved_key}'
    )
    try:
        message_id = cache.xadd(STREAM_NAME, fields)
    except Exception:
        # Per-attempt errors are logged inside CacheManager.xadd; this fires
        # once, after tenacity has exhausted its retries.
        logger.exception(
            f'Publish FAILED: execution_id={execution_id}, status={status}, '
            f'key={resolved_key}'
        )
        raise

    logger.info(
        f'Published result event: execution_id={execution_id}, '
        f'status={status}, key={resolved_key}, message_id={message_id}'
    )
    return message_id


def publish_failure(cache, execution_id: str, error_msg: str) -> None:
    """Publish a failed status without hiding the error that failed the run.

    Called from a task's except block, so a Redis error here must not replace
    the original exception that Celery and Sentry report: log it instead.
    """
    try:
        publish_result(
            cache,
            execution_id,
            {
                'execution_id': execution_id,
                'status': 'failed',
                'error': error_msg,
                'completed_at': now_iso(),
            },
        )
    except Exception:
        # publish_result has already logged the failure with its key.
        pass


def save_json(cloud_storage, bucket: str, key: str, data: Any) -> None:
    cloud_storage.save_small_file(
        file_content=json.dumps(data, default=str).encode('utf-8'),
        bucket_name=bucket,
        key=key,
        content_type='application/json',
    )


def build_history(
    payload: Dict,
    result: Any,
    exec_time: float,
    trace: Optional[List[Dict[str, Any]]] = None,
) -> Dict:
    return {
        'execution_id': payload['execution_id'],
        'entity_type': payload['entity_type'],
        'entity_id': payload['entity_id'],
        'inputs': payload['inputs'],  # clean inputs with storage key refs
        'variables': payload.get('variables') or {},
        'output': result,
        'execution_time_seconds': round(exec_time, 3),
        'trace': trace or [],  # full per-node/turn memory, in execution order
    }
