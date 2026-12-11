# flo_actions

A small TypeScript SDK that message processors use to act on floware: write datasource rows, run
dynamic queries and read configurations.

## In a message processor

flo-hermes creates the client before your function runs. It is available as the global
`flo_actions` and as `context.flo_actions`, the function's second argument. There is nothing to
import or configure.

```yaml
type: javascript
description: record an approval
function:
  code: |
    const CLAIMS_DS = '6f1c2a9e-0000-0000-0000-000000000000';

    export default async function (input) {
      const rules = await flo_actions.configuration.get('claims', 'approval-rules');
      await flo_actions.datasource.insert(CLAIMS_DS, 'approvals', {
        claim_id: input.claim_id,
        limit: rules.auto_approve_limit,
      });
      const { recent } = await flo_actions.datasource.executeQuery(CLAIMS_DS, 'recent-approvals', {
        params: { claim_id: input.claim_id },
      });
      return { approvals: recent.length };
    }
input_schema:
  required: [claim_id]
  properties: { claim_id: { type: string } }
```

## Methods

| Method                                                                     | Floware route                                         | Returns                         |
| -------------------------------------------------------------------------- | ----------------------------------------------------- | ------------------------------- |
| `datasource.insert(datasourceId, table, row \| rows)`                      | `POST /floware/v1/datasources/{ds}/resources/{table}` | `{ message }`                   |
| `datasource.update(datasourceId, table, { filter, data })`                 | `PATCH` same                                          | `{ message, updated_rows }`     |
| `datasource.delete(datasourceId, table, { filter })`                       | `DELETE` same (Postgres only)                         | `{ message, deleted_rows }`     |
| `datasource.executeQuery(datasourceId, queryId, { params, filter, ... })` | `POST /floware/v1/{ds}/dynamic-queries/{id}/execute`  | `{ [subQueryId]: rows[] }`      |
| `configuration.get(namespace, key)`                                        | `GET /floware/v1/configurations/{ns}/{key}`           | the stored document             |

- `filter` is an OData expression, e.g. `"claim_id eq 'C-1' $and status eq 'open'"`.
- `executeQuery` sends every `params` value as a string. It bypasses the 2-minute result cache
  unless `useCache: true`, so a read after a write sees the write. It throws if any sub-query
  failed.
- A failed call throws `FloActionsError` with `status` (0 if floware could not be reached), the
  server's message and the raw `body`.

## Access and limits

- Calls run as the hermes service identity, the same as workflow datasource tools. That is
  admin-equivalent: editor-only writes are allowed and row-level security does not apply.
- The sandbox can reach only the routes in [`routes.json`](routes.json). Any other request,
  including a plain `fetch`, is refused.
- The whole function, SDK calls included, must finish within the execution timeout (10 seconds by
  default).
- Don't rely on `console.log` for output; it goes to stderr. Return the result instead.

## Outside hermes

```ts
import { FloActions } from './src/mod.ts';

const flo = new FloActions({
  baseUrl: 'http://localhost:8001',
  headers: { 'X-Passthrough': Deno.env.get('PASSTHROUGH_SECRET')! },
});
```

## Development

```sh
deno task check   # type-check
deno task test    # unit tests
deno task build   # rebuild bundle/flo_actions.js — commit it with the source change
```

floware sends `bundle/flo_actions.js` and `routes.json` to hermes with every execution. CI fails if
the committed bundle is out of date; build it with Deno 2.6.3, the version CI uses, since bundle
output can differ between versions. A new SDK method needs its route added to `routes.json`;
`tests/routes_test.ts` enforces this.
