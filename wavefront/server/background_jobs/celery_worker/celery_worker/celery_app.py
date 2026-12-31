from flo_lib.http import alias_httpx

alias_httpx()

# ruff: noqa: E402
from agents_module.utils.celery_client import celery_queue_key, celery_unacked_keys
from celery import Celery
from celery_worker.settings import (
    CELERY_BROKER_URL,
    CELERY_QUEUE_NAME,
    CELERY_RESULT_BACKEND,
    NAMESPACE_ENFORCEMENT,
)
from namespaces_module.enforcement import start_enforcement

# Connect worker_process_init / shutdown handlers (telemetry + event loop).
import celery_worker.signals  # noqa: F401

# Here, not in a worker signal: Celery only logs what a signal raises, and a
# mistyped setting must stop the worker.
start_enforcement(NAMESPACE_ENFORCEMENT)

app = Celery('async_executor')
app.conf.update(
    broker_url=CELERY_BROKER_URL,
    result_backend=CELERY_RESULT_BACKEND,
    include=[
        'celery_worker.tasks.agent_task',
        'celery_worker.tasks.workflow_task',
    ],
    task_serializer='json',
    accept_content=['json'],
    result_serializer='json',
    timezone='UTC',
    enable_utc=True,
    task_acks_late=True,  # Only ack after successful processing
    task_reject_on_worker_lost=True,  # Re-queue on worker crash
    worker_prefetch_multiplier=1,  # Fair task distribution
    # Must match the producer's queue_name; it separates apps sharing one Redis.
    task_default_queue=celery_queue_key(CELERY_QUEUE_NAME),
    # Nothing reads task results; status comes from Postgres and the results
    # stream. Result keys would only take memory from the broker.
    task_ignore_result=True,
    worker_enable_remote_control=False,
    # An idle worker's result-backend socket gets closed by Azure Redis / the LB
    # after minutes of no traffic, and redis-py only notices on the next command.
    # health_check_interval makes it PING-before-use on any connection idle >30s
    # and transparently reconnect, so the first task after a long gap doesn't die
    # on a stale socket. always_retry covers get_task_meta/store_result, which
    # result_backend_transport_options['retry_policy'] does NOT reach (it only
    # feeds ensure(), and RedisBackend.get is unwrapped).
    redis_backend_health_check_interval=30,
    redis_socket_keepalive=True,
    redis_retry_on_timeout=True,
    result_backend_always_retry=True,
    result_backend_max_retries=5,
    broker_transport_options=celery_unacked_keys(CELERY_QUEUE_NAME),
)
