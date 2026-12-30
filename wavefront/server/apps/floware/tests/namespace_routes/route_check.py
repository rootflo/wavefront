"""How a route is checked: apple calls it about zebra's things.

A string in a ``Case`` names things as ``<kind>``, for example ``<agent>``: apple's
unless the check puts zebra's there, or one that does not exist.
"""

import itertools
import json
import re
from dataclasses import dataclass, field

import pytest
from namespace_app import SERVICE, USER, settle
from namespace_seeds import A, B, NOBODY, USER_ID, ids_of, name_of, namespace_id
from sqlalchemy import text

HEADER = 'X-Flo-Namespace'
THING = re.compile(r'<(\w+)>')
# The caller's own namespace, whatever is swapped.
ME = 'me'
# A name that was not used before. Some names are unique in the deployment.
NEW = ('new', 'NEW')
# Differs from one call to the next: new ids, times and durations.
GENERATED = re.compile(
    r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'
    r'|\d{4}-\d\d-\d\d[T ][\d:.]+'
    r'|\d+\.\d+(e-\d+)?'
)
UNUSED = (f'new{number}x' for number in itertools.count())


@dataclass
class Case:
    """One call to a route, and what it may answer."""

    path: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    json: object = None
    content: str | None = None
    data: dict | None = None
    files: object = None
    # What a call about one's own things answers, when not 2xx, and why.
    status: int | None = None
    why: str = ''
    # Kinds that only filter or are only offered: an unknown one is ignored.
    ignored: tuple = ()
    # How naming something that does not exist is refused, when not with a 4xx.
    refused: int | None = None
    # Called by another service of ours, which gets more than a user.
    by_service: bool = False
    # What of zebra's an exempt answer may hold: names that everyone may see.
    may_show: tuple = ()
    # Why zebra's call can't come before apple's.
    alone: str = ''
    # Why the answer to a GET does not show whose things were used.
    says_nothing: str = ''
    # Why there is nothing of a namespace here to name or to show.
    exempt: str = ''

    def things(self):
        """The kinds this call names, in the order written."""
        found = THING.findall(
            json.dumps([self.path, self.params, self.json, self.content, self.data])
            + str(self.files)
        )
        return [kind for kind in dict.fromkeys(found) if kind not in (ME, *NEW)]


def ids_and_cases(cases):
    """For parametrize: a route may have more than one case."""
    for route, each in cases.items():
        for number, case in enumerate(each if isinstance(each, list) else [each]):
            yield pytest.param(route, case, id=f'{route} {number}' if number else route)


def fill(value, whose):
    """``value`` with every ``<kind>`` replaced; ``whose`` maps kind to namespace."""
    if isinstance(value, str):

        def named(match):
            ns = whose.get(match[1], whose[''])
            if match[1] in NEW:
                name = next(UNUSED)
                return name.upper() if match[1].isupper() else name
            return ns if match[1] == ME else name_of(match[1], ns)

        return THING.sub(named, value)
    if isinstance(value, bytes):
        return value
    if isinstance(value, dict):
        return {fill(k, whose): fill(v, whose) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(fill(each, whose) for each in value)
    return value


class Caller:
    def __init__(self, world, route, case, database):
        self.world, self.case, self.database = world, case, database
        self.method, self.template = route.split(' ', 1)
        world.who.principal = SERVICE if case.by_service else USER

    def filled(self, value, whose):
        return fill(value, whose)

    async def call(self, caller, whose):
        case, filled = self.case, self.filled
        path = self.template
        for name, value in filled(case.path, whose).items():
            path = re.sub(r'\{' + name + r'(:path)?\}', value, path)
        assert '{' not in path, f'No value for a part of {path}'
        response = await self.world.client.request(
            self.method,
            path,
            headers={HEADER: caller} if caller else {},
            params=filled(case.params, whose),
            json=filled(case.json, whose),
            content=filled(case.content, whose),
            data=filled(case.data, whose),
            files=filled(case.files, whose),
        )
        await settle()
        # A user may export every five seconds.
        self.world.cache.remove(f'dynamic_query_export_rate:{USER_ID}')
        return response

    async def state(self):
        """Every row, every file and every call that left the app."""
        async with self.database.connect() as connection:
            tables = (
                await connection.scalars(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            ).all()
            each = ' UNION ALL '.join(
                f"SELECT '{table}' AS t, row_to_json(one)::text AS r "
                f'FROM "{table}" AS one'
                for table in tables
            )
            rows = {(t, r) for t, r in await connection.execute(text(each))}
        return rows, dict(self.world.files), list(self.world.outside.calls)


class HeaderlessCaller(Caller):
    """Apple's calls name no namespace. Needs the ``apple_is_the_default`` fixture.

    No header must not mean everything. An address can name another namespace, so
    apple may use only its own. Zebra's calls are made as before.
    """

    async def call(self, caller, whose):
        self.world.admin.all_namespaces = caller != A
        self.world.admin.only = {namespace_id(A)} if caller == A else None
        return await super().call(None if caller == A else caller, whose)


OF = {ns: ids_of(ns) for ns in (A, B)}


def shows(value, ns=B):
    """What in a text gives something of a namespace away."""
    value = str(value).lower()
    return sorted(each for each in OF[ns] if each.lower() in value)


def of_apple(row):
    row = json.loads(row)
    if 'namespace' in row:
        return row['namespace'] == namespace_id(A)
    # Of the feed: whose the datasource is.
    return bool(shows(row.get('data'), A))


def of_zebra(state):
    """Zebra's rows and files. Apple's own may hold a name that apple typed."""
    rows, files, _ = state
    return (
        {(table, row) for table, row in rows if shows(row) and not of_apple(row)},
        {
            file: body
            for file, body in files.items()
            if shows(file) and A not in file[0]
        },
    )


def comparable(text, whose):
    """A text without what differs on purpose: the ids that were asked for."""
    for kind, ns in whose.items():
        if ns != A:
            text = text.replace(name_of(kind, ns), f'<{kind}>')
            # An answer may spell an id its own way.
            if kind.startswith('bare_'):
                text = text.replace(name_of(kind[5:], ns), f'<{kind}>')
    return text


def swaps(things):
    """Which of the things in a call to put zebra's in the place of."""
    each = [(thing,) for thing in things]
    return [*each, tuple(things)] if len(things) > 1 else each


def with_things_of(ns, swapped):
    return {'': A, ME: A} | dict.fromkeys(swapped, ns)


async def check_refused(caller):
    """Zebra's things look like things that do not exist, and nothing happens."""
    case = caller.case
    for swapped in swaps(case.things()):
        nobodys = with_things_of(NOBODY, swapped)
        zebras = with_things_of(B, swapped)
        start = await caller.state()
        missing = await caller.call(A, nobodys)
        before = await caller.state()
        refused = await caller.call(A, zebras)
        after = await caller.state()

        about = (
            f'{" and ".join(swapped)} of zebra: '
            f'{refused.status_code} {refused.text[:700]}\n'
            f'That do not exist: {missing.status_code} {missing.text[:700]}'
        )
        answer = comparable(refused.text, zebras)
        if set(swapped) <= set(case.ignored):
            assert refused.status_code == missing.status_code, about
            assert missing.is_success, about
            assert GENERATED.sub('*', answer) == GENERATED.sub(
                '*', comparable(missing.text, nobodys)
            ), about
            called = after[2][len(before[2]) :]
            usual = before[2][len(start[2]) :]
            # With zebra's id still in it: what is ignored is not passed on.
            assert not shows([answer, called]), f'Shows it, or called {called}. {about}'
            assert len(called) == len(usual), f'Calls {called}. {about}'
            assert of_zebra(before) == of_zebra(after), f'Zebra changed. {about}'
            continue
        if case.refused:
            assert case.why, 'Say in the case how it refuses'
            assert refused.status_code == case.refused, about
        else:
            assert 400 <= refused.status_code < 500, f'Not refused. {about}'
        assert refused.status_code == missing.status_code, about
        assert answer == comparable(missing.text, nobodys), about
        assert not shows(answer), about
        assert before[0] == after[0], f'Rows changed. {about}'
        assert before[1] == after[1], f'Files changed. {about}'
        assert before[2] == after[2], f'Something was called. {about}'


def works(case, response):
    if case.status:
        assert case.why, 'Say in the case why its own call does not succeed'
        return response.status_code == case.status
    return 200 <= response.status_code < 300


def not_apples(rows):
    """Rows that say they belong to another namespace."""
    own = namespace_id(A)
    of = ((table, json.loads(row).get('namespace', own)) for table, row in rows)
    return [each for each in of if each[1] != own]


NAMES = {namespace_id(ns): ns for ns in (A, B, 'default')}


def misnamed(value):
    """What in an answer has an id without the name, or an id as the name."""
    if isinstance(value, dict):
        id, name = value.get('namespace_id'), value.get('namespace')
        if (id and name != NAMES[id]) or (name in NAMES and name != 'default'):
            yield {'namespace_id': id, 'namespace': name}
        value = list(value.values())
    if isinstance(value, list):
        for each in value:
            yield from misnamed(each)


async def check_own(caller):
    """Apple's own call works, and touches and tells nothing of zebra's."""
    before = await caller.state()
    response = await caller.call(A, with_things_of(A, ()))
    after = await caller.state()

    about = f'{response.status_code} {response.text[:1000]}'
    assert works(caller.case, response), f'Own call failed: {about}'
    assert not shows(response.text), f'Shows {shows(response.text)}: {about}'
    if 'json' in response.headers.get('content-type', ''):
        assert not list(misnamed(response.json())), about
    assert of_zebra(before) == of_zebra(after), 'Something of zebra changed'
    assert not not_apples(after[0] - before[0]), not_apples(after[0] - before[0])
    called = after[2][len(before[2]) :]
    assert not shows(called), f'Called with something of zebra: {called}'
    if caller.method == 'GET' and not caller.case.says_nothing:
        assert shows(response.text, A), f'Nothing of its own in the answer: {about}'


async def check_zebras_own(caller):
    """Zebra's things are there: without this, being refused proves nothing."""
    response = await caller.call(B, {'': B, ME: B})
    about = f'{response.status_code} {response.text[:1000]}'
    assert works(caller.case, response), f'The same call by zebra failed: {about}'
    if caller.method == 'GET' and not caller.case.says_nothing:
        assert shows(response.text), f'Nothing to hide in the answer: {about}'


async def check(world, route, case, database, caller_type=Caller):
    caller = caller_type(world, route, case, database)
    if case.exempt:
        assert not case.things(), 'An exempt route has nothing to swap'
        if caller.method == 'GET':
            # Zebra first: what its call leaves in a cache must not show either.
            await caller.call(B, {'': B, ME: B})
            response = await caller.call(A, {'': A, ME: A})
            assert response.status_code < 500, response.text[:1000]
            shown = set(shows(response.text)) - set(case.may_show)
            assert not shown, f'Shows {shown}: {response.text[:1000]}'
        return
    if caller_type is HeaderlessCaller and case.by_service:
        # Our own services have to name one.
        refused = await caller.call(A, with_things_of(A, ()))
        assert refused.status_code == 400, refused.text[:1000]
        assert not shows(refused.text, A), refused.text[:1000]
        return
    await check_refused(caller)
    if caller.method == 'DELETE':
        # Zebra's own call last: it takes away what apple may not see.
        await check_own(caller)
        await check_zebras_own(caller)
        return
    if not case.alone:
        # In between, so that what it leaves in a cache is there.
        await check_zebras_own(caller)
        await check_refused(caller)
    await check_own(caller)
