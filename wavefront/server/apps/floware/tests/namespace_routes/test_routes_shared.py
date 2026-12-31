"""What there is one of for the whole deployment, and why each route is here."""

import pytest
from namespace_seeds import B, namespace_id
from route_check import Case, HeaderlessCaller, check, ids_and_cases

V1 = '/floware/v1'

PEOPLE = Case(exempt='Users, groups and roles are for the whole deployment')
ACCESS = Case(exempt='Roles and what they give access to are for the whole deployment')
SIGN_IN = Case(exempt='Signing in happens before there is a namespace')
METHODS = Case(exempt='Ways to sign in are for the whole deployment')
KEYS = Case(exempt='Keys and rules for calling floware are for the whole deployment')
EVENTS = Case(exempt='Usage of the console, by user')
BUILT_IN = Case(exempt='A fixed list: the tools in our code')
NAMESPACES = Case(exempt='An admin manages all namespaces, whichever is chosen')

CASES = {
    f'GET {V1}/namespaces': Case(
        exempt='What to choose from. Everyone may see the names',
        may_show=(B, namespace_id(B)),
    ),
    f'POST {V1}/namespaces': NAMESPACES,
    f'PATCH {V1}/namespaces/{{name}}': NAMESPACES,
    f'DELETE {V1}/namespaces/{{name}}': NAMESPACES,
    f'GET {V1}/namespaces/{{name}}/resources': Case(
        {'name': 'any'}, exempt=NAMESPACES.exempt
    ),
    f'POST {V1}/namespaces/{{name}}/resources': NAMESPACES,
    f'POST {V1}/namespaces/{{name}}/copy': NAMESPACES,
    f'GET {V1}/access/resources': ACCESS,
    f'POST {V1}/access/resources': ACCESS,
    f'PATCH {V1}/access/resources/{{resource_id}}': ACCESS,
    f'DELETE {V1}/access/resources/{{resource_id}}': ACCESS,
    f'GET {V1}/access/roles': ACCESS,
    f'POST {V1}/access/roles': ACCESS,
    f'PATCH {V1}/access/roles/{{role_id}}': ACCESS,
    f'DELETE {V1}/access/roles/{{role_id}}': ACCESS,
    f'GET {V1}/groups': PEOPLE,
    f'POST {V1}/groups': PEOPLE,
    f'GET {V1}/groups/{{group_id}}': Case({'group_id': 'any'}, exempt=PEOPLE.exempt),
    f'PATCH {V1}/groups/{{group_id}}': PEOPLE,
    f'DELETE {V1}/groups/{{group_id}}': PEOPLE,
    f'POST {V1}/groups/{{group_id}}/members': PEOPLE,
    f'DELETE {V1}/groups/{{group_id}}/members': PEOPLE,
    f'GET {V1}/users': PEOPLE,
    f'POST {V1}/users': PEOPLE,
    f'PATCH {V1}/users': PEOPLE,
    f'DELETE {V1}/users': PEOPLE,
    f'GET {V1}/users/{{user_id}}': Case({'user_id': 'any'}, exempt=PEOPLE.exempt),
    f'GET {V1}/users/{{user_id}}/groups': Case(
        {'user_id': 'any'}, exempt=PEOPLE.exempt
    ),
    f'PATCH {V1}/users/{{user_id}}/unblock': PEOPLE,
    f'GET {V1}/whoami': PEOPLE,
    f'POST {V1}/authenticate': SIGN_IN,
    f'POST {V1}/logout': SIGN_IN,
    f'POST {V1}/plugin-auth/authenticate': SIGN_IN,
    f'POST {V1}/plugin-auth/oauth/init': SIGN_IN,
    f'GET {V1}/oauth/adfs/callback': SIGN_IN,
    f'GET {V1}/oauth/google/callback': SIGN_IN,
    f'GET {V1}/oauth/microsoft/callback': SIGN_IN,
    f'POST {V1}/user/send-reset-password-email': SIGN_IN,
    f'POST {V1}/user/reset-password': SIGN_IN,
    f'GET {V1}/authenticators': METHODS,
    f'POST {V1}/authenticators': METHODS,
    f'GET {V1}/authenticators/{{auth_id}}': Case(
        {'auth_id': 'any'}, exempt=METHODS.exempt
    ),
    f'PUT {V1}/authenticators/{{auth_id}}': METHODS,
    f'DELETE {V1}/authenticators/{{auth_id}}': METHODS,
    f'POST {V1}/authenticators/{{auth_id}}/enable': METHODS,
    f'POST {V1}/authenticators/{{auth_id}}/disable': METHODS,
    f'GET {V1}/developer/secrets': KEYS,
    f'POST {V1}/developer/secrets': KEYS,
    f'DELETE {V1}/developer/secrets/{{client_key}}': KEYS,
    f'GET {V1}/developer/payload-encryption': KEYS,
    f'PUT {V1}/developer/payload-encryption': KEYS,
    f'GET {V1}/product-analysis': EVENTS,
    f'POST {V1}/product-analysis': EVENTS,
    f'GET {V1}/product-analysis/stats/login': EVENTS,
    f'GET {V1}/product-analysis/stats/login/summary': EVENTS,
    f'GET {V1}/superset/authenticate': Case(
        exempt='A sign-in for Superset, which has its own access rules'
    ),
    f'PUT {V1}/settings/config/app-icon': Case(
        exempt='The look of the console is for the whole deployment'
    ),
    f'GET {V1}/health': Case(exempt='Says that floware is up'),
    f'GET {V1}/tools/': BUILT_IN,
    f'GET {V1}/tools/names': BUILT_IN,
    f'GET {V1}/tools/by-name/{{tool_name}}': Case(
        {'tool_name': 'any'}, exempt=BUILT_IN.exempt
    ),
    f'POST {V1}/tools/validate': BUILT_IN,
    f'POST {V1}/image/analyse': Case(
        exempt='Passes the request, header included, on to a route of an API service'
    ),
    f'GET {V1}/email-connections/oauth/callback': Case(
        exempt='Where Google returns to. All it uses comes from the stored state'
    ),
}


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_as_apple(route, case, world, database):
    await check(world, route, case, database)


@pytest.mark.parametrize('route, case', ids_and_cases(CASES))
async def test_without_a_header(route, case, world, database, apple_is_the_default):
    await check(world, route, case, database, HeaderlessCaller)
