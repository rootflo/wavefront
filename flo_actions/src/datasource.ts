import { FloActionsError } from './errors.ts';
import type { HttpClient } from './http.ts';
import type {
  DeleteOptions,
  DeleteResult,
  ExecuteQueryOptions,
  InsertResult,
  QueryResult,
  Row,
  UpdateOptions,
  UpdateResult,
} from './types.ts';

interface SubQueryResult {
  status: 'success' | 'error';
  error: string | null;
  description?: string;
  result?: Row[];
}

function resourcePath(datasourceId: string, table: string): string {
  return `/floware/v1/datasources/${encodeURIComponent(datasourceId)}/resources/${
    encodeURIComponent(table)
  }`;
}

export class DatasourceActions {
  readonly #http: HttpClient;

  constructor(http: HttpClient) {
    this.#http = http;
  }

  /** Inserts one row or many. Floware sets `created_at` on every row. */
  insert(datasourceId: string, table: string, rows: Row | Row[]): Promise<InsertResult> {
    return this.#http.request('POST', resourcePath(datasourceId, table), {
      body: { data: Array.isArray(rows) ? rows : [rows] },
    });
  }

  update(datasourceId: string, table: string, options: UpdateOptions): Promise<UpdateResult> {
    return this.#http.request('PATCH', resourcePath(datasourceId, table), {
      body: { filter: options.filter, data: options.data },
    });
  }

  /** Postgres datasources only. */
  delete(datasourceId: string, table: string, options: DeleteOptions): Promise<DeleteResult> {
    return this.#http.request('DELETE', resourcePath(datasourceId, table), {
      body: { filter: options.filter },
    });
  }

  /** Runs a registered dynamic query and returns rows keyed by sub-query id. */
  async executeQuery(
    datasourceId: string,
    queryId: string,
    options: ExecuteQueryOptions = {},
  ): Promise<QueryResult> {
    const { params = {}, filter, limit, offset, useCache = false } = options;
    const results = await this.#http.request<Record<string, SubQueryResult>>(
      'POST',
      `/floware/v1/${encodeURIComponent(datasourceId)}/dynamic-queries/${
        encodeURIComponent(queryId)
      }/execute`,
      {
        query: { $filter: filter || undefined, limit, offset, force_fetch: useCache ? 0 : 1 },
        // The endpoint 422s on non-string param values.
        body: { params: Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])) },
      },
    );

    // A failed sub-query comes back inside a 200.
    const rows: QueryResult = {};
    for (const [subQueryId, entry] of Object.entries(results)) {
      if (entry.status === 'error') {
        throw new FloActionsError(`Query '${subQueryId}' failed: ${entry.error}`, 200, results);
      }
      rows[subQueryId] = entry.result ?? [];
    }
    return rows;
  }
}
