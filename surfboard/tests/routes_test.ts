// routes.json is the allowlist flo-hermes enforces; an SDK call it doesn't cover fails with 403.
import assert from 'node:assert/strict';
import routes from '../routes.json' with { type: 'json' };
import { ConfigurationActions, DatasourceActions } from '../src/mod.ts';
import { type Call, ok, stubbed } from './helpers.ts';

const DS = '11111111-2222-3333-4444-555555555555';

const compiled = routes.map((r) => ({ method: r.method, path: new RegExp(r.path) }));

function allowed(call: Call): boolean {
  return compiled.some((r) => r.method === call.method && r.path.test(call.url.pathname));
}

function methodNames(proto: object): string[] {
  return Object.getOwnPropertyNames(proto).filter((n) => n !== 'constructor').sort();
}

Deno.test('every SDK method is exercised below', () => {
  assert.deepEqual(methodNames(DatasourceActions.prototype), [
    'delete',
    'executeQuery',
    'insert',
    'update',
  ]);
  assert.deepEqual(methodNames(ConfigurationActions.prototype), ['get']);
});

Deno.test('every SDK call matches a route in routes.json', async () => {
  const { flo, calls } = stubbed(() => ok({}));

  await flo.datasource.insert(DS, 'approvals', { id: 1 });
  await flo.datasource.update(DS, 'approvals', { filter: "id eq '1'", data: { a: 1 } });
  await flo.datasource.delete(DS, 'approvals', { filter: "id eq '1'" });
  await flo.datasource.executeQuery(DS, 'recent', { filter: "a eq 'b'" });
  await flo.configuration.get('claims', 'approval-rules');

  assert.equal(calls.length, 5);
  for (const call of calls) {
    assert.ok(allowed(call), `${call.method} ${call.url.pathname} is not in routes.json`);
  }
});

Deno.test('routes.json does not allow other floware routes', () => {
  const blocked: Array<[string, string]> = [
    ['GET', `/floware/v1/datasources/${DS}/resources/approvals`],
    ['POST', `/floware/v1/${DS}/dynamic-queries/recent/export`],
    ['POST', '/floware/v1/message-processors/x/execute'],
    ['GET', '/floware/v1/llm-inference-configs'],
    ['PUT', '/floware/v1/configurations/claims/approval-rules'],
    ['GET', '/floware/v1/configurations'],
  ];
  for (const [method, pathname] of blocked) {
    const call = { method, url: new URL(`http://h${pathname}`) } as Call;
    assert.ok(!allowed(call), `${method} ${pathname} should not be allowed`);
  }
});
