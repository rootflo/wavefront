import { FloActionsError } from './errors.ts';

export type Query = Record<string, string | number | undefined>;

export interface RequestOptions {
  query?: Query;
  body?: unknown;
}

export class HttpClient {
  readonly #baseUrl: string;
  readonly #headers: Record<string, string>;
  readonly #fetch: typeof fetch;

  constructor(baseUrl: string, headers: Record<string, string> = {}, fetchFn?: typeof fetch) {
    this.#baseUrl = baseUrl.replace(/\/+$/, '');
    this.#headers = headers;
    this.#fetch = fetchFn ?? globalThis.fetch;
  }

  /** Sends a request and returns the `data` of floware's response envelope. */
  async request<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
    // Concatenate rather than resolve, so a path prefix on baseUrl is kept.
    const url = new URL(this.#baseUrl + path);
    for (const [key, value] of Object.entries(options.query ?? {})) {
      if (value !== undefined) url.searchParams.set(key, String(value));
    }

    const headers: Record<string, string> = { Accept: 'application/json' };
    if (options.body !== undefined) headers['Content-Type'] = 'application/json';

    let response: Response;
    try {
      response = await this.#fetch(url, {
        method,
        headers: { ...headers, ...this.#headers },
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
      });
    } catch (e) {
      throw new FloActionsError(`Failed to reach floware: ${e instanceof Error ? e.message : e}`, 0);
    }

    let text: string;
    try {
      text = await response.text();
    } catch (e) {
      // Floware answered, so a write may have been applied even though its result is lost.
      throw new FloActionsError(
        `Failed to read floware's response to ${method} ${path} (${response.status}): ${
          e instanceof Error ? e.message : e
        }`,
        response.status,
      );
    }
    let body: unknown = text;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      // Not JSON (e.g. a proxy error page); keep the raw text.
    }

    if (!response.ok) {
      const detail = errorMessage(body) ?? `HTTP ${response.status}`;
      throw new FloActionsError(
        `${method} ${path} failed (${response.status}): ${detail}`,
        response.status,
        body,
      );
    }
    if (!isObject(body) || !('data' in body)) {
      throw new FloActionsError(
        `${method} ${path} returned an unexpected response`,
        response.status,
        body,
      );
    }
    return body.data as T;
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

// Floware's envelope, FastAPI's validation errors and hermes's proxy errors each put the reason
// in a different place.
function errorMessage(body: unknown): string | undefined {
  if (typeof body === 'string') return body.trim().slice(0, 500) || undefined;
  if (!isObject(body)) return undefined;

  if (isObject(body.meta) && typeof body.meta.error === 'string' && body.meta.error) {
    return body.meta.error;
  }
  if (typeof body.detail === 'string') return body.detail;
  if (Array.isArray(body.detail)) {
    return body.detail
      .map((d) => {
        if (!isObject(d)) return String(d);
        const loc = Array.isArray(d.loc) ? `${d.loc.join('.')}: ` : '';
        return `${loc}${d.msg}`;
      })
      .join('; ');
  }
  if (typeof body.error === 'string' && body.error) {
    return typeof body.details === 'string' && body.details
      ? `${body.error}: ${body.details}`
      : body.error;
  }
  return undefined;
}
