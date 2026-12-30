from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence

from authz_module import RowFilter
from authz_module.enforcement import (
    NamespaceDenied,
    is_usable,
    refuse,
    sees_everything,
)
from authz_module.scope import system_scope
from common_module.common_container import CommonContainer
from common_module.security.secret_cipher import SecretCipher
from common_module.utils.validators import is_valid_uuid
from datasource import (
    DataSourceType,
    BigQueryConfig,
    RedshiftConfig,
    PostgresConfig,
    MSSQLConfig,
    FileStorageConfig,
    build_file_storage_config,
    get_datasource_secret_fields,
    is_file_storage_type,
)
from datasource.file_storage.config import normalize_storage_path
from db_repo_module.models.datasource import Datasource
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector.wiring import Provide
from dependency_injector.wiring import inject
from fastapi import Depends
from plugins_module.plugins_container import PluginsContainer
from plugins_module.utils.helper import AddDatasourcePayload
from sqlalchemy import select


def refuse_own_bucket(config, application_bucket: str) -> None:
    """A file datasource may not point at this deployment's own bucket.

    It would read and write every namespace's files with the server's own
    credentials. Whoever asks: a datasource is used by more than its creator.
    """
    bucket = getattr(config, 'bucket_name', None) or getattr(
        config, 'container_name', None
    )
    if bucket == application_bucket:
        refuse(
            NamespaceDenied(
                "A datasource cannot use this deployment's own storage bucket", 400
            ),
            'datasource',
        )


# What each type opens, by the names of its config fields.
_PLACES = {
    DataSourceType.AWS_S3: ('bucket_name',),
    DataSourceType.GCS: ('bucket_name',),
    DataSourceType.AZURE_BLOB_STORAGE: ('account_url', 'container_name'),
    DataSourceType.GCP_BIGQUERY: ('project_id', 'dataset_id'),
}


def _uses_the_servers_credentials(config) -> bool:
    # A path is to a key file on the server, and wins over a key.
    return bool(getattr(config, 'credentials_path', None)) or not any(
        getattr(config, own, None)
        for own in ('aws_access_key_id', 'credentials_json', 'client_id')
    )


def _same(field: str, one: str | None, other: str | None) -> bool:
    if field == 'account_url':
        # The one that has more than one spelling.
        one, other = [str(url).lower().rstrip('/') for url in (one, other)]
    return one == other


def _is_inside(folder: str | None, other: str | None) -> bool:
    """Whether a folder is, or is inside, the other."""
    folder, other = [
        f'{path}/' if path else ''
        for path in map(normalize_storage_path, (folder, other))
    ]
    return folder.startswith(other)


# What says which place a datasource opens. None of these is a secret.
PLACE_FIELDS = tuple(sorted({f for fields in _PLACES.values() for f in fields})) + (
    'base_path',
)


def same_place(
    datasource_type: str, one: Mapping[str, Any], other: Mapping[str, Any]
) -> bool:
    """Whether two datasources of this type open the same bucket and folder, or
    the same dataset."""
    fields = _PLACES.get(datasource_type, ())
    return (
        bool(fields)
        and all(_same(field, one.get(field), other.get(field)) for field in fields)
        and any(
            _is_inside(a.get('base_path'), b.get('base_path'))
            for a, b in ((one, other), (other, one))
        )
    )


async def refuse_anothers_place(
    datasource_type: str,
    config,
    datasource_repository: SQLAlchemyRepository[Datasource],
) -> None:
    """A datasource may not open with the server's credentials what a datasource
    of a namespace that the caller can't read opens.

    Those credentials reach every namespace's buckets, so knowing the name of one
    would be enough. A datasource with credentials of its own opens what they allow.

    It may open what one that the caller can read opens in the same way. An admin
    who copies a datasource to another namespace wants both to open it.
    """
    if (
        sees_everything()
        or DataSourceType(datasource_type) not in _PLACES
        or not _uses_the_servers_credentials(config)
    ):
        return
    place = {field: getattr(config, field, None) for field in PLACE_FIELDS}
    with system_scope('look for other datasources of the same place'):
        async with datasource_repository.session() as session:
            others = await session.execute(
                select(Datasource.namespace_id, Datasource.config).where(
                    Datasource.type == datasource_type
                )
            )
    of_others = False
    for namespace, other in others:
        if not same_place(datasource_type, other, place):
            continue
        if not is_usable(namespace):
            of_others = True
        elif _is_inside(
            place['base_path'], other.get('base_path')
        ) and _uses_the_servers_credentials(SimpleNamespace(**other)):
            return
    if of_others:
        refuse(
            NamespaceDenied(
                'This place is not available with the credentials of this '
                'deployment. Use another, or give the datasource its own',
                400,
            ),
            'datasource',
        )


# @inject so callers outside the wired packages (scheduled jobs) that hold an
# imported reference still get secret_cipher injected.
@inject
async def get_datasource_config(
    datasource_id: str,
    datasource_repository: SQLAlchemyRepository[Datasource] = Depends(
        Provide(PluginsContainer.datasource_repository)
    ),
    secret_cipher: SecretCipher = Depends(Provide(CommonContainer.secret_cipher)),
    application_bucket: str = Depends(
        Provide(PluginsContainer.config.storage.application_bucket)
    ),
    on_loaded: Callable[[Datasource], None] | None = None,
) -> tuple[
    DataSourceType,
    BigQueryConfig | RedshiftConfig | PostgresConfig | MSSQLConfig | FileStorageConfig,
]:
    # Without this, a mistyped id raises InvalidTextRepresentation inside the
    # query before find_one can return None, so every caller's "not found -> 404"
    # branch was unreachable and a one-character typo came back as a 500.
    if not is_valid_uuid(datasource_id):
        return None, None

    datasource: Datasource | None = await datasource_repository.find_one(
        id=datasource_id
    )
    if not datasource:
        return None, None
    # For callers that also need to know which copy was meant.
    if on_loaded:
        on_loaded(datasource)

    config = await secret_cipher.areveal_fields(
        datasource.config, get_datasource_secret_fields(datasource.type)
    )

    if is_file_storage_type(datasource.type):
        storage_config = build_file_storage_config(datasource.type, config)
        refuse_own_bucket(storage_config, application_bucket)
        return DataSourceType(datasource.type), storage_config
    elif datasource.type == DataSourceType.GCP_BIGQUERY:
        return DataSourceType.GCP_BIGQUERY, BigQueryConfig(**config)
    elif datasource.type == DataSourceType.AWS_REDSHIFT:
        return DataSourceType.AWS_REDSHIFT, RedshiftConfig(**config)
    elif datasource.type == DataSourceType.POSTGRES:
        return DataSourceType.POSTGRES, PostgresConfig(**config)
    elif datasource.type == DataSourceType.MSSQL:
        return DataSourceType.MSSQL, MSSQLConfig(**config)
    else:
        raise ValueError(f'Invalid datasource type: {datasource.type}')


def row_filter_expression(filters: Sequence[RowFilter]) -> str:
    """The OData filter for row filters: every filter, any one of its values."""
    clauses = []
    for row_filter in filters:
        clauses.append(
            '$or'.join(
                f"({row_filter.field} eq '{value}')" for value in row_filter.values
            )
        )
    return ' $and '.join(clauses)


def validate_datasource_payload(payload: AddDatasourcePayload) -> bool:
    if payload.type not in [
        datasource_type.value for datasource_type in DataSourceType
    ]:
        return False
    return True
