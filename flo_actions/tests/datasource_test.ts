import assert from 'node:assert/strict';
import { FloActionsError } from '../src/mod.ts';
import { ok, stubbed } from './helpers.ts';

const DS = '11111111-2222-3333-4444-555555555555';

Deno.test('insert posts rows to the table resource', async () => {
  const { flo, calls } = stubbed(() => ok({ message: 'Inserted 2 rows successfully' }));

  const result = await flo.datasource.insert(DS, 'approvals', [{ id: 1 }, { id: 2 }]);

  assert.deepEqual(result, { message: 'Inserted 2 rows successfully' });
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].url.pathname, `/floware/v1/datasources/${DS}/resources/approvals`);
  assert.deepEqual(calls[0].body, { data: [{ id: 1 }, { id: 2 }] });
  assert.equal(calls[0].headers.get('Content-Type'), 'application/json');
});

Deno.test('insert wraps a single row in a list', async () => {
  const { flo, calls } = stubbed();

  await flo.datasource.insert(DS, 'approvals', { id: 1 });

  assert.deepEqual(calls[0].body, { data: [{ id: 1 }] });
});

Deno.test('path segments are URL-encoded', async () => {
  const { flo, calls } = stubbed();

  await flo.datasource.insert('ds/1', 'my table', { id: 1 });

  assert.equal(calls[0].url.pathname, '/floware/v1/datasources/ds%2F1/resources/my%20table');
});

Deno.test('update patches with filter and data', async () => {
  const { flo, calls } = stubbed(() => ok({ message: 'Updated 3 rows', updated_rows: 3 }));

  const result = await flo.datasource.update(DS, 'approvals', {
    filter: "claim_id eq 'C-1'",
    data: { status: 'APPROVED' },
  });

  assert.equal(result.updated_rows, 3);
  assert.equal(calls[0].method, 'PATCH');
  assert.equal(calls[0].url.pathname, `/floware/v1/datasources/${DS}/resources/approvals`);
  assert.deepEqual(calls[0].body, { filter: "claim_id eq 'C-1'", data: { status: 'APPROVED' } });
});

Deno.test('delete sends the filter in the body', async () => {
  const { flo, calls } = stubbed(() => ok({ message: 'Deleted 1 rows', deleted_rows: 1 }));

  const result = await flo.datasource.delete(DS, 'approvals', { filter: "id eq 'a'" });

  assert.equal(result.deleted_rows, 1);
  assert.equal(calls[0].method, 'DELETE');
  assert.deepEqual(calls[0].body, { filter: "id eq 'a'" });
});

Deno.test('executeQuery returns rows keyed by sub-query id', async () => {
  const { flo, calls } = stubbed(() =>
    ok({
      recent: { status: 'success', error: null, description: '', result: [{ id: 1 }] },
      totals: { status: 'success', error: null, description: '', result: [] },
    })
  );

  const rows = await flo.datasource.executeQuery(DS, 'recent-approvals', {
    params: { claim_id: 'C-1', min: 5, active: true },
  });

  assert.deepEqual(rows, { recent: [{ id: 1 }], totals: [] });
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].url.pathname, `/floware/v1/${DS}/dynamic-queries/recent-approvals/execute`);
  assert.deepEqual(calls[0].body, { params: { claim_id: 'C-1', min: '5', active: 'true' } });
});

Deno.test('executeQuery bypasses the cache and omits unset query params by default', async () => {
  const { flo, calls } = stubbed(() => ok({}));

  await flo.datasource.executeQuery(DS, 'q');

  const query = Object.fromEntries(calls[0].url.searchParams);
  assert.deepEqual(query, { force_fetch: '1' });
  assert.deepEqual(calls[0].body, { params: {} });
});

Deno.test('executeQuery sends filter, paging and cache options', async () => {
  const { flo, calls } = stubbed(() => ok({}));

  await flo.datasource.executeQuery(DS, 'q', {
    filter: "status eq 'open'",
    limit: 50,
    offset: 100,
    useCache: true,
  });

  const query = Object.fromEntries(calls[0].url.searchParams);
  assert.deepEqual(query, {
    $filter: "status eq 'open'",
    limit: '50',
    offset: '100',
    force_fetch: '0',
  });
});

Deno.test('executeQuery throws when a sub-query failed inside a 200', async () => {
  const { flo } = stubbed(() =>
    ok({
      recent: { status: 'success', error: null, result: [] },
      totals: { status: 'error', error: 'column "x" does not exist', result: [] },
    })
  );

  await assert.rejects(
    flo.datasource.executeQuery(DS, 'q'),
    (e: unknown) =>
      e instanceof FloActionsError &&
      e.message === `Query 'totals' failed: column "x" does not exist`,
  );
});
