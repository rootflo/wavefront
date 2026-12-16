import re
from typing import Any, Dict, List, Optional

from ..executor import (
    current_statement_timeout,
    limits,
    run_blocking,
    run_blocking_batch,
)
from ..types import DataSourceABC
from ..validation import InvalidResourceError
from flo_cloud.mssql import MSSQLClient
from flo_cloud.postgres import RowMutationResult
from .config import MSSQLConfig


class MSSQLPlugin(DataSourceABC):
    def __init__(self, config: MSSQLConfig):
        self.config = config
        self.client = MSSQLClient(
            host=config.host,
            port=config.port,
            database=config.database,
            user=config.user,
            password=config.password,
            schema=config.schema,
            encrypt=config.encrypt,
            trust_server_certificate=config.trust_server_certificate,
            timeout=limits().connect_timeout_seconds,
            statement_timeout=current_statement_timeout(),
        )
        self.db_name = f'{config.database}.{config.schema}'

    async def test_connection(self) -> bool:
        return await run_blocking(self.client.test_connection)

    def validate_table_name(self, table_name: str) -> None:
        # Writes use the name as given rather than prefixing the schema, so a
        # qualified name is accepted only when it stays in the configured one.
        schema, dot, name = table_name.rpartition('.')
        if dot and schema != self.config.schema:
            raise InvalidResourceError(f'Invalid resource name: {table_name}')
        super().validate_table_name(name)

    def get_schema(self) -> dict:
        table_names = self.client.list_tables()
        return {
            table_name: self.client.get_table_info(table_name)
            for table_name in table_names
        }

    def get_table_names(self, **kwargs) -> list[str]:
        schema = kwargs.get('schema', self.config.schema)
        return self.client.list_tables(schema=schema)

    def fetch_data(
        self,
        table_names: List[str],
        projection: Optional[str] = '*',
        where_clause: Optional[str] = '1=1',
        join_query: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        offset: Optional[int] = 0,
        limit: Optional[int] = 10,
        order_by: Optional[str] = None,
        group_by: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return self.client.execute_query_to_dict(
            projection=projection or '*',
            table_prefix=f'{self.config.schema}.',
            table_names=table_names,
            where_clause=where_clause or '1=1',
            join_query=join_query,
            params=params,
            limit=limit if limit is not None else 10,
            offset=offset if offset is not None else 0,
            order_by=order_by,
            group_by=group_by,
        )

    def insert_rows_json(self, table_name: str, data: List[Dict[str, Any]]) -> None:
        self.client.insert_rows_json(table_name, data)

    def update_rows_json(
        self,
        table_name: str,
        data: Dict[str, Any],
        where_clause: str,
        params: Dict[str, Any],
        capture: bool = False,
        capture_limit: Optional[int] = None,
    ) -> RowMutationResult:
        # No row capture: like insert, this issues the bare statement.
        return self.client.update_rows_json(table_name, data, where_clause, params)

    async def execute_query(
        self, query: str, use_legacy_sql: bool = False, dry_run: bool = False, **kwargs
    ) -> Any:
        params = kwargs.get('params')
        return await run_blocking(self.client.execute_query_as_dict, query, params)

    @staticmethod
    def _apply_pagination(
        query: str, offset: Optional[int], limit: Optional[int]
    ) -> str:
        """Attach SQL Server OFFSET/FETCH pagination to a (trimmed) query.

        SQL Server has no LIMIT; it uses ``OFFSET ... ROWS FETCH NEXT ... ROWS
        ONLY``, which requires an ``ORDER BY``. We scan only the top level
        (ignoring anything inside parentheses, via a paren-depth counter) to
        decide how to attach it:

        - already paginates (OFFSET/FETCH/TOP) -> wrap as a derived table and
          paginate the wrapper (can't stack two OFFSET/FETCH at one level);
        - has its own top-level ORDER BY -> just append OFFSET/FETCH;
        - neither -> append a no-op ``ORDER BY (SELECT NULL)`` plus OFFSET/FETCH.

        A missing offset/limit falls back to 0/100 so results stay bounded.
        """
        effective_offset = 0 if offset is None else offset
        effective_limit = 100 if limit is None else limit
        if effective_offset < 0 or effective_limit <= 0:
            raise ValueError('offset must be >= 0 and limit must be > 0')

        depth = 0
        has_top_level_pagination = False
        has_top_level_order_by = False
        for token in re.split(r'(\(|\))', query):
            if token == '(':
                depth += 1
            elif token == ')':
                depth -= 1
            elif depth == 0:
                if re.search(r'\b(OFFSET|FETCH|TOP)\b', token, re.IGNORECASE):
                    has_top_level_pagination = True
                if re.search(r'\bORDER\s+BY\b', token, re.IGNORECASE):
                    has_top_level_order_by = True

        pagination = (
            f'OFFSET {effective_offset} ROWS ' f'FETCH NEXT {effective_limit} ROWS ONLY'
        )
        if has_top_level_pagination:
            return (
                f'SELECT * FROM ({query}) AS _sub '
                f'ORDER BY (SELECT NULL) {pagination}'
            )
        if has_top_level_order_by:
            return f'{query} {pagination}'
        return f'{query} ORDER BY (SELECT NULL) {pagination}'

    async def execute_dynamic_query(
        self,
        query: List[Dict[str, Any]],
        odata_filter: Optional[str] = None,
        odata_params: Optional[Dict[str, Any]] = None,
        odata_data_filter: Optional[str] = None,
        odata_data_params: Optional[Dict[str, Any]] = None,
        offset: Optional[int] = 0,
        limit: Optional[int] = 100,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        results = {}
        prepared = []

        for query_obj in query:
            query_to_execute = query_obj.get('query', '')
            query_params = query_obj.get('parameters', [])
            query_id = query_obj.get('id')
            if not query_id:
                raise ValueError('Query ID is required')

            if not isinstance(query_params, list):
                raise ValueError(f'parameters for query {query_id} must be a list')
            params_key = [p['name'] for p in query_params]
            params_to_execute: Dict[str, Any] = {}

            if params is None:
                params = {}

            for key in params_key:
                if key not in params:
                    raise ValueError(f'Missing parameter: {key} for query {query_id}')
                params_to_execute[key] = params[key]

            if odata_params:
                params_to_execute.update(odata_params)
            if odata_data_params:
                params_to_execute.update(odata_data_params)

            query_to_execute = query_to_execute.replace(
                '{{rls}}', f'{odata_data_filter}' if odata_data_filter else '1=1'
            )
            query_to_execute = query_to_execute.replace(
                '{{filters}}', f'{odata_filter}' if odata_filter else '1=1'
            )
            query_to_execute = query_to_execute.rstrip().rstrip(';')
            query_to_execute = self._apply_pagination(query_to_execute, offset, limit)

            prepared.append((query_id, query_to_execute, params_to_execute))

        # Every query is validated above before any of them starts, so a bad
        # query further down cannot leave earlier ones running unobserved.
        outcomes = await run_blocking_batch(
            [
                (self.client.execute_query_as_dict, (sql, sql_params))
                for _, sql, sql_params in prepared
            ]
        )

        for (query_id, _, _), outcome in zip(prepared, outcomes):
            if isinstance(outcome, BaseException):
                results[query_id] = {
                    'status': 'error',
                    'error': str(outcome),
                    'description': f'Error executing query {query_id}',
                    'result': [],
                }
            else:
                results[query_id] = {
                    'status': 'success',
                    'error': None,
                    'description': f'Query {query_id} executed successfully',
                    'result': outcome,
                }

        return results


__all__ = ['MSSQLPlugin', 'MSSQLConfig']
