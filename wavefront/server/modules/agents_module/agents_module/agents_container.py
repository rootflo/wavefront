from dependency_injector import containers
from dependency_injector import providers
from agents_module.services.agent_inference_service import AgentInferenceService
from agents_module.utils.celery_client import build_celery_client
from agents_module.utils.celery_settings import CeleryProducerSettings
from agents_module.services.agent_crud_service import AgentCrudService
from agents_module.services.async_agentic_execution_service import (
    AsyncAgenticExecutionService,
)
from agents_module.services.workflow_crud_service import WorkflowCrudService
from agents_module.services.workflow_inference_service import WorkflowInferenceService
from namespaces_module.services.namespace_service import NamespaceService


class AgentsContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    db_client = providers.Dependency()

    cloud_storage_manager = providers.Dependency()

    cache_manager = providers.Dependency()

    tool_loader = providers.Dependency()

    namespace_repository = providers.Dependency()

    agent_repository = providers.Dependency()
    agent_version_repository = providers.Dependency()

    workflow_repository = providers.Dependency()
    workflow_version_repository = providers.Dependency()

    message_processor_repository = providers.Dependency()

    message_processor_bucket_name = providers.Dependency()

    api_services_manager = providers.Dependency()

    async_agentic_execution_repository = providers.Dependency()

    executions_bucket = providers.Dependency()

    llm_inference_config_service = providers.Dependency(default=None)

    # Optional: agents run unguarded when no engine is supplied, so this
    # container stays usable from the celery worker and other entry points
    # that do not build the guardrails stack.
    guardrails_engine = providers.Dependency(default=None)

    namespace_service = providers.Singleton(
        NamespaceService,
        namespace_repository=namespace_repository,
    )

    agent_crud_service = providers.Singleton(
        AgentCrudService,
        agent_repository=agent_repository,
        agent_version_repository=agent_version_repository,
        namespace_service=namespace_service,
        cloud_storage_manager=cloud_storage_manager,
        cache_manager=cache_manager,
        bucket_name=config.storage.application_bucket,
        message_processor_repository=message_processor_repository,
        message_processor_bucket_name=message_processor_bucket_name,
        api_services_manager=api_services_manager,
    )

    # Agent inference service
    agent_inference_service = providers.Singleton(
        AgentInferenceService,
        cache_manager=cache_manager,
        tool_loader=tool_loader,
        agent_crud_service=agent_crud_service,
        message_processor_repository=message_processor_repository,
        cloud_storage_manager=cloud_storage_manager,
        message_processor_bucket_name=message_processor_bucket_name,
        api_services_manager=api_services_manager,
        llm_inference_config_service=llm_inference_config_service,
        guardrails_engine=guardrails_engine,
        azure_openai_api_version=config.model.azure_openai_api_version,
    )

    workflow_crud_service = providers.Singleton(
        WorkflowCrudService,
        workflow_repository=workflow_repository,
        workflow_version_repository=workflow_version_repository,
        namespace_service=namespace_service,
        cloud_storage_manager=cloud_storage_manager,
        cache_manager=cache_manager,
        bucket_name=config.storage.application_bucket,
        agent_crud_service=agent_crud_service,
        tool_loader=tool_loader,
        agent_inference_service=agent_inference_service,
    )

    workflow_inference_service = providers.Singleton(
        WorkflowInferenceService,
        guardrails_engine=guardrails_engine,
        cloud_storage_manager=cloud_storage_manager,
        cache_manager=cache_manager,
        bucket_name=config.storage.application_bucket,
        workflow_repository=workflow_repository,
        workflow_version_repository=workflow_version_repository,
        agent_crud_service=agent_crud_service,
        tool_loader=tool_loader,
        agent_inference_service=agent_inference_service,
        namespace_service=namespace_service,
    )

    celery_settings = providers.Singleton(
        CeleryProducerSettings,
        max_queue_depth=config.celery.max_queue_depth,
        queue_depth_cache_ttl_seconds=config.celery.queue_depth_cache_ttl_seconds,
        queue_depth_warn_ratio=config.celery.queue_depth_warn_ratio,
        backpressure_retry_after_seconds=(
            config.celery.backpressure_retry_after_seconds
        ),
        broker_socket_timeout_seconds=config.celery.broker_socket_timeout_seconds,
        max_execution_attempts=config.celery.max_execution_attempts,
    )

    celery_client = providers.Singleton(
        build_celery_client,
        broker_url=config.celery.broker_url,
        queue_name=config.celery.queue_name,
        settings=celery_settings,
    )

    async_agentic_execution_service = providers.Singleton(
        AsyncAgenticExecutionService,
        async_agentic_execution_repository=async_agentic_execution_repository,
        cloud_storage_manager=cloud_storage_manager,
        cache_manager=cache_manager,
        executions_bucket=executions_bucket,
        celery_client=celery_client,
        celery_settings=celery_settings,
    )
