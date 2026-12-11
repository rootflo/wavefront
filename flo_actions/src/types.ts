export type Row = Record<string, unknown>;

export interface FloActionsOptions {
  /** Floware origin, e.g. http://localhost:8001. Request paths start at /floware/v1. */
  baseUrl: string;
  /** Sent with every request. */
  headers?: Record<string, string>;
  fetch?: typeof fetch;
}

export interface InsertResult {
  message: string;
}

export interface UpdateOptions {
  /** OData filter selecting the rows, e.g. "id eq 'abc'". */
  filter: string;
  /** Column to new value. */
  data: Row;
}

export interface UpdateResult {
  message: string;
  updated_rows: number;
}

export interface DeleteOptions {
  /** OData filter selecting the rows, e.g. "id eq 'abc'". */
  filter: string;
}

export interface DeleteResult {
  message: string;
  deleted_rows: number;
}

export interface ExecuteQueryOptions {
  /** Values for the parameters the query declares. Every value is sent as a string. */
  params?: Record<string, unknown>;
  /** OData expression substituted for the query's {{filters}} placeholder. */
  filter?: string;
  limit?: number;
  offset?: number;
  /** Results are cached server-side for 2 minutes. Off by default so a read after a write sees it. */
  useCache?: boolean;
}

/** Rows keyed by each sub-query id in the query's YAML. */
export type QueryResult = Record<string, Row[]>;
