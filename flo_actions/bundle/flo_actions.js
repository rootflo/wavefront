// flo_actions 0.1.0
// sha256: 4f1da07c51645daf25d0b33cd4967b9de77c0d39742e234cbe2df4ee75785030
// built: 2026-12-14T07:07:27.652Z
// src/configuration.ts
var ConfigurationActions = class {
  #http;
  constructor(http) {
    this.#http = http;
  }
  /** Returns the stored configuration document. */
  get(namespace, key) {
    return this.#http.request("GET", `/floware/v1/configurations/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`);
  }
};

// src/errors.ts
var FloActionsError = class extends Error {
  status;
  body;
  constructor(message, status, body = null) {
    super(message);
    this.name = "FloActionsError";
    this.status = status;
    this.body = body;
  }
};

// src/datasource.ts
function resourcePath(datasourceId, table) {
  return `/floware/v1/datasources/${encodeURIComponent(datasourceId)}/resources/${encodeURIComponent(table)}`;
}
var DatasourceActions = class {
  #http;
  constructor(http) {
    this.#http = http;
  }
  /** Inserts one row or many. Floware sets `created_at` on every row. */
  insert(datasourceId, table, rows) {
    return this.#http.request("POST", resourcePath(datasourceId, table), {
      body: {
        data: Array.isArray(rows) ? rows : [
          rows
        ]
      }
    });
  }
  update(datasourceId, table, options) {
    return this.#http.request("PATCH", resourcePath(datasourceId, table), {
      body: {
        filter: options.filter,
        data: options.data
      }
    });
  }
  /** Postgres datasources only. */
  delete(datasourceId, table, options) {
    return this.#http.request("DELETE", resourcePath(datasourceId, table), {
      body: {
        filter: options.filter
      }
    });
  }
  /** Runs a registered dynamic query and returns rows keyed by sub-query id. */
  async executeQuery(datasourceId, queryId, options = {}) {
    const { params = {}, filter, limit, offset, useCache = false } = options;
    const results = await this.#http.request("POST", `/floware/v1/${encodeURIComponent(datasourceId)}/dynamic-queries/${encodeURIComponent(queryId)}/execute`, {
      query: {
        $filter: filter || void 0,
        limit,
        offset,
        force_fetch: useCache ? 0 : 1
      },
      // The endpoint 422s on non-string param values.
      body: {
        params: Object.fromEntries(Object.entries(params).map(([k, v]) => [
          k,
          String(v)
        ]))
      }
    });
    const rows = {};
    for (const [subQueryId, entry] of Object.entries(results)) {
      if (entry.status === "error") {
        throw new FloActionsError(`Query '${subQueryId}' failed: ${entry.error}`, 200, results);
      }
      rows[subQueryId] = entry.result ?? [];
    }
    return rows;
  }
};

// src/http.ts
var HttpClient = class {
  #baseUrl;
  #headers;
  #fetch;
  constructor(baseUrl, headers = {}, fetchFn) {
    this.#baseUrl = baseUrl.replace(/\/+$/, "");
    this.#headers = headers;
    this.#fetch = fetchFn ?? globalThis.fetch;
  }
  /** Sends a request and returns the `data` of floware's response envelope. */
  async request(method, path, options = {}) {
    const url = new URL(this.#baseUrl + path);
    for (const [key, value] of Object.entries(options.query ?? {})) {
      if (value !== void 0) url.searchParams.set(key, String(value));
    }
    const headers = {
      Accept: "application/json"
    };
    if (options.body !== void 0) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await this.#fetch(url, {
        method,
        headers: {
          ...headers,
          ...this.#headers
        },
        body: options.body === void 0 ? void 0 : JSON.stringify(options.body)
      });
    } catch (e) {
      throw new FloActionsError(`Failed to reach floware: ${e instanceof Error ? e.message : e}`, 0);
    }
    let text;
    try {
      text = await response.text();
    } catch (e) {
      throw new FloActionsError(`Failed to read floware's response to ${method} ${path} (${response.status}): ${e instanceof Error ? e.message : e}`, response.status);
    }
    let body = text;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
    }
    if (!response.ok) {
      const detail = errorMessage(body) ?? `HTTP ${response.status}`;
      throw new FloActionsError(`${method} ${path} failed (${response.status}): ${detail}`, response.status, body);
    }
    if (!isObject(body) || !("data" in body)) {
      throw new FloActionsError(`${method} ${path} returned an unexpected response`, response.status, body);
    }
    return body.data;
  }
};
function isObject(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function errorMessage(body) {
  if (typeof body === "string") return body.trim().slice(0, 500) || void 0;
  if (!isObject(body)) return void 0;
  if (isObject(body.meta) && typeof body.meta.error === "string" && body.meta.error) {
    return body.meta.error;
  }
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) {
    return body.detail.map((d) => {
      if (!isObject(d)) return String(d);
      const loc = Array.isArray(d.loc) ? `${d.loc.join(".")}: ` : "";
      return `${loc}${d.msg}`;
    }).join("; ");
  }
  if (typeof body.error === "string" && body.error) {
    return typeof body.details === "string" && body.details ? `${body.error}: ${body.details}` : body.error;
  }
  return void 0;
}

// src/flo_actions.ts
var FloActions = class {
  datasource;
  configuration;
  constructor(options) {
    if (!options?.baseUrl) throw new TypeError("FloActions: baseUrl is required");
    const http = new HttpClient(options.baseUrl, options.headers, options.fetch);
    this.datasource = new DatasourceActions(http);
    this.configuration = new ConfigurationActions(http);
  }
};

// src/mod.ts
var mod_default = FloActions;
export {
  ConfigurationActions,
  DatasourceActions,
  FloActions,
  FloActionsError,
  mod_default as default
};
