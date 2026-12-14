import assert from 'node:assert/strict';
import { FloActions, FloActionsError } from '../src/mod.ts';
import FloActionsDefault from '../src/mod.ts';
import { failure, ok, stubbed } from './helpers.ts';

function rejectsWith(promise: Promise<unknown>, status: number, message: string) {
  return assert.rejects(promise, (e: unknown) => {
    assert.ok(e instanceof FloActionsError);
    assert.equal(e.status, status);
    assert.equal(e.message, message);
    return true;
  });
}

const PATH = '/floware/v1/configurations/ns/key';

Deno.test('default export is the FloActions class', () => {
  assert.equal(FloActionsDefault, FloActions);
});

Deno.test('baseUrl is required', () => {
  assert.throws(() => new FloActions({ baseUrl: '' }), TypeError);
});

Deno.test('a path prefix and trailing slash on baseUrl are handled', async () => {
  const { flo, calls } = stubbed(() => ok({}), { baseUrl: 'http://127.0.0.1:8090/x/abc/' });

  await flo.configuration.get('ns', 'key');

  assert.equal(calls[0].url.href, `http://127.0.0.1:8090/x/abc${PATH}`);
});

Deno.test('custom headers are sent on every request', async () => {
  const { flo, calls } = stubbed(() => ok({}), { headers: { 'X-Passthrough': 's' } });

  await flo.configuration.get('ns', 'key');

  assert.equal(calls[0].headers.get('X-Passthrough'), 's');
  assert.equal(calls[0].headers.get('Accept'), 'application/json');
});

Deno.test('error message comes from the floware envelope', async () => {
  const { flo } = stubbed(() => failure(403, 'Only admin, manager or editor users can delete rows'));

  await rejectsWith(
    flo.configuration.get('ns', 'key'),
    403,
    `GET ${PATH} failed (403): Only admin, manager or editor users can delete rows`,
  );
});

Deno.test('error message joins FastAPI validation errors', async () => {
  const { flo } = stubbed(() => ({
    status: 422,
    body: {
      detail: [
        { loc: ['body', 'params', 'n'], msg: 'Input should be a valid string' },
        { loc: ['body', 'filter'], msg: 'Field required' },
      ],
    },
  }));

  await rejectsWith(
    flo.configuration.get('ns', 'key'),
    422,
    `GET ${PATH} failed (422): body.params.n: Input should be a valid string; body.filter: Field required`,
  );
});

Deno.test('error message reads the hermes proxy shape', async () => {
  const { flo } = stubbed(() => ({
    status: 403,
    body: { error: 'Route not allowed', details: `GET ${PATH}` },
  }));

  await rejectsWith(
    flo.configuration.get('ns', 'key'),
    403,
    `GET ${PATH} failed (403): Route not allowed: GET ${PATH}`,
  );
});

Deno.test('a non-JSON error body is quoted', async () => {
  const { flo } = stubbed(() => ({ status: 502, body: 'Bad Gateway' }));

  await rejectsWith(flo.configuration.get('ns', 'key'), 502, `GET ${PATH} failed (502): Bad Gateway`);
});

Deno.test('an empty error body falls back to the status', async () => {
  const { flo } = stubbed(() => ({ status: 500, body: '' }));

  await rejectsWith(flo.configuration.get('ns', 'key'), 500, `GET ${PATH} failed (500): HTTP 500`);
});

Deno.test('a 200 without the envelope is rejected', async () => {
  const { flo } = stubbed(() => ({ status: 200, body: [1, 2] }));

  await rejectsWith(
    flo.configuration.get('ns', 'key'),
    200,
    `GET ${PATH} returned an unexpected response`,
  );
});

Deno.test('a network failure has status 0', async () => {
  const flo = new FloActions({
    baseUrl: 'http://floware.test',
    fetch: () => Promise.reject(new TypeError('connection refused')),
  });

  await rejectsWith(
    flo.configuration.get('ns', 'key'),
    0,
    'Failed to reach floware: connection refused',
  );
});

Deno.test('a body that fails mid-read keeps the response status', async () => {
  let attempts = 0;
  const flo = new FloActions({
    baseUrl: 'http://floware.test',
    fetch: () => {
      attempts++;
      const body = new ReadableStream({
        pull: (controller) => controller.error(new TypeError('connection reset')),
      });
      return Promise.resolve(new Response(body, { status: 200 }));
    },
  });

  await rejectsWith(
    flo.datasource.insert('ds', 't', { a: 1 }),
    200,
    "Failed to read floware's response to POST /floware/v1/datasources/ds/resources/t (200): connection reset",
  );
  assert.equal(attempts, 1);
});
