import { FloActions } from '../src/mod.ts';

export interface Call {
  method: string;
  url: URL;
  headers: Headers;
  body: unknown;
}

export interface StubResponse {
  status?: number;
  body?: unknown;
}

export const BASE_URL = 'http://floware.test';

export function ok(data: unknown): StubResponse {
  return { status: 200, body: { meta: { status: 'success', code: 1, error: null }, data } };
}

export function failure(status: number, error: string): StubResponse {
  return { status, body: { meta: { status: 'failure', code: -1, error }, data: null } };
}

/** A FloActions whose fetch records each call and answers with `respond`. */
export function stubbed(
  respond: (call: Call) => StubResponse = () => ok({}),
  options: { baseUrl?: string; headers?: Record<string, string> } = {},
): { flo: FloActions; calls: Call[] } {
  const calls: Call[] = [];
  const fetch = (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const call: Call = {
      method: init?.method ?? 'GET',
      url: new URL(String(input)),
      headers: new Headers(init?.headers),
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined,
    };
    calls.push(call);
    const { status = 200, body } = respond(call);
    const text = typeof body === 'string' ? body : JSON.stringify(body ?? null);
    return Promise.resolve(new Response(text, { status }));
  };
  const flo = new FloActions({
    baseUrl: options.baseUrl ?? BASE_URL,
    headers: options.headers,
    fetch: fetch as typeof globalThis.fetch,
  });
  return { flo, calls };
}
