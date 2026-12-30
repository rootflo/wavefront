import asyncio
from db_repo_module.copies import choose, file_path, to_choose_from
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
import yaml
from common_module.errors import ResourceNotFound
from common_module.log.logger import logger
from common_module.utils.validators import is_valid_uuid
from datasource.executor import DatasourceBusyError, run_blocking
from flo_cloud.cloud_storage import CloudStorageManager
from db_repo_module.models.datasource import Datasource
from db_repo_module.models.dynamic_query_yaml import DynamicQueryYaml
from sqlalchemy import func, select
from typing import Optional


class DynamicQueryService:
    def __init__(
        self,
        cloud_storage_manager: CloudStorageManager,
        dynamic_query_repo: SQLAlchemyRepository[DynamicQueryYaml],
        bucket_name: Optional[str] = None,
    ):
        self.cloud_storage_manager = cloud_storage_manager
        self.dynamic_query_repo = dynamic_query_repo
        self.bucket_name = bucket_name
        # Uploads go under v2/<datasource_id>/. Legacy uploads live at
        # v1/<query_id>.yaml and are still read through each row's recorded
        # file_path; keeping the namespaces apart means a new key can never land
        # on a legacy one, and anything left under v1/ is legacy.
        self.prefix = 'dynamic_query/v2'

    async def _find_datasource(self, datasource_id: str, changing: bool = False):
        """The datasource that ``datasource_id`` means, or None. Its queries are the
        rows and files of that one copy."""
        if not is_valid_uuid(datasource_id):
            return None
        async with self.dynamic_query_repo.session() as session:
            copies = await session.execute(
                select(Datasource.namespace_id, Datasource.is_original).where(
                    Datasource.id == datasource_id
                ),
                execution_options=to_choose_from(changing),
            )
            return choose(copies.all(), changing)

    async def _save_file_and_record(
        self,
        file_content: bytes,
        file_key: str,
        yaml_id: str,
        datasource_id: str,
        namespace_id: str,
    ) -> None:
        await run_blocking(
            self.cloud_storage_manager.save_small_file,
            file_content=file_content,
            bucket_name=self.bucket_name,
            key=file_key,
            disable_cache=True,
        )
        # Scoped by the composite (name, datasource_id, namespace) key so the same
        # query name is independent per datasource and per copy of it.
        await self.dynamic_query_repo.upsert(
            filters={
                'name': yaml_id,
                'datasource_id': datasource_id,
                'namespace_id': namespace_id,
            },
            file_path=file_key,
        )

    async def _delete_file_and_record(
        self, stored_path: str, query_id: str, datasource_id: str, namespace_id: str
    ) -> None:
        await run_blocking(
            self.cloud_storage_manager.delete_file, self.bucket_name, stored_path
        )
        # Scoped to this datasource so another datasource's query with the same
        # name is untouched.
        await self.dynamic_query_repo.delete_all(
            name=query_id, datasource_id=datasource_id, namespace_id=namespace_id
        )

    async def store_yaml_to_bucket(self, yaml_content: dict, datasource_id: str):
        """Store YAML file to cloud storage and save metadata to database

        Args:
            yaml_content: The YAML content as a dictionary
            datasource_id: The ID of the datasource

        Raises:
            ValueError: If YAML file is invalid or missing required 'id' field
        """
        datasource = await self._find_datasource(datasource_id, changing=True)
        if not datasource:
            raise ResourceNotFound(f'Datasource not found: {datasource_id}')
        try:
            yaml_id = yaml_content.get('id', '')
            if not yaml_id:
                raise ValueError("YAML file must contain an 'id' field")

            # generating file key, partitioned per datasource so the same
            # query name can exist independently across datasources
            file_key = file_path(
                datasource, f'{self.prefix}/{datasource_id}/{yaml_id}.yaml'
            )

            # Convert the dictionary to YAML string and then to bytes
            yaml_string = yaml.dump(yaml_content, default_flow_style=False)
            file_content = yaml_string.encode('utf-8')

            # Shielded: if the request is cancelled mid-upload, the file and its
            # metadata row are still written together.
            await asyncio.shield(
                self._save_file_and_record(
                    file_content,
                    file_key,
                    yaml_id,
                    datasource_id,
                    datasource.namespace_id,
                )
            )

        except ValueError as e:
            logger.error(f'Error uploading dynamic query YAML {yaml_id}: {str(e)}')
            raise
        except DatasourceBusyError:
            # Overload, not a bad upload: let it reach the 503 handler.
            raise
        except Exception as e:
            logger.error(
                f'Unexpected error uploading dynamic query YAML {yaml_id}: {str(e)}'
            )
            raise ValueError(f'Failed to upload YAML file: {str(e)}')

    async def retrive_dynamic_query_yaml(
        self, datasource_id: str, limit: int = 50, offset: int = 0
    ):
        """Retrieve dynamic query YAML metadata for a datasource from the database

        Args:
            datasource_id: The ID of the datasource to filter queries by
            limit: Maximum number of records to return
            offset: Number of records to skip

        Returns:
            dict: Contains yamls list, pagination info, and total count
        """
        datasource = await self._find_datasource(datasource_id)
        if not datasource:
            return {
                'yamls': [],
                'has_more': False,
                'limit': limit,
                'offset': offset,
                'total_count': 0,
            }
        of_datasource = (
            DynamicQueryYaml.datasource_id == datasource_id,
            DynamicQueryYaml.namespace_id == datasource.namespace_id,
        )
        async with self.dynamic_query_repo.session() as session:
            total_count = await session.scalar(
                select(func.count()).select_from(DynamicQueryYaml).where(*of_datasource)
            )
            query = (
                select(DynamicQueryYaml)
                .where(*of_datasource)
                .order_by(DynamicQueryYaml.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
            records = (await session.scalars(query)).all()

        # One entry per record, never filtered after LIMIT: clients advance their
        # offset by the number of entries, which must match the rows read.
        yamls = []
        for record in records:
            # A copy's files are under its namespace's folder, which is no version.
            splitter = record.file_path.removeprefix(
                f'namespaces/{datasource.namespace_id}/'
            ).split('/')
            yamls.append(
                {
                    'version': splitter[1] if len(splitter) >= 3 else None,
                    'file': splitter[-1],
                    'full_path': record.file_path,
                }
            )

        return {
            'yamls': yamls,
            'has_more': offset + len(records) < total_count,
            'limit': limit,
            'offset': offset,
            'total_count': total_count,
        }

    async def get_dynamic_yaml_query(self, datasource_id: str, query_id: str):
        """Get dynamic yaml query from cloud storage

        Args:
            datasource_id: The ID of the datasource the query must belong to
            query_id: The ID of the query

        Returns:
            dict: Contains yaml query and their parameters
        """
        datasource = await self._find_datasource(datasource_id)
        if not datasource:
            return None, None
        query_record = await self.dynamic_query_repo.find_one(
            name=query_id,
            datasource_id=datasource_id,
            namespace_id=datasource.namespace_id,
        )
        if not query_record:
            return None, None

        file_content = await run_blocking(
            self.cloud_storage_manager.read_file,
            self.bucket_name,
            query_record.file_path,
        )
        yaml_query = yaml.safe_load(file_content.decode('utf-8'))
        if not yaml_query:
            raise ValueError('YAML file is invalid')

        querys = []
        for query in yaml_query['queries']:
            query_data = {
                'id': query['id'],
                'query': query['query'],
            }
            if 'description' in query:
                query_data['description'] = query['description']
            # Add parameters only if they exist in the query
            if 'parameters' in query and query['parameters']:
                # Handle both list format (with name/type) and dict format
                if isinstance(query['parameters'], list):
                    query_data['parameters'] = query['parameters']
                else:
                    raise ValueError('Invalid parameters format')

            querys.append(query_data)

        return querys, yaml_query['name'] if 'name' in yaml_query else None

    async def delete_dynamic_query(self, datasource_id: str, query_id: str):
        """Delete dynamic query from cloud storage and database

        Args:
            datasource_id: The ID of the datasource
            query_id: The ID of the query
        """
        datasource = await self._find_datasource(datasource_id, changing=True)
        try:
            # cheking whether the given query id is present in the database
            query = datasource and await self.dynamic_query_repo.find_one(
                name=query_id,
                datasource_id=datasource_id,
                namespace_id=datasource.namespace_id,
            )
            if not query:
                raise ResourceNotFound(f'Query {query_id} not found')

            # Shielded: if the request is cancelled mid-delete, the metadata row
            # does not outlive the file it points to.
            await asyncio.shield(
                self._delete_file_and_record(
                    query.file_path, query_id, datasource_id, datasource.namespace_id
                )
            )

        except Exception as e:
            logger.error(f'Error deleting dynamic query {query_id}: {str(e)}')
            raise
