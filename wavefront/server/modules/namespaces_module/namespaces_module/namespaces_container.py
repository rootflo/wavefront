from dependency_injector import containers
from dependency_injector import providers

from namespaces_module.services.namespace_service import NamespaceService


class NamespacesContainer(containers.DeclarativeContainer):
    namespace_repository = providers.Dependency()

    namespace_service = providers.Singleton(
        NamespaceService,
        namespace_repository=namespace_repository,
    )
