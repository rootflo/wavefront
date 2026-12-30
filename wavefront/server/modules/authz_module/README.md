# authz-module

The authentication and authorization layer shared by every wavefront service.

- **`Principal`** — the one identity type a request runs as.
- **`requires(action, ...)` / `public_route`** — every route declares the action it
  performs, or that it is public. `authz lint-routes` fails CI for a route that
  does neither.
- **`Authenticator` / `Authorizer`** — the pluggable pair that turns a request
  into a principal and decides whether that principal may perform an action.
  `AUTHZ_PROVIDER` selects the implementation; the default reproduces each
  service's built-in rules, recorded on every action as its *legacy rule*.
- **Hooks** — `filter_capabilities`, `authorize_call`, `before_query` and
  `record`, called from the agent runtime, the datasource query path and after
  every decision. They are no-ops in the default provider.

## Declaring actions

```python
from authz_module import Legacy, from_path, public_route, requires

@router.put('/v1/agents/{agent_id}')
async def update_agent(
    agent_id: str,
    principal: Principal = Depends(
        requires('agents:UpdateAgent', resource=from_path('agent', 'agent_id'),
                 legacy=Legacy.ADMIN)
    ),
): ...

@router.get('/v1/health', dependencies=[Depends(public_route)])
async def health(): ...
```

Action names are `<service>:<Verb><Noun>`. Read verbs are `Get`, `List`,
`Describe`; writes `Create`, `Update`, `Delete`; execution `Invoke`, `Run`,
`Query`. One action per distinct permission, never per HTTP method or URL.

A check that depends on the request (an admin sees every row, everyone else
their own) is its own action, declared with `define_action` and checked with
`await is_allowed(request, 'users:ListAllUsers')`.

## Providers

`AUTHZ_PROVIDER` names an entry point in the `wavefront.authz` group. Its value is
a factory `(service: str, default: AuthzProvider) -> AuthzProvider`, so a
provider can keep the service's default authenticator and replace only the
authorizer. An unknown name fails at startup rather than falling back.

## Namespaces

Two actions say who may use which namespace. Floware asks them for each request
once `NAMESPACE_ENFORCEMENT` is `report` or `enforce`, but not for its own services.

- `namespaces:UseNamespace`, with the resource `ResourceRef('namespace', <id>)`:
  the namespace that the request names, or `default` if it names none. The id never
  changes, while the name can. By default everyone who is signed in may, so this is
  the one for a provider to answer.
  `GET /v1/namespaces` without a header is not refused. It asks this for each
  namespace, and lists only the usable ones. Everywhere else, a caller who may not
  use `default` has to name another one.
- `namespaces:UseAllNamespaces`: every namespace at once. By default only admins may.
  A service never may, unless it is one of our own.

For every other action, `RequestContext.namespace` says where it would be done: the id
of the namespace, or `*` for all of them. So a provider can let someone edit agents in
one namespace and only see them in another. It is `None` when a request names none and
namespaces are not enforced. The default provider does not look at it.

## CLI

```bash
authz export-catalog floware.router.catalog:routers   # every action as JSON
authz lint-routes floware.router.catalog:routers      # fails on unannotated routes
```
