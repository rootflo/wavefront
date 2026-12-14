import type { HttpClient } from './http.ts';

export class ConfigurationActions {
  readonly #http: HttpClient;

  constructor(http: HttpClient) {
    this.#http = http;
  }

  /** Returns the stored configuration document. */
  get<T = unknown>(namespace: string, key: string): Promise<T> {
    return this.#http.request<T>(
      'GET',
      `/floware/v1/configurations/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`,
    );
  }
}
