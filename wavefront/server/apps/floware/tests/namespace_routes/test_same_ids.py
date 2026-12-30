"""The same ids and names in both namespaces: everyone gets their own.

Apple's and zebra's things differ in what they hold, and have the same ids, and the
same names where a name leads to them. One has the originals and the other copies.
Zebra calls first, so what is cached by an id alone is zebra's.
"""

from dataclasses import replace
from uuid import UUID

import pytest
from db_repo_module.models.namespace import Namespace
from db_repo_module.ownership import COPYABLE
from namespace_seeds import A, B, documents, name_of, namespace_id, rows, seed
from route_check import (
    HEADER,
    ME,
    Caller,
    Case,
    fill,
    ids_and_cases,
    of_apple,
    shows,
    works,
)
from sqlalchemy import insert
from test_every_route import CASES, cases_of
from test_moving import ALL, C, named

# What can be copied, as the seeds call it.
KINDS = (
    'agent',
    'workflow',
    'configuration',
    'chatbot',
    'datasource',
    'file_datasource',
    'kb',
    'image_kb',
    'llm',
    'tts',
    'stt',
    'telephony',
    'voice_agent',
    'other_voice_agent',
    'tool',
    'spare_tool',
    'function',
    'secret',
    'spare_secret',
    'oauth_app',
)
# An API service's id, and the names that lead to a thing without its namespace.
NAMES = (
    '{ns}-orders',
    '{ns}-function',
    '{ns}-image-kb',
    '{ns}-kb',
    '{ns}-oauth',
    '{ns}-sales',
    '{ns}-settings',
    '{ns}_spare_tool',
    '{ns}_tool',
    '{NS}_SECRET',
    '{NS}_SPARE',
)
# How paths that hold an id start. A copy's are in a folder of its namespace.
PATHS = (
    'api_services/',
    'dynamic_query/v2/',
    'voice_agents/',
    *(f'kb_{name_of(kind, "team")}' for kind in ('kb', 'image_kb')),
)
# Which mode, and who has the originals.
SETTINGS = {
    'enforce, a copy': ('enforce', B),
    'report, a copy': ('report', B),
    'off, a copy': ('off', B),
    'off, the original': ('off', A),
}


def common(value, ns, originals):
    """``value`` of ``ns``, with the ids and names that both have in common."""
    if isinstance(value, bytes):
        # Pictures are not text, but have nothing to replace either.
        return common(value.decode('latin-1'), ns, originals).encode('latin-1')
    if isinstance(value, dict):
        return {key: common(each, ns, originals) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(common(each, ns, originals) for each in value)
    if not isinstance(value, str):
        return value
    # A function's file is not called by its id, because every copy has one.
    value = value.replace(f'{name_of("function", ns)}.yaml', f'code-of-{ns}.yaml')
    for kind in KINDS:
        old, new = (UUID(name_of(f'bare_{kind}', each)) for each in (ns, 'team'))
        value = value.replace(old.hex, new.hex).replace(str(old), str(new))
    for name in NAMES:
        old, new = (name.format(ns=each, NS=each.upper()) for each in (ns, 'team'))
        value = value.replace(old, new)
    if ns != originals:
        for path in PATHS:
            value = value.replace(path, f'namespaces/{namespace_id(ns)}/{path}')
    return value


def common_rows(ns, originals):
    for table, values in rows(ns):
        values = common(values, ns, originals)
        if table in COPYABLE:
            values['is_original'] = ns == originals
        if table == 'notification':
            values['data']['namespace_id'] = namespace_id(ns)
        yield table, values


class SameIds(Caller):
    """Calls with the common ids. Who calls is only said by the header."""

    def __init__(self, *args, originals):
        super().__init__(*args)
        self.originals = originals

    def filled(self, value, whose):
        return common(super().filled(value, whose), whose[''], self.originals)

    def by(self, ns):
        return self.call(ns, {'': ns, ME: ns})


def of_zebra(state):
    """Zebra's rows and files, by what is in them: the ids are apple's too."""
    found, files, _ = state
    return (
        {(table, row) for table, row in found if shows(row) and not of_apple(row)},
        {file: body for file, body in files.items() if shows((file, body))},
    )


# A query's id alone means every datasource's query with that id, as always.
ONLY_A_QUERY = {'query_id': '<query>'}


def names_a_copy(case):
    """Whether it is told apart without enforcement, when a list has everything of
    everyone."""
    if case.params == ONLY_A_QUERY:
        return False
    parts = (case.path, case.params, case.json, case.content, case.data)
    filled = fill(parts, {'': A, ME: A})
    return common(filled, A, A) != filled


def settings_and_cases():
    for name, setting in SETTINGS.items():
        for each in ids_and_cases(CASES):
            route, case = each.values
            is_told_apart = setting[0] == 'enforce' or names_a_copy(case)
            if is_told_apart and not case.exempt:
                yield pytest.param(setting, route, case, id=f'{name}: {each.id}')


@pytest.fixture(scope='session')
def templates(make_template):
    """One for each who can have the originals."""
    return {
        ns: make_template(
            f'same_ids_{ns}',
            lambda connection, ns=ns: seed(
                connection, lambda each: common_rows(each, ns)
            ),
        )
        for ns in (A, B)
    }


@pytest.fixture(params=SETTINGS.values(), ids=SETTINGS)
def setting(request):
    return request.param


@pytest.fixture
def mode(setting):
    return setting[0]


@pytest.fixture
def originals(setting):
    return setting[1]


@pytest.fixture
def seeded_database(templates, originals):
    return templates[originals]


@pytest.fixture
def files(originals):
    return {
        (bucket, common(path, ns, originals)): common(body, ns, originals)
        for ns in (A, B)
        for (bucket, path), body in documents(ns).items()
    }


def changes(route, deleted):
    """The cases that change what a DELETE route deletes."""
    for method in ('PUT', 'PATCH'):
        change = route.replace('DELETE', method)
        if change in CASES:
            for case in cases_of(change):
                yield change, replace(case, path=deleted.path)


@pytest.mark.parametrize(
    'setting, route, case', settings_and_cases(), indirect=['setting']
)
async def test_everyone_gets_their_own(world, database, originals, route, case):
    def caller(route, case):
        return SameIds(world, route, case, database, originals=originals)

    call = caller(route, case)
    is_delete = call.method == 'DELETE'
    if not is_delete and not case.alone:
        first = await call.by(B)
        assert works(case, first), f'Zebra: {first.status_code} {first.text[:1000]}'
    before = await call.state()

    answer = await call.by(A)

    after = await call.state()
    about = f'{answer.status_code} {answer.text[:1000]}'
    called = after[2][len(before[2]) :]
    assert works(case, answer), about
    assert not shows(answer.text), f'Shows {shows(answer.text)}: {about}'
    assert not shows(called), f'Called with something of zebra: {called}'
    assert of_zebra(before) == of_zebra(after), f'Something of zebra changed. {about}'
    if call.method == 'GET' and not case.says_nothing:
        # An original's path has no folder that would say whose it is.
        paths = [path for path in PATHS if originals == A and path in answer.text]
        own = paths or shows(answer.text, A)
        assert own, f'Nothing of its own in the answer: {about}'
    if not is_delete or case.status:
        return

    # It is gone, and what is left with its id is not apple's to delete or change.
    for each in (call, *(caller(*change) for change in changes(route, case))):
        again = await each.by(A)
        about = f'{each.method} afterwards: {again.status_code} {again.text[:1000]}'
        # Some answer as if there had been something to delete.
        assert again.status_code < 500, about
        assert of_zebra(await call.state()) == of_zebra(before), about
    last = await call.by(B)
    assert works(case, last), f'Zebra: {last.status_code} {last.text[:1000]}'


def in_report():
    for each in settings_and_cases():
        setting, route, case = each.values
        # Also lists the agents that a call can switch to, and `enforce` shortens that.
        is_a_list = route == 'POST /floware/v1/voice-agents/{agent_id}/rooms'
        if setting[0] == 'report' and not is_a_list:
            yield pytest.param(setting, route, case, id=each.id)


@pytest.mark.parametrize('setting, route, case', in_report(), indirect=['setting'])
async def test_report_does_not_log_ones_own(
    world, database, originals, caplog, route, case
):
    """`enforce` refuses none of these. That zebra has the same id is no reason to
    say it would. Without a call by zebra first, so nothing comes from the cache."""
    call = SameIds(world, route, case, database, originals=originals)
    answer = await call.by(A)

    assert works(case, answer), f'{answer.status_code} {answer.text[:1000]}'
    assert 'namespace_would_refuse' not in caplog.text
    assert 'namespace_check_failed' not in caplog.text


@pytest.mark.parametrize('table', sorted(COPYABLE))
def test_what_can_be_copied_has_the_same_ids(table):
    """Or the test above would prove nothing about it."""
    apples, zebras = (
        {values['id'] for each, values in common_rows(ns, B) if each == table}
        for ns in (A, B)
    )
    assert apples == zebras != set()


@pytest.mark.parametrize(
    'setting', [SETTINGS['off, a copy']], indirect=True, ids=['copies']
)
async def test_copies_move_without_the_originals(world, database, originals):
    async with database.begin() as connection:
        await connection.execute(insert(Namespace).values(id=namespace_id(C), name=C))

    def mine(value):
        return common(value, A, originals)

    things = [(kind, common(id, A, A)) for kind, id in named(ALL)]
    a_file = mine(name_of('url_of_document', A)).split('/', 3)[3]
    caller = SameIds(world, 'GET /', Case(), database, originals=originals)
    before = of_zebra(await caller.state())
    # As left behind by an earlier stay in either namespace
    definition = f'api_services/{common(name_of("api_service", A), A, A)}.yaml'
    definitions = [f'namespaces/{namespace_id(ns)}/{definition}' for ns in (A, C)]
    world.cache.values.update(dict.fromkeys(definitions, 'old'))

    response = await world.client.post(
        f'/floware/v1/namespaces/{C}/resources',
        json={
            'items': [{'kind': k, 'id': id, 'namespace': A} for k, id in things],
            'dry_run': False,
        },
    )

    assert response.status_code == 200, response.text
    moved = response.json()['data']['data']['moved']
    assert {(thing['kind'], thing['id']) for thing in moved} == set(things)
    assert {thing['namespace'] for thing in moved} == {A}
    assert 'old' not in [world.cache.values.get(key) for key in definitions]
    assert of_zebra(await caller.state()) == before
    # What is under a copy's folder is under that of the namespace it is in now.
    now_in = {
        path.replace(namespace_id(A), namespace_id(C)): body
        for (_, path), body in world.files.items()
        if path.startswith(f'namespaces/{namespace_id(A)}/')
    }
    assert a_file.replace(namespace_id(A), namespace_id(C)) in now_in
    assert now_in.items() <= {p: body for (_, p), body in world.files.items()}.items()
    for path in (
        f'api-services/{common(name_of("api_service", A), A, A)}',
        f'voice-agents/{common(name_of("voice_agent", A), A, A)}',
        f'knowledge-bases/{common(name_of("kb", A), A, A)}/documents',
    ):
        for ns, shown, hidden in ((C, A, B), (B, B, A)):
            answer = await world.client.get(f'/floware/v1/{path}', headers={HEADER: ns})
            assert answer.is_success, answer.text
            assert shows(answer.text, shown) and not shows(answer.text, hidden)


SERVICE = """
service:
  id: shipping
  base_url: https://{ns}.example
  auth:
    id: login
    type: bearer
    token: none
  apis:
    - id: list
      path: /list
      backend_path: /{ns}/list
      method: GET
"""


@pytest.mark.parametrize(
    'setting', [SETTINGS['enforce, a copy']], indirect=True, ids=['enforce']
)
async def test_an_id_that_another_namespace_has(world):
    """The one thing whose id is chosen by who makes it. Without enforcement what is
    new goes to `default`, where every id is used once."""
    services = '/floware/v1/api-services'

    async def call(method, path, ns, **values):
        return await world.client.request(
            method, services + path, headers={HEADER: ns}, **values
        )

    async def text_of(ns):
        response = await call('GET', '/shipping', ns)
        assert response.is_success, response.text
        return response.text

    async def make(ns):
        return await call('POST', '', ns, content=SERVICE.format(ns=ns))

    assert (await make(B)).is_success
    assert shows(await text_of(B), B)

    made = await make(A)

    assert made.is_success, made.text
    assert not shows(await text_of(A), B)
    assert not shows(await text_of(B), A)
    assert (await make(A)).status_code in (400, 409)
    assert (await call('DELETE', '/shipping', A)).is_success
    assert (await call('DELETE', '/shipping', A)).status_code == 404
    assert shows(await text_of(B), B)
