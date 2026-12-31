"""Nothing is left out: every route, and everything a route can name."""

import json
import re
from pathlib import Path

import test_routes_agents
import test_routes_data
import test_routes_shared
import test_routes_voice
from fastapi import FastAPI

SNAPSHOT = Path(__file__).parents[2] / 'authz_snapshot.json'
AREAS = (test_routes_agents, test_routes_data, test_routes_shared, test_routes_voice)
CASES = {route: case for area in AREAS for route, case in area.CASES.items()}

# A field with such a name may be about something that already exists.
MAY_BE_A_REFERENCE = re.compile(
    r'(_ids?|_urls?|_names?|_numbers?|_paths?)$'
    r'|^(id|names?|namespace|paths?|key|prefix|url|yaml_content|config|payload)$'
)
# Why these are not, or where else they are tested. By field name.
NOT_A_REFERENCE = {
    'base_url': "The address of the caller's own model",
    'created_by': 'A user, who is for the whole deployment',
    'display_name': 'What something new, or renamed, is called',
    'failure_redirect_url': 'A page of the console, checked against its address',
    'sender_display_name': 'Free text',
    'signed_url': 'Yes or no',
    'success_redirect_url': 'A page of the console, checked against its address',
    'status_callback_url': 'Where Twilio reports to',
    'from_number': "Must be one of the agent's own",
    'to_number': 'Who to call',
    'inbound_numbers': 'Unique for everyone: test_inbound_number_namespace.py',
    # Two namespaces that share an account share its numbers.
    'outbound_numbers': "Decided by the telephone account of the agent's config",
    'model_call_path': "A path at the provider of the caller's own model",
    'name': 'What something new, or renamed, is called',
    'page_number': 'A number',
    'path': "In the caller's own datasource. Downloads and deletes test `<file>`",
    'paths': "In the caller's own datasource",
    'prefix': "In the caller's own datasource",
    'resource_id': "A table in the caller's own datasource",
    'tts_voice_ids': 'Voices of the provider',
    'user_id': 'A user, who is for the whole deployment',
    'version': 'A number, of the agent or workflow in the same path',
    # Code can set any header, so its author is trusted.
    'yaml_content': "A function's code. Its helpers send the run's namespace",
    # Fields that hold more fields, which have entries of their own.
    'config': 'Settings of something new. A bucket: test_indirect_paths.py',
    'payload': 'Filled in by the cases of scheduled jobs; free for API services',
}
# Fields that name something on one route and not on another.
NOT_THERE = {
    f'{test_routes_data.SETTINGS} key': 'What something new is called',
    f'{test_routes_data.TABLES}/insert table_name': "In the caller's own datasource",
    f'{test_routes_data.TABLES}/update table_name': "In the caller's own datasource",
}


def cases_of(route):
    cases = CASES[route]
    return cases if isinstance(cases, list) else [cases]


def test_every_route_has_a_case():
    """A new route fails this. Add it to the ``test_routes_*`` file it belongs in."""
    routes = {
        f'{method} {route["path"]}'
        for route in json.loads(SNAPSHOT.read_text())['routes']
        for method in route['methods']
    }

    assert sorted(routes - CASES.keys()) == []
    # Calls to a customer's API service are made from its definition.
    assert [route for route in CASES.keys() - routes if '/apis/' not in route] == []
    assert sum(len(area.CASES) for area in AREAS) == len(CASES)


def body_fields(schema, schemas, inside=()):
    """Every field name in a request body, at any depth."""
    if name := schema.get('$ref', '').rpartition('/')[2]:
        if name not in inside:
            yield from body_fields(schemas[name], schemas, (*inside, name))
        return
    parts = [
        each for key in ('anyOf', 'allOf', 'oneOf') for each in schema.get(key, ())
    ]
    if 'items' in schema:
        parts.append(schema['items'])
    for part in parts:
        yield from body_fields(part, schemas, inside)
    for name, field in schema.get('properties', {}).items():
        yield name
        yield from body_fields(field, schemas, inside)


def values_of(value, name):
    """Everything given for a field in the parts of a case."""
    if isinstance(value, dict):
        for key, each in value.items():
            if key == name:
                yield each
            yield from values_of(each, name)
    elif isinstance(value, (list, tuple)):
        for each in value:
            yield from values_of(each, name)


def test_everything_a_route_can_name_is_tried(floware):
    """A new id in a path, query or body fails this. Use ``<kind>`` for it in a case
    of the route, or say above why it names nothing of a namespace."""
    app = FastAPI()
    app.router.routes[:] = floware.routes
    api = app.openapi()
    routes = {route.replace(':path}', '}'): route for route in CASES}

    untried = []
    for path, methods in api['paths'].items():
        for method, about in methods.items():
            route = routes[f'{method.upper()} {path}']
            cases = cases_of(route)
            if cases[0].exempt:
                continue
            fields = {each['name']: each['in'] for each in about.get('parameters', ())}
            for body in about.get('requestBody', {}).get('content', {}).values():
                for name in body_fields(body['schema'], api['components']['schemas']):
                    fields.setdefault(name, 'body')
            for name, place in fields.items():
                if place != 'path' and not MAY_BE_A_REFERENCE.search(name):
                    continue
                if name in NOT_A_REFERENCE or f'{path} {name}' in NOT_THERE:
                    continue
                tried = [
                    value
                    for case in cases
                    for value in values_of([case.path, case.params, case.json], name)
                ]
                if '<' not in json.dumps(tried):
                    untried.append(f'{route}: {name} in the {place}')
    assert not untried, '\n'.join(untried)
