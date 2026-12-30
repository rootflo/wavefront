import pytest
from db_repo_module.models.namespace import Namespace
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from flo_testing import make_test_client
from namespaces_module.controllers.namespace_controller import namespace_router
from namespaces_module.namespaces_container import NamespacesContainer
from namespaces_module.services.namespace_service import NamespaceService

CONTROLLERS = 'namespaces_module.controllers'


@pytest.fixture
def namespace_repository(db_client):
    return SQLAlchemyRepository(model=Namespace, db_client=db_client)


@pytest.fixture
def namespace_service(namespace_repository):
    return NamespaceService(namespace_repository)


@pytest.fixture
def test_client(core_containers):
    core_containers.wire(
        NamespacesContainer(
            namespace_repository=core_containers.db_repo.namespace_repository
        ),
        packages=[CONTROLLERS],
    )
    core_containers.wire(
        core_containers.common,
        packages=[CONTROLLERS, 'user_management_module.authorization'],
    )
    core_containers.wire(
        core_containers.auth, packages=['user_management_module.authorization']
    )
    core_containers.wire(
        core_containers.user,
        packages=[
            'user_management_module.authorization',
            'user_management_module.utils',
        ],
    )
    return make_test_client(namespace_router)
