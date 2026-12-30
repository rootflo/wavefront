from common_module.feature.feature_flag import FeatureFlags
from dependency_injector import containers
from dependency_injector import providers
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.authenticator import Authenticator
from db_repo_module.models.message_processors import MessageProcessors
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from namespaces_module.services.namespace_service import NamespaceService
from plugins_module.services.configuration_service import ConfigurationService
from plugins_module.services.dynamic_query_service import DynamicQueryService
from plugins_module.services.oauth_app_service import OAuthAppService
from plugins_module.services.email_connection_service import EmailConnectionService
from plugins_module.services.email_send_service import EmailSendService
from plugins_module.services.message_processor_service import MessageProcessorService
from plugins_module.services.datasource_audit_service import DatasourceAuditService
from plugins_module.services.change_notification_service import (
    ChangeNotificationService,
)


class PluginsContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    db_client = providers.Dependency()

    cache_manager = providers.Dependency()

    dynamic_query_repository = providers.Dependency()

    # Injected from db_repo_container rather than declared here: the namespace
    # repository already exists there, and the configuration store only needs it
    # to check that a namespace exists before writing to it.
    agentic_configuration_repository = providers.Dependency()

    namespace_repository = providers.Dependency()

    # Same reasoning: declared once in db_repo_container alongside every other
    # repository, and handed in here rather than re-declared.
    datasource_audit_log_repository = providers.Dependency()

    notification_repository = providers.Dependency()

    # Declared in db_repo_container with every other repository; the email
    # services read and write them through this container.
    oauth_app_repository = providers.Dependency()

    email_connection_repository = providers.Dependency()

    cloud_storage_manager = providers.Dependency()

    kms_cipher = providers.Dependency()
    secret_cipher = providers.Dependency()

    feature_flags = providers.Dependency(default=FeatureFlags())

    datasource_repository = providers.Singleton(
        SQLAlchemyRepository[Datasource],
        model=Datasource,
        db_client=db_client,
    )

    authenticator_repository = providers.Singleton(
        SQLAlchemyRepository[Authenticator],
        model=Authenticator,
        db_client=db_client,
    )

    message_processor_repository = providers.Singleton(
        SQLAlchemyRepository[MessageProcessors],
        model=MessageProcessors,
        db_client=db_client,
    )

    dynamic_query_service = providers.Singleton(
        DynamicQueryService,
        cloud_storage_manager=cloud_storage_manager,
        dynamic_query_repo=dynamic_query_repository,
        bucket_name=config.storage.application_bucket,
    )

    namespace_service = providers.Singleton(
        NamespaceService,
        namespace_repository=namespace_repository,
    )

    configuration_service = providers.Singleton(
        ConfigurationService,
        configuration_repository=agentic_configuration_repository,
        namespace_service=namespace_service,
        cache_manager=cache_manager,
    )

    change_notification_service = providers.Singleton(
        ChangeNotificationService,
        notification_repository=notification_repository,
        feature_flags=feature_flags,
    )

    # Wired unconditionally; DATASOURCE_CHANGE_NOTIFICATION_FLAG decides at call
    # time whether anything is published. Gating the wiring instead would give
    # the audit service two different shapes depending on environment, and put
    # the flag out of reach of tests.
    datasource_audit_service = providers.Singleton(
        DatasourceAuditService,
        audit_log_repository=datasource_audit_log_repository,
        change_notification_service=change_notification_service,
        feature_flags=feature_flags,
    )

    message_processor_service = providers.Singleton(
        MessageProcessorService,
        cloud_storage_manager=cloud_storage_manager,
        message_processor_repository=message_processor_repository,
        hermes_url=config.hermes.url,
        bucket_name=config.storage.application_bucket,
        cache_manager=cache_manager,
        yaml_cache_seconds=config.message_processor.yaml_cache_seconds,
        floware_base_url=config.env_config.base_url,
        app_env=config.env_config.app_env,
        passthrough_secret=config.env_config.passthrough_secret,
    )

    # Email: OAuth apps hold client secrets and connections hold mailbox tokens.
    oauth_app_service = providers.Singleton(
        OAuthAppService,
        oauth_app_repository=oauth_app_repository,
        kms_cipher=kms_cipher,
    )

    email_connection_service = providers.Singleton(
        EmailConnectionService,
        connection_repository=email_connection_repository,
        oauth_app_repository=oauth_app_repository,
        oauth_app_service=oauth_app_service,
        kms_cipher=kms_cipher,
        cache_manager=cache_manager,
    )

    email_send_service = providers.Singleton(
        EmailSendService,
        connection_service=email_connection_service,
    )
