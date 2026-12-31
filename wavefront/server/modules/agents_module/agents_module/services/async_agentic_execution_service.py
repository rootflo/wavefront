import asyncio
import base64
import binascii
import json
import math
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from authz_module.enforcement import can_be_checked, is_usable
from authz_module.scope import system_scope
from common_module.blocking_io import BlockingPoolBusyError, Pool, run_in_pool
from common_module.log.logger import logger
from db_repo_module.cache.cache_manager import CacheManager
from db_repo_module.copies import USED, choose, leads_to
from db_repo_module.models.agent import Agent
from db_repo_module.models.async_agentic_execution import AsyncAgenticExecution
from db_repo_module.models.workflow import Workflow
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_cloud.cloud_storage import CloudStorageManager
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agents_module.models.async_agentic_execution_schemas import (
    AsyncInferenceResponse,
    AgenticExecutionStatusResponse,
)
from celery import Celery

from agents_module.utils.cache_utils import execution_status_cache_value
from agents_module.utils.celery_backpressure import (
    ensure_queue_capacity,
    queue_is_saturated,
)
from agents_module.utils.celery_broker import remove_queued_task
from agents_module.utils.celery_settings import CeleryProducerSettings
from agents_module.utils.execution_variable_utils import with_execution_variables
from agents_module.utils.mime_type_utils import (
    SUPPORTED_DOCUMENT_MIME_TYPES,
    SUPPORTED_IMAGE_MIME_TYPES,
    resolve_mime_type,
    split_data_url,
)

# The only types written as their real content type. Everything else is stored
# as an opaque download rather than trusting a caller-supplied string.
_STORABLE_CONTENT_TYPES = SUPPORTED_IMAGE_MIME_TYPES | SUPPORTED_DOCUMENT_MIME_TYPES

_MIME_TO_EXT = {
    'application/pdf': '.pdf',
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/svg+xml': '.svg',
    'text/plain': '.txt',
    'text/csv': '.csv',
    'application/msword': '.doc',
    'application/vnd.ms-excel': '.xls',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
}

_AGENT_TASK_NAME = 'celery_worker.tasks.agent_task.execute_agent_task'
_WORKFLOW_TASK_NAME = 'celery_worker.tasks.workflow_task.execute_workflow_task'

_STATUS_CACHE_TTL_TERMINAL = 3600  # 1 hour for completed/failed
_STATUS_CACHE_TTL_ACTIVE = 10  # 10 seconds for pending/in_progress

# Stands in for the stored exception text on the execution-read endpoints. The
# execution id is already in the same payload, so a user reporting a failure
# still has the one identifier support needs to look up the real error.
GENERIC_EXECUTION_ERROR = (
    'Execution failed. Contact your administrator with the execution id for details.'
)


def _cache_key(execution_id: UUID) -> str:
    return f'async_agentic_exec:status:{execution_id}'


async def _runs_of(
    session: AsyncSession, entity_id: UUID, entity_type: Optional[str]
) -> List[Any]:
    """Which of the runs filed under this id belong to the one that is meant.

    A copy has the runs of its own namespace. The original has the rest, and the
    old ones that name no namespace. Nothing is added for one that is gone, so
    that its runs stay listed.
    """
    namespace = AsyncAgenticExecution.namespace_id
    for kind, model in (('agent', Agent), ('workflow', Workflow)):
        if entity_type not in (None, kind):
            continue
        copies = (
            await session.scalars(
                select(model).where(model.id == entity_id),
                execution_options={
                    USED: lambda rows: [choose([copy for (copy,) in rows])]
                },
            )
        ).all()
        if not copies:
            continue
        meant = choose(copies)
        if meant is None:
            theirs = [copy.namespace_id for copy in copies]
            return [or_(namespace.is_(None), namespace.not_in(theirs))]
        if not meant.is_original:
            return [leads_to(namespace, meant)]
        return [or_(namespace.is_(None), leads_to(namespace, meant))]
    return []


def _not_stored(item: Dict) -> Dict:
    """The worker reads whatever file an entry marked `stored` names. Only entries
    written here may carry that mark, never one that came with the request."""
    return {key: value for key, value in item.items() if key != 'stored'}


def _output_prefix(entity_type: str, entity_id: UUID, execution_id: UUID) -> str:
    return f'executions/{entity_type}s/{entity_id}/{execution_id}/'


def _optional_uuid(value: Optional[str]) -> Optional[uuid.UUID]:
    return uuid.UUID(value) if value else None


class ExecutionNotCancellable(Exception):
    """Not a ValueError: the controller maps ValueError to 404."""


class ExecutionNotRetryable(Exception):
    """The execution is not failed, was already retried, or hit the attempt cap."""


class CancellationIncomplete(Exception):
    """The task left the queue, but the row could not be marked cancelled."""


# For the storage *key* only. Anything outside this set becomes '_', so the
# key cannot carry a path, an extension, or anything else meaningful to a web
# server. Deliberately stricter than ensure_safe_file_name's blocklist, which
# guards the display name and has to keep non-Latin characters intact: a key
# has no reason to be readable in every script, a display name does.
_UNSAFE_KEY_CHARS = re.compile(r'[^A-Za-z0-9_-]')
_MAX_NAME_STEM = 64


def _safe_filename(idx: int, file_name: Optional[str], mime_type: Optional[str]) -> str:
    """Build the stored object name from the *validated* mime type.

    The extension decides how a web server treats the object, so it is derived
    from the mime type the gate verified against the file's magic bytes — never
    from the caller's file name, which previously went through verbatim and let
    `shell.php` become the stored key.

    The caller's name is kept as the stem, stripped of anything that is not a
    letter, digit, hyphen or underscore. That also disposes of `../`, since a
    separator is not in the allowed set.
    """
    # Only a type the gate accepts earns a real extension. _MIME_TO_EXT is the
    # wider map used elsewhere and still lists `.svg`, `.csv` and friends; an
    # unreachable entry today is a drift hazard tomorrow, and `.svg` in
    # particular is served inline. Anything else is stored as `.bin`.
    ext = (
        _MIME_TO_EXT.get(mime_type or '', '.bin')
        if mime_type in _STORABLE_CONTENT_TYPES
        else '.bin'
    )

    stem = ''
    if file_name:
        # Drop the caller's extension before sanitising: it is replaced, not
        # kept, and leaving it would just add noise like 'shell_php'.
        stem = str(file_name).rsplit('.', 1)[0]
        stem = _UNSAFE_KEY_CHARS.sub('_', stem)[:_MAX_NAME_STEM].strip('_')

    return f'{idx}_{stem}{ext}' if stem else f'{idx}_file{ext}'


def _coerce_json_scalar(value: str) -> Any:
    """The same text as a JSON number or bool, or None if it is neither.

    None also covers the literal `null`: a filter cannot usefully ask for a
    null-valued variable.
    """
    lowered = value.lower()
    if lowered in ('true', 'false'):
        return lowered == 'true'

    try:
        parsed = json.loads(value)
    except ValueError:
        return None

    if not isinstance(parsed, (int, float)):
        return None

    # json takes `Infinity`/`-Infinity`/`NaN` and overflows a big exponent to
    # inf, then writes them back under those same spellings -- which Postgres
    # rejects as invalid json. Not coercing leaves the text term, so
    # `?variable.x=NaN` matches the string instead of 500ing.
    if isinstance(parsed, float) and not math.isfinite(parsed):
        return None

    return parsed


def _variable_containment(key: str, value: str):
    """One containment term for a filtered variable, tolerant of stored type.

    `@>` matches by JSON type but a filter value is always text, so the
    number/bool reading is OR'd in to keep `?variable.n=5` finding {"n": 5}.
    Both halves stay `@>` rather than `->>`, which a jsonb_ops GIN index cannot
    serve; the key travels as a bound JSONB param, never as SQL text.
    """
    column = AsyncAgenticExecution.variables
    term = column.contains({key: value})

    coerced = _coerce_json_scalar(value)
    if coerced is None:
        return term

    return or_(term, column.contains({key: coerced}))


def _build_execution_filters(
    entity_id: Optional[UUID],
    entity_type: Optional[str],
    status: Optional[str],
    variables: Optional[Dict[str, str]],
) -> List[Any]:
    """Predicates for a listing, shared by the page query and the COUNT.

    One builder for both, so they cannot disagree about what is counted.
    """
    predicates: List[Any] = []

    if entity_id:
        predicates.append(AsyncAgenticExecution.entity_id == entity_id)
    if entity_type:
        predicates.append(AsyncAgenticExecution.entity_type == entity_type)
    if status:
        predicates.append(AsyncAgenticExecution.status == status)

    # Sorted so the SQL shape does not depend on query-string order.
    for key, value in sorted((variables or {}).items()):
        predicates.append(_variable_containment(key, value))

    return predicates


class AsyncAgenticExecutionService:
    def __init__(
        self,
        async_agentic_execution_repository: SQLAlchemyRepository[AsyncAgenticExecution],
        cloud_storage_manager: CloudStorageManager,
        cache_manager: CacheManager,
        executions_bucket: str,
        celery_client: Celery,
        celery_settings: CeleryProducerSettings | None = None,
    ):
        self.repo = async_agentic_execution_repository
        self.cloud_storage = cloud_storage_manager
        self.cache = cache_manager
        self.bucket = executions_bucket
        self.celery = celery_client
        self.celery_settings = celery_settings or CeleryProducerSettings()

    async def queue_is_saturated(self) -> bool:
        saturated, _depth = await queue_is_saturated(self.celery, self.celery_settings)
        return saturated

    @property
    def backpressure_retry_after_seconds(self) -> int:
        return self.celery_settings.backpressure_retry_after_seconds

    def pre_save_binary_inputs(
        self,
        inputs: Any,
        prefix: str,
    ) -> Tuple[List[Dict], List[Dict]]:
        """
        Saves document/image base64 payloads to cloud storage.
        Returns (clean_inputs, stored_files) where:
          - clean_inputs: JSON-serializable list — text messages unchanged,
            binary entries replaced with {stored:true, bucket, key, ...}
          - stored_files: file-only subset for the input_files DB column
        """
        if isinstance(inputs, str):
            return [{'role': 'user', 'content': inputs}], []

        clean_inputs: List[Dict] = []
        stored_files: List[Dict] = []

        for idx, item in enumerate(inputs):
            if not isinstance(item, dict):
                clean_inputs.append({'role': 'user', 'content': str(item)})
                continue

            role = item.get('role', 'user')
            content = item.get('content', '')

            if role == 'assistant':
                clean_inputs.append({'role': 'assistant', 'content': content})
                continue

            if isinstance(content, str):
                clean_inputs.append({'role': 'user', 'content': content})
                continue

            # Determine if binary input
            if isinstance(content, dict):
                doc_b64 = content.get('document_base64')
                img_b64 = content.get('image_base64')
                mime_type = content.get('mime_type')
                file_name = content.get('file_name')

                if doc_b64 is not None:
                    input_type = 'document'
                    raw_b64 = doc_b64
                elif img_b64 is not None:
                    input_type = 'image'
                    raw_b64 = img_b64
                else:
                    # Unknown content structure — pass through as-is
                    clean_inputs.append(_not_stored(item))
                    continue

                # Both kinds may arrive as a `data:<mime>;base64,...` URL. Strip
                # the prefix before decoding, and take the mime from it when the
                # caller did not send one separately.
                data_url_mime, stripped_b64 = split_data_url(raw_b64)
                if stripped_b64 is not None:
                    raw_b64 = stripped_b64
                    mime_type = mime_type or data_url_mime

                # Fall back to the file name exactly as the gate does. The gate
                # accepts `photo.png` with no `mime_type` field by resolving the
                # extension; resolving it only there would store a valid image
                # as an unnamed `.bin` octet-stream, which the UI cannot render
                # from its presigned URL.
                mime_type = resolve_mime_type(mime_type, file_name=file_name)

                safe_name = _safe_filename(idx, file_name, mime_type)
                key = f'{prefix}inputs/{safe_name}'

                try:
                    file_bytes = base64.b64decode(raw_b64, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError(
                        f'Invalid base64 data for input at index {idx}: {exc}'
                    ) from exc
                # Store the type explicitly rather than letting the provider
                # guess from the key, and only ever a type the gate accepts —
                # an unrecognised one is stored as an opaque download so it
                # cannot be served as script or markup.
                self.cloud_storage.save_small_file(
                    file_content=file_bytes,
                    bucket_name=self.bucket,
                    key=key,
                    content_type=mime_type
                    if mime_type in _STORABLE_CONTENT_TYPES
                    else 'application/octet-stream',
                )

                ref = {
                    'role': 'user',
                    'stored': True,
                    'bucket': self.bucket,
                    'key': key,
                    'file_name': file_name or safe_name,
                    'mime_type': mime_type,
                    'input_type': input_type,
                }
                if content.get('file_name'):
                    ref['original_file_name'] = content['file_name']

                clean_inputs.append(ref)
                stored_files.append(
                    {
                        'key': key,
                        'file_name': file_name or safe_name,
                        'mime_type': mime_type,
                        'input_type': input_type,
                    }
                )
            else:
                clean_inputs.append(_not_stored(item))

        return clean_inputs, stored_files

    async def create_and_enqueue_agent(
        self,
        agent_id: UUID,
        namespace: str,
        inputs: Any,
        variables: Optional[Dict[str, Any]],
        output_json_enabled: bool,
        access_token: Optional[str],
        app_key: Optional[str],
        llm_inference_config_id: Optional[UUID] = None,
        version: Optional[int] = None,
        enforce_queue_limit: bool = True,
    ) -> AsyncInferenceResponse:
        # Off for callers inside the worker, whose work is already admitted.
        if enforce_queue_limit:
            await ensure_queue_capacity(self.celery, self.celery_settings)

        execution_id = uuid.uuid4()
        prefix = _output_prefix('agent', agent_id, execution_id)

        clean_inputs, stored_files = await asyncio.to_thread(
            self.pre_save_binary_inputs, inputs, prefix
        )

        return await self._insert_and_enqueue(
            execution_id=execution_id,
            entity_type='agent',
            entity_id=agent_id,
            clean_inputs=clean_inputs,
            stored_files=stored_files,
            variables=variables,
            output_json_enabled=output_json_enabled,
            access_token=access_token,
            app_key=app_key,
            version=version,
            llm_inference_config_id=llm_inference_config_id,
            namespace=namespace,
        )

    async def create_and_enqueue_workflow(
        self,
        workflow_id: UUID,
        workflow_name: str,
        namespace: str,
        inputs: Any,
        variables: Optional[Dict[str, Any]],
        output_json_enabled: bool,
        access_token: Optional[str],
        app_key: Optional[str],
        version: Optional[int] = None,
        enforce_queue_limit: bool = True,
    ) -> AsyncInferenceResponse:
        if enforce_queue_limit:
            await ensure_queue_capacity(self.celery, self.celery_settings)

        execution_id = uuid.uuid4()
        prefix = _output_prefix('workflow', workflow_id, execution_id)

        clean_inputs, stored_files = await asyncio.to_thread(
            self.pre_save_binary_inputs, inputs, prefix
        )

        return await self._insert_and_enqueue(
            execution_id=execution_id,
            entity_type='workflow',
            entity_id=workflow_id,
            clean_inputs=clean_inputs,
            stored_files=stored_files,
            variables=variables,
            output_json_enabled=output_json_enabled,
            access_token=access_token,
            app_key=app_key,
            version=version,
            workflow_name=workflow_name,
            namespace=namespace,
        )

    async def get_retryable_execution(
        self, execution_id: UUID
    ) -> AsyncAgenticExecution:
        """The execution, if it may be retried now; raises otherwise.

        Only the newest run of a chain is retryable, and only once it failed.
        The already-retried check here is for a clear message; the unique
        `retry_of_execution_id` is what holds under concurrent retries.
        """
        record = await self.repo.find_one(id=execution_id)
        if not record:
            raise ValueError(f'Execution not found: {execution_id}')

        # Not `cancelled`: a cancelled retry deliberately ends its chain.
        if record.status != 'failed':
            raise ExecutionNotRetryable(
                f'Execution {execution_id} is {record.status}; only failed '
                'executions can be retried'
            )

        retry = await self.repo.find_one(retry_of_execution_id=execution_id)
        if retry:
            raise ExecutionNotRetryable(
                f'Execution {execution_id} was already retried as {retry.id}'
            )

        max_attempts = self.celery_settings.max_execution_attempts
        if record.attempt >= max_attempts:
            raise ExecutionNotRetryable(
                f'Execution {execution_id} is attempt {record.attempt} of at most '
                f'{max_attempts}'
            )

        if record.inputs is None:
            raise ExecutionNotRetryable(
                f'Execution {execution_id} has no stored inputs to retry with'
            )

        return record

    async def retry_execution(
        self,
        parent: AsyncAgenticExecution,
        access_token: Optional[str],
        app_key: Optional[str],
        version: Optional[int],
        namespace: str,
        workflow_name: Optional[str] = None,
    ) -> AsyncInferenceResponse:
        """Enqueue a new run of a failed execution, linked back to it.

        `parent` comes from get_retryable_execution(). Inputs and variables are
        the parent's; the version is the caller's, resolved to the entity's
        current one. Stored inputs keep pointing at the parent's blobs, so
        nothing is uploaded again.
        """
        await ensure_queue_capacity(self.celery, self.celery_settings)

        execution_id = uuid.uuid4()
        stored_files = json.loads(parent.input_files) if parent.input_files else []

        try:
            return await self._insert_and_enqueue(
                execution_id=execution_id,
                entity_type=parent.entity_type,
                entity_id=parent.entity_id,
                clean_inputs=json.loads(parent.inputs),
                stored_files=stored_files,
                variables=parent.variables,
                # Rows predating the column ran with the request default.
                output_json_enabled=parent.output_json_enabled is not False,
                access_token=access_token,
                app_key=app_key,
                version=version,
                llm_inference_config_id=parent.llm_inference_config_id,
                workflow_name=workflow_name,
                namespace=namespace,
                retry_of_execution_id=parent.id,
                attempt=parent.attempt + 1,
            )
        except IntegrityError as exc:
            # A concurrent retry inserted its row first.
            raise ExecutionNotRetryable(
                f'Execution {parent.id} was already retried'
            ) from exc

    async def _insert_and_enqueue(
        self,
        *,
        execution_id: UUID,
        entity_type: str,
        entity_id: UUID,
        clean_inputs: List[Dict],
        stored_files: List[Dict],
        variables: Optional[Dict[str, Any]],
        output_json_enabled: bool,
        access_token: Optional[str],
        app_key: Optional[str],
        version: Optional[int],
        namespace: str,
        llm_inference_config_id: Optional[UUID] = None,
        workflow_name: Optional[str] = None,
        retry_of_execution_id: Optional[UUID] = None,
        attempt: int = 1,
    ) -> AsyncInferenceResponse:
        # Saved with the row, so cancel can always find the task.
        celery_task_id = str(uuid.uuid4())

        await self.repo.create(
            id=execution_id,
            entity_type=entity_type,
            entity_id=entity_id,
            namespace_id=namespace,
            celery_task_id=celery_task_id,
            status='pending',
            input_bucket=self.bucket,
            inputs=json.dumps(clean_inputs),
            variables=variables,
            input_files=json.dumps(stored_files) if stored_files else None,
            version=version,
            output_json_enabled=output_json_enabled,
            llm_inference_config_id=llm_inference_config_id,
            retry_of_execution_id=retry_of_execution_id,
            attempt=attempt,
        )

        payload = {
            'execution_id': str(execution_id),
            'entity_id': str(entity_id),
            'entity_type': entity_type,
            'variables': with_execution_variables(variables, execution_id),
            'inputs': clean_inputs,
            'output_json_enabled': output_json_enabled,
            'access_token': access_token,
            'app_key': app_key,
            'execution_bucket': self.bucket,
            'output_prefix': _output_prefix(entity_type, entity_id, execution_id),
            'version': version,
            'namespace_id': namespace,
        }
        if entity_type == 'agent':
            task_name = _AGENT_TASK_NAME
            # The id only: the worker fetches the key from floware, so it is
            # never stored in the broker.
            payload['llm_inference_config_id'] = (
                str(llm_inference_config_id) if llm_inference_config_id else None
            )
        else:
            task_name = _WORKFLOW_TASK_NAME
            payload['workflow_name'] = workflow_name
            # For a worker from before `namespace_id`
            payload['namespace'] = namespace

        try:
            # send_task is blocking redis-py.
            await asyncio.to_thread(
                self.celery.send_task,
                task_name,
                kwargs={'payload': payload},
                task_id=celery_task_id,
            )
        except Exception as exc:
            # A failed retry send uses up an attempt; deleting the row instead
            # would leave the parent retryable.
            await self.repo.find_one_and_update(
                {'id': execution_id}, status='failed', error=str(exc)
            )
            logger.error(
                f'Failed to enqueue {entity_type} execution {execution_id}: {exc}'
            )
            raise

        logger.info(
            f'Enqueued {entity_type} execution {execution_id}, '
            f'celery task {celery_task_id}'
        )
        return AsyncInferenceResponse(
            execution_id=execution_id,
            status='pending',
            entity_type=entity_type,
            entity_id=entity_id,
            status_url=f'/v1/agentic-executions/{execution_id}',
            variables=variables,
            retry_of_execution_id=retry_of_execution_id,
            attempt=attempt,
        )

    def _build_status_response(
        self,
        record_dict: Dict,
        generate_urls: bool = True,
        include_error: bool = False,
    ) -> AgenticExecutionStatusResponse:
        output_url = None
        history_url = None

        if (
            generate_urls
            and record_dict.get('output_file')
            and record_dict.get('input_bucket')
        ):
            try:
                output_url = self.cloud_storage.generate_presigned_url(
                    bucket_name=record_dict['input_bucket'],
                    key=record_dict['output_file'],
                    operation='get',
                    expires_in=900,
                )
            except Exception as e:
                logger.warning(f'Failed to generate output presigned URL: {e}')

        if (
            generate_urls
            and record_dict.get('history_file')
            and record_dict.get('input_bucket')
        ):
            try:
                history_url = self.cloud_storage.generate_presigned_url(
                    bucket_name=record_dict['input_bucket'],
                    key=record_dict['history_file'],
                    operation='get',
                    expires_in=900,
                )
            except Exception as e:
                logger.warning(f'Failed to generate history presigned URL: {e}')

        input_files = None
        if record_dict.get('input_files'):
            try:
                input_files = json.loads(record_dict['input_files'])
            except Exception:
                pass

        if generate_urls and input_files and record_dict.get('input_bucket'):
            for input_file in input_files:
                if not isinstance(input_file, dict) or not input_file.get('key'):
                    continue
                try:
                    input_file['url'] = self.cloud_storage.generate_presigned_url(
                        bucket_name=record_dict['input_bucket'],
                        key=input_file['key'],
                        operation='get',
                        expires_in=900,
                    )
                except Exception as e:
                    logger.warning(f'Failed to generate input presigned URL: {e}')

        # The stored error is a raw exception string — it has carried host
        # names and stack detail — so it is swapped for a fixed message unless
        # the caller is entitled to it. Still non-null when the run failed, so
        # a client renders the same field either way.
        #
        # Keyed off status, not off the column: the consumer only writes `error`
        # when the worker supplies text and only clears it on `in_progress`, so
        # the column alone is neither. A failure reported without a message
        # leaves it null, and a retry that reaches `completed` without passing
        # through `in_progress` leaves the previous attempt's text behind.
        raw_error = record_dict.get('error')
        error = None
        if record_dict['status'] == 'failed':
            error = (
                raw_error if include_error and raw_error else GENERIC_EXECUTION_ERROR
            )

        return AgenticExecutionStatusResponse(
            id=uuid.UUID(record_dict['id']),
            entity_type=record_dict['entity_type'],
            entity_id=uuid.UUID(record_dict['entity_id']),
            celery_task_id=record_dict.get('celery_task_id'),
            status=record_dict['status'],
            error=error,
            variables=record_dict.get('variables'),
            input_files=input_files,
            # .get(): cached records written before these fields existed.
            version=record_dict.get('version'),
            retry_of_execution_id=_optional_uuid(
                record_dict.get('retry_of_execution_id')
            ),
            attempt=record_dict.get('attempt') or 1,
            output_url=output_url,
            history_url=history_url,
            started_at=datetime.fromisoformat(record_dict['started_at'])
            if record_dict.get('started_at')
            else None,
            completed_at=datetime.fromisoformat(record_dict['completed_at'])
            if record_dict.get('completed_at')
            else None,
            created_at=datetime.fromisoformat(record_dict['created_at']),
        )

    async def get_execution_status(
        self, execution_id: UUID, include_error: bool = False
    ) -> AgenticExecutionStatusResponse:
        cache_key = _cache_key(execution_id)
        cached = await asyncio.to_thread(self.cache.get_str, cache_key)

        cached_record = json.loads(cached) if cached else None
        if cached_record and can_be_checked(cached_record):
            self._check_visible(cached_record['namespace_id'], execution_id)
            logger.debug(f'Cache hit for execution status {execution_id}')
            # The cache holds the raw record, not the response, so it is shared
            # across both values of include_error without leaking either way.
            # Presigning output URLs can be a network call (GCS), so off the loop.
            response = await self._status_response(
                cached_record, include_error=include_error
            )
            await self._add_retry_state([response])
            return response

        with system_scope('filling a cache that everyone reads'):
            record = await self.repo.find_one(id=execution_id)
        if not record:
            raise ValueError(f'Execution not found: {execution_id}')
        self._check_visible(record.namespace_id, execution_id)

        record_dict = record.to_dict()
        status = record_dict['status']
        ttl = (
            _STATUS_CACHE_TTL_TERMINAL
            if status in ('completed', 'failed', 'cancelled')
            else _STATUS_CACHE_TTL_ACTIVE
        )
        # nx: a value written since the read (e.g. by cancel) is newer than ours.
        await asyncio.to_thread(
            self.cache.add,
            cache_key,
            execution_status_cache_value(record),
            ttl,
            nx=True,
        )

        response = await self._status_response(record_dict, include_error=include_error)
        await self._add_retry_state([response])
        return response

    @staticmethod
    def _check_visible(namespace: Optional[str], execution_id: UUID) -> None:
        if not is_usable(namespace, 'async_agentic_executions', execution_id):
            raise ValueError(f'Execution not found: {execution_id}')

    async def _status_response(
        self, record_dict: Dict, include_error: bool
    ) -> AgenticExecutionStatusResponse:
        """Build the status response; only presigning needs the storage pool."""
        needs_presign = record_dict.get('input_bucket') and (
            record_dict.get('output_file') or record_dict.get('history_file')
        )
        if not needs_presign:
            return self._build_status_response(record_dict, include_error=include_error)
        try:
            return await run_in_pool(
                Pool.STORAGE,
                self._build_status_response,
                record_dict,
                include_error=include_error,
            )
        except BlockingPoolBusyError:
            # The URLs are optional: a busy pool must not hide the status itself.
            logger.warning('Storage pool busy: returning status without output URLs')
            return self._build_status_response(
                record_dict, generate_urls=False, include_error=include_error
            )

    async def cancel_execution(
        self, execution_id: UUID
    ) -> AgenticExecutionStatusResponse:
        """Withdraw an execution no worker has picked up yet.

        The queue decides, not the row: a row still reads `pending` briefly
        after a worker takes the task. So the task is removed first, and the
        row is marked `cancelled` only if that succeeded.
        """
        record = await self.repo.find_one(id=execution_id)
        if not record:
            raise ValueError(f'Execution not found: {execution_id}')

        if record.status != 'pending':
            raise ExecutionNotCancellable(
                f'Execution {execution_id} is {record.status}; only pending '
                'executions can be cancelled'
            )

        # Only older rows whose post-send save failed lack one.
        task_id = record.celery_task_id
        if not task_id:
            raise ExecutionNotCancellable(
                f'Execution {execution_id} has no recorded task id, so its task '
                'cannot be located on the queue'
            )

        removed = await asyncio.to_thread(
            remove_queued_task, self.celery, task_id, self.celery_settings
        )
        if not removed:
            raise ExecutionNotCancellable(
                f'Execution {execution_id} is not on the queue: a worker has '
                'already picked it up, or it is still being enqueued'
            )

        # The task is gone for good now, so failures below must say so.
        try:
            cancelled = await self.repo.find_one_and_update(
                {'id': execution_id, 'status': 'pending'},
                refresh=True,
                status='cancelled',
                completed_at=datetime.now(),
            )
        except Exception as exc:
            logger.error(
                f'Task {task_id} of execution {execution_id} was removed from the '
                f'queue but the row could not be marked cancelled: {exc}'
            )
            raise CancellationIncomplete(
                f'Execution {execution_id} was removed from the queue and will not '
                'run, but its status could not be updated'
            ) from exc

        if cancelled is None:
            logger.error(
                f'Task {task_id} of execution {execution_id} was removed from the '
                'queue but the row was no longer pending'
            )
            raise CancellationIncomplete(
                f'Execution {execution_id} was removed from the queue, but its '
                'status changed before it could be marked cancelled'
            )

        record_dict = cancelled.to_dict()
        # Written rather than removed, so a concurrent poll can't re-cache `pending`.
        try:
            await asyncio.to_thread(
                self.cache.add,
                _cache_key(execution_id),
                execution_status_cache_value(cancelled),
                _STATUS_CACHE_TTL_TERMINAL,
            )
        except Exception as exc:
            logger.warning(
                f'Cancellation persisted for execution {execution_id}, '
                f'but the status cache could not be updated: {exc}'
            )

        logger.info(
            f'Cancelled execution {execution_id}, '
            f'task {task_id} removed from the queue'
        )
        return self._build_status_response(record_dict, generate_urls=False)

    async def list_executions(
        self,
        entity_id: Optional[UUID] = None,
        entity_type: Optional[str] = None,
        status: Optional[str] = None,
        variables: Optional[Dict[str, str]] = None,
        offset: int = 0,
        limit: int = 50,
        include_error: bool = False,
    ) -> Tuple[List[AgenticExecutionStatusResponse], int]:
        """List executions newest first, optionally narrowed by stored variables.

        `variables` is a subset match: a row qualifies only if it carries every
        pair. Queried through the session, not the generic repository, whose
        `find`/`count` only express column equality -- which also buys a real
        SQL OFFSET instead of over-fetching and slicing in Python.
        """
        predicates = _build_execution_filters(entity_id, entity_type, status, variables)

        async with self.repo.session() as session:
            if entity_id:
                predicates += await _runs_of(session, entity_id, entity_type)

            total = await session.scalar(
                select(func.count())
                .select_from(AsyncAgenticExecution)
                .where(*predicates)
            )

            records = (
                await session.scalars(
                    select(AsyncAgenticExecution)
                    .where(*predicates)
                    .order_by(AsyncAgenticExecution.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            ).all()

        results = [
            self._build_status_response(
                r.to_dict(), generate_urls=False, include_error=include_error
            )
            for r in records
        ]
        await self._add_retry_state(results)
        return results, total

    def _may_be_retryable(self, response: AgenticExecutionStatusResponse) -> bool:
        """Every retry rule except "not already retried", which needs a query."""
        return (
            response.status == 'failed'
            and response.attempt < self.celery_settings.max_execution_attempts
        )

    async def _add_retry_state(
        self, responses: List[AgenticExecutionStatusResponse]
    ) -> None:
        """Fill in is_retryable and retried_by_execution_id.

        Read live, never cached: a cached parent would stay retryable after its
        retry is created. Only failed rows under the cap can have a retry, so
        the lookup is skipped for everything else.
        """
        candidates = [r.id for r in responses if self._may_be_retryable(r)]
        if not candidates:
            return

        async with self.repo.session() as session:
            rows = await session.execute(
                select(
                    AsyncAgenticExecution.retry_of_execution_id,
                    AsyncAgenticExecution.id,
                ).where(AsyncAgenticExecution.retry_of_execution_id.in_(candidates))
            )
        retried_by = dict(rows.all())

        for response in responses:
            if response.id in candidates:
                response.retried_by_execution_id = retried_by.get(response.id)
                response.is_retryable = response.retried_by_execution_id is None
