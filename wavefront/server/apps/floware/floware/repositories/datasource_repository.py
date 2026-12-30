from typing import Any

from authz_module.enforcement import sees_everything
from db_repo_module.cache.application_cache import DATASOURCES_CACHE_KEY
from db_repo_module.models.datasource import Datasource
from floware.repositories.base_cached_repository import BaseCachedRepository


class AppDatasourceRepository(BaseCachedRepository[Datasource]):
    async def get_all(self) -> list[dict[str, Any]]:
        use_cache = sees_everything()
        cached = self._read_cache(DATASOURCES_CACHE_KEY) if use_cache else None
        if cached is not None:
            return cached

        datasources = await self.repository.find()
        payload = [
            datasource.to_dict(exclude_config=True) for datasource in datasources
        ]
        if use_cache:
            self._write_cache(DATASOURCES_CACHE_KEY, payload)
        return payload
