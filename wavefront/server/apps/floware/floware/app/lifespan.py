"""FastAPI lifespan: DB connect, background consumers, graceful shutdown."""

from contextlib import asynccontextmanager
import asyncio

from agents_module.services.async_agentic_execution_result_consumer import (
    AsyncAgenticExecutionResultConsumer,
)
from authz_module.scope import system_scope
from common_module.blocking_io import configure_blocking_io, shutdown_blocking_io
from common_module.error_reporting import (
    shutdown_error_reporting,
    start_loop_block_reporting,
    stop_loop_block_reporting,
)
from common_module.log.logger import logger
from common_module.telemetry import instrument_sqlalchemy, shutdown_telemetry
from common_module.telemetry.loop_monitor import start_event_loop_monitor
from datasource.executor import configure_limits, shutdown_pools
from db_repo_module.database.connection import DatabaseClient
from fastapi import FastAPI
from floware.app.channels import start_redis_listener
from floware.app_migrations.startup import check_app_migrations
from floware.di import application_container
from knowledge_base_module.services.kb_index_status_consumer import (
    KbIndexStatusConsumer,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup code (runs before the application starts)
    logger.info('Starting application...')
    loop_monitor = None

    try:
        config = application_container.config()
        # First, so blocking work during startup shows up too. The telemetry
        # providers were set up when the DI container was built.
        loop_monitor = start_event_loop_monitor(
            config.get('event_loop_monitor'),
            service=(config.get('telemetry') or {}).get('service_name') or 'floware',
        )
        # Before anything can call a datasource: the pools are sized on first use.
        datasource_limits = configure_limits(config.get('datasource') or {})
        logger.info(f'Datasource limits: {datasource_limits}')
        blocking_io_limits = configure_blocking_io(config.get('blocking_io'))
        logger.info(f'Blocking I/O limits: {blocking_io_limits}')
        db = application_container.db
        # The async Redis client belongs to this loop; a* calls from other loops
        # (scheduled jobs) fall back to the sync client on a thread.
        db.cache_manager().bind_event_loop()
        db_client: DatabaseClient = db.db_client()

        if isinstance(db_client, DatabaseClient):
            logger.info('========== Establishing db connection ...')
            await db_client.connect()
            logger.info('========== DB connection established.')
            # Emits db.* spans for every query; needs the engine, so it can
            # only happen once the DI container has built the client.
            instrument_sqlalchemy(db_client.engine)
        else:
            raise TypeError('db_client is not an instance of DatabaseClient')

        db_client.run_migration()
        # App migrations run as a separate step (floware.app_migrations);
        # serving before a blocking one has run would fail on its data.
        with system_scope('check app migrations'):
            await check_app_migrations(
                db_client, application_container.common.feature_flags()
            )

        # Load the safety providers' models before the first request needs
        # them. Presidio builds a spaCy model on first use, which takes longer
        # than the per-check timeout the policy sets — so without this the
        # first checked request times out and, under a FAIL_CLOSED policy, is
        # rejected. Paid here, where nothing is waiting on it. No-op when the
        # container was not constructed ([guardrails] enabled=false).
        guardrails = application_container.guardrails()
        if guardrails is not None:
            from common_module.config_loader import is_truthy

            guardrails_enabled = is_truthy(
                config.get('guardrails', {}).get('enabled', 'false')
            )
            if guardrails_enabled:
                logger.info('Warming up guardrails engines and models...')
                await guardrails.guardrails_engine().warmup()
            else:
                logger.info('Guardrails subsystem disabled (GUARDRAILS_ENABLED=false)')

        scheduled_job_service = application_container.scheduled_job_service()

        # Run stale lock recovery once on startup before the scheduler ticks.
        with system_scope('recover stale job locks'):
            await scheduled_job_service.recover_stale_locks()

        scheduler_manager = application_container.scheduler_manager()
        scheduler_manager.start()
        scheduler_manager.register_due_jobs_poller(
            callback=scheduled_job_service.process_due_jobs_sync
        )
        scheduler_manager.register_stale_lock_recovery(
            callback=scheduled_job_service.recover_stale_locks_sync
        )
        logger.info('Database connection established.')

        # Load API services from database into registry
        api_services = application_container.api_services
        service_registry = api_services.initialized_service_registry()
        if getattr(service_registry, 'api_service_manager', None):
            try:
                with system_scope('load API services'):
                    await service_registry.load_from_db()
                logger.info('API services loaded from database')

                # Reload routes to include newly loaded services
                proxy_router = api_services.proxy_router()
                proxy_router.reload_routes()
                logger.info('API service routes reloaded')
            except Exception as e:
                logger.warning(f'Failed to load API services from database: {e}')

        api_services.initialized_proxy()

        # Include API services router AFTER services are loaded so routes are registered
        # This ensures FastAPI's route table includes the dynamic routes
        app.include_router(
            api_services.router(), tags=['API Services'], prefix='/floware'
        )
        logger.info('API services router included in app')

        # Start background Redis listener for updates
        # (a task keeps a copy of the scope it is created in)
        with system_scope('API service updates'):
            asyncio.create_task(
                start_redis_listener(
                    cache_manager=db.cache_manager(),
                    api_change_processor=api_services.api_change_processor(),
                )
            )

        # Start Redis Stream consumer for async execution status updates
        streams = config['streams']
        consumer_shutdown_timeout_s = float(streams['consumer_shutdown_timeout_s'])
        async_agentic_exec_consumer = AsyncAgenticExecutionResultConsumer(
            exec_repo=db.async_agentic_execution_repository(),
            cache_manager=db.cache_manager(),
            stream=streams['async_agentic_exec_results'],
            group=streams['async_agentic_exec_consumer_group'],
            poll_interval_s=float(streams['async_agentic_exec_poll_interval_s']),
            heartbeat_interval_s=int(streams['async_agentic_exec_heartbeat_s']),
        )
        with system_scope('execution results'):
            async_agentic_exec_consumer_task = asyncio.create_task(
                async_agentic_exec_consumer.start()
            )

        # Start Redis Stream consumer for knowledge base document index statuses
        kb_index_status_consumer = KbIndexStatusConsumer(
            documents_repo=application_container.knowledge_base.knowledge_base_documents_repository(),
            cache_manager=db.cache_manager(),
            group=streams['kb_index_status_consumer_group'],
            poll_interval_s=float(streams['kb_index_status_poll_interval_s']),
            heartbeat_interval_s=int(streams['kb_index_status_heartbeat_s']),
            reclaim_interval_s=float(streams['kb_index_status_reclaim_interval_s']),
            reclaim_min_idle_ms=int(streams['kb_index_status_reclaim_min_idle_ms']),
            max_deliveries=int(streams['kb_index_status_max_deliveries']),
        )
        with system_scope('knowledge base index statuses'):
            kb_index_status_consumer_task = asyncio.create_task(
                kb_index_status_consumer.start()
            )

        # Set app reference in proxy router so new routes can be added dynamically
        proxy_router = api_services.proxy_router()
        proxy_router.set_app(app, prefix='/floware')
        logger.info('App reference set in proxy router for dynamic route registration')

        # Last before serving: blocking start-up work is expected, not a finding.
        # Only with the monitor running ([event_loop_monitor] enabled), which
        # is what produces the blocks.
        if loop_monitor is not None:
            start_loop_block_reporting()

        yield  # This is where the application runs

        # Shutdown code
        # First: shutdown blocks the loop on purpose (scheduler, consumers).
        stop_loop_block_reporting()
        scheduler_manager.shutdown()
        # Drop queued datasource calls so the worker is not held up running a
        # backlog nobody is waiting for any more.
        shutdown_pools()
        shutdown_blocking_io()
        async_agentic_exec_consumer.stop()
        try:
            await asyncio.wait_for(
                async_agentic_exec_consumer_task, timeout=consumer_shutdown_timeout_s
            )
        except asyncio.TimeoutError:
            async_agentic_exec_consumer_task.cancel()
            logger.warning(
                'AsyncAgenticExecutionResultConsumer did not stop within '
                f'{consumer_shutdown_timeout_s}s; cancelled'
            )
        kb_index_status_consumer.stop()
        try:
            await asyncio.wait_for(
                kb_index_status_consumer_task, timeout=consumer_shutdown_timeout_s
            )
        except asyncio.TimeoutError:
            kb_index_status_consumer_task.cancel()
            logger.warning(
                'KbIndexStatusConsumer did not stop within '
                f'{consumer_shutdown_timeout_s}s; cancelled'
            )
        await db.cache_manager().aclose()
        logger.info('Shutting down application...')

    except Exception as e:
        logger.error(f'Error during application lifecycle: {str(e)}')
        raise
    finally:
        # All idempotent: they cover error exits that skipped the normal shutdown.
        shutdown_pools()
        shutdown_blocking_io()
        try:
            await application_container.db.cache_manager().aclose()
        except Exception as exc:
            logger.warning(f'Closing the async cache client failed: {exc}')
        stop_loop_block_reporting()
        if loop_monitor is not None:
            await loop_monitor.stop()
        # Sends pending Sentry events, waiting up to 2s. Blocking is fine here:
        # serving has stopped, and shutdown_telemetry() below does the same.
        shutdown_error_reporting()
        # In a `finally` so buffered spans and metrics are still flushed when
        # shutdown takes an error path or startup fails before `yield`.
        shutdown_telemetry()
