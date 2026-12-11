import assert from 'node:assert/strict';
import { FloActionsError } from '../src/mod.ts';
import { failure, ok, stubbed } from './helpers.ts';

Deno.test('get returns the stored document', async () => {
  const doc = { auto_approve_limit: 5000, refer_below_confidence: 0.8 };
  const { flo, calls } = stubbed(() => ok(doc));

  const result = await flo.configuration.get<typeof doc>('claims', 'approval-rules');

  assert.deepEqual(result, doc);
  assert.equal(calls[0].method, 'GET');
  assert.equal(calls[0].url.pathname, '/floware/v1/configurations/claims/approval-rules');
  assert.equal(calls[0].headers.get('Content-Type'), null);
});

Deno.test('get throws with the server message when the configuration is missing', async () => {
  const { flo } = stubbed(() =>
    failure(404, "Configuration 'approval-rules' not found in namespace 'claims'")
  );

  await assert.rejects(
    flo.configuration.get('claims', 'approval-rules'),
    (e: unknown) =>
      e instanceof FloActionsError &&
      e.status === 404 &&
      e.message.endsWith("Configuration 'approval-rules' not found in namespace 'claims'"),
  );
});
