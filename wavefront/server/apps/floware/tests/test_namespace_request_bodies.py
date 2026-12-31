"""A resource's namespace cannot be set by adding it to a request.

Everyone signed in may create and edit resources, so a route that let the field
through would let them move resources between namespaces.
"""

import json
import os
import subprocess
import sys

from flo_testing.authz import SERVICE_IMPORT_ENV

# These choose where to create something, and always did.
MAY_NAME_A_NAMESPACE = {
    'post /floware/v1/chatbots',
    'post /floware/v1/configurations',
}

# In a subprocess: importing the routes builds the DI container.
PRINT_OPENAPI = """
import json
from floware.router.catalog import build_app
print(json.dumps(build_app().openapi()))
"""


def body_schemas(operation, schemas):
    for content in operation.get('requestBody', {}).get('content', {}).values():
        schema = content.get('schema', {})
        for option in [schema, *schema.get('anyOf', []), *schema.get('allOf', [])]:
            if '$ref' in option:
                option = schemas[option['$ref'].rsplit('/', 1)[-1]]
            yield option


def test_only_these_bodies_take_a_namespace():
    result = subprocess.run(
        [sys.executable, '-c', PRINT_OPENAPI],
        capture_output=True,
        text=True,
        env={**SERVICE_IMPORT_ENV, **os.environ},
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    # Logging may come first.
    api = json.loads(result.stdout.splitlines()[-1])
    schemas = api['components']['schemas']

    taking, unchecked = set(), set()
    for path, operations in api['paths'].items():
        for method, operation in operations.items():
            for schema in body_schemas(operation, schemas):
                if {'namespace', 'namespace_id'} & schema.get('properties', {}).keys():
                    taking.add(f'{method} {path}')
                # Anything goes, so a namespace would too.
                if schema.get('additionalProperties') is True:
                    unchecked.add(f'{method} {path}')

    assert taking == MAY_NAME_A_NAMESPACE
    assert unchecked == set()
