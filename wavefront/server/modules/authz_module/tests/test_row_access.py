"""row_access: every row, the provider's row filters, or none."""

from starlette.requests import Request

from authz_module import (
    ANONYMOUS,
    AuthzProvider,
    BaseAuthorizer,
    Decision,
    Legacy,
    RequestContext,
    ResourceRef,
    RowAccess,
    RowFilter,
    define_action,
    row_access,
    user_principal,
)
from authz_module.default import DefaultAuthorizer, DenyingResolver

ALICE = user_principal('alice', role_id='r-alice')
DATASOURCE = ResourceRef('datasource', 'd1')
UNRESTRICTED = 'test_rows:ReadAllRows'
define_action(UNRESTRICTED, legacy=Legacy.ADMIN)

REGION = RowFilter('region', ('north', 'south'))


class Authorizer(BaseAuthorizer):
    def __init__(self, *, unrestricted=False, filters=()):
        self.unrestricted, self.filters = unrestricted, list(filters)
        self.asked = []

    async def authorize(self, principal, action, resource, ctx):
        return Decision(self.unrestricted and action == UNRESTRICTED)

    async def row_filters(self, principal, datasource, ctx):
        self.asked.append((principal, datasource))
        return self.filters


def request_for(authorizer, principal=ALICE) -> Request:
    provider = AuthzProvider(authenticator=None, authorizer=authorizer)
    return Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': '/',
            'headers': [],
            'query_string': b'',
            'state': {'authz_provider': provider, 'principal': principal},
        }
    )


async def access(authorizer, principal=ALICE) -> RowAccess:
    return await row_access(
        request_for(authorizer, principal),
        DATASOURCE,
        unrestricted_action=UNRESTRICTED,
    )


async def test_unrestricted_action_reads_every_row_without_asking_for_filters():
    authorizer = Authorizer(unrestricted=True, filters=[REGION])
    result = await access(authorizer)
    assert result == RowAccess.all_rows()
    assert not result.denied
    assert authorizer.asked == []


async def test_otherwise_the_providers_filters_apply():
    authorizer = Authorizer(filters=[REGION])
    result = await access(authorizer)
    assert result.filters == (REGION,)
    assert not result.unrestricted and not result.denied
    assert authorizer.asked == [(ALICE, DATASOURCE)]


async def test_no_filters_means_no_rows():
    assert (await access(Authorizer())).denied


async def test_a_filter_with_no_values_means_no_rows():
    result = await access(Authorizer(filters=[REGION, RowFilter('branch', ())]))
    assert result.denied
    assert not RowAccess(unrestricted=True, filters=(RowFilter('x', ()),)).denied


async def test_base_authorizer_grants_no_rows():
    assert await BaseAuthorizer().row_filters(ALICE, DATASOURCE, None) == []


class FilterResolver(DenyingResolver):
    async def row_filters(self, principal, datasource):
        return [REGION]


async def test_default_authorizer_asks_its_resolver():
    authorizer = DefaultAuthorizer(FilterResolver())
    ctx = RequestContext()
    assert await authorizer.row_filters(ALICE, DATASOURCE, ctx) == [REGION]
    assert await authorizer.row_filters(ANONYMOUS, DATASOURCE, ctx) == []
    assert (
        await DefaultAuthorizer(DenyingResolver()).row_filters(ALICE, DATASOURCE, ctx)
        == []
    )
