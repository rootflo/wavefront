"""What is copied, and what a copy would break, from a hand-built deployment."""

import json

import pytest
import yaml
from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CHATBOT,
    CONFIGURATION,
    DATASOURCE,
    EMAIL_CONNECTION,
    FUNCTION,
    IMAGE_KNOWLEDGE_BASE,
    KNOWLEDGE_BASE,
    LLM_CONFIG,
    OAUTH_APP,
    SCHEDULED_JOB,
    SECRET,
    TOOL,
    TRIGGER,
    VOICE_AGENT,
    VOICE_TOOL,
    WORKFLOW,
    Unread,
    version_name,
)
from agents_module.utils.entity_references import (
    AGENT_YAML,
    FUNCTION_YAML,
    WORKFLOW_YAML,
    Document,
)
from db_repo_module.ownership import COPYABLE
from floware.namespace_audit.loader import COPYABLE_KINDS, ENTITIES, _find_uses
from floware.namespace_move.copy_check import NOT_COPYABLE, check_copy
from test_namespace_move_check import World

FORMATS = {AGENT: AGENT_YAML, WORKFLOW: WORKFLOW_YAML, FUNCTION: FUNCTION_YAML}


class CopyWorld(World):
    def write(self, entity, text, version=1, current=True):
        """A file of an agent, a workflow or a function, and what it uses."""
        name = 'definition'
        if entity.kind != FUNCTION:
            name = version_name(version)
            self.snapshot.live_versions.setdefault(entity, set()).add(version)
        else:
            current = None
        self.snapshot.texts[(entity, name)] = text
        self.snapshot.paths[(entity, name)] = f'{entity.id}.yaml'
        document = Document(entity, name, text, FORMATS[entity.kind], current)
        _find_uses([document], self.snapshot)

    def agent(self, name, namespace, *tools):
        entity = self.add(AGENT, name, namespace)
        self.write(entity, agent_with(*tools))
        return entity

    def workflow(self, name, namespace, *agents, functions=()):
        entity = self.add(WORKFLOW, name, namespace)
        self.write(entity, workflow_with(*agents, functions=functions))
        return entity

    def function(self, name, namespace, code='1'):
        entity = self.add(FUNCTION, name, namespace)
        self.write(entity, function_with(code))
        return entity

    def check(self, target, *entities, with_uses=False):
        """The problems a copy would have: what blocks it, and what it warns of."""
        items = [(e.kind, e.id, e.namespace) for e in entities]
        self.plan = check_copy(self.snapshot, items, target, with_uses)
        blockers = [finding['problem'] for finding in self.plan.blockers]
        warnings = [finding['problem'] for finding in self.plan.warnings]
        # Nothing may be printed that can't be sent as an answer.
        json.dumps([self.plan.blockers, self.plan.warnings, self.plan.rewritten])
        return blockers, warnings

    @property
    def copied(self):
        return {entity.name for entity in self.plan.moving}

    def new(self, entity, version=1):
        """The YAML of the copy, parsed."""
        of_version = '' if entity.kind == FUNCTION else f'/{version}'
        (write,) = [
            write
            for write in self.plan.writes
            if write.owner == entity and write.old_key.endswith(f'{of_version}.yaml')
        ]
        return yaml.safe_load(write.new_text)


def agent_with(*tools):
    return yaml.safe_dump({'agent': {'name': 'x', 'tools': [*tools]}})


def workflow_with(*agents, functions=()):
    return yaml.safe_dump(
        {
            'arium': {
                'agents': [{'name': name} for name in agents],
                'function_nodes': [*functions],
                'workflow': {'start': agents[0]} if agents else {},
            }
        }
    )


def function_with(code):
    return yaml.safe_dump({'function': {'name': 'x', 'code': code}})


def fetch(namespace, key):
    return {
        'name': 'fetch_configuration',
        'prefilled_params': {'namespace': namespace, 'key': key},
    }


@pytest.fixture
def world():
    return CopyWorld()


FINE = ([], [])
BLOCKED = (['would_break'], [])


# --- What is copied -----------------------------------------------------------


@pytest.mark.parametrize(
    'used_in, with_uses, expected, copied',
    [
        ('a', False, BLOCKED, {'bot'}),
        ('a', True, FINE, {'bot', 'model'}),
        # Not allowed today: a copy starts without it.
        ('default', False, BLOCKED, {'bot'}),
        ('default', True, FINE, {'bot', 'model'}),
        ('c', False, BLOCKED, {'bot'}),
        ('c', True, FINE, {'bot', 'model'}),
    ],
)
def test_with_and_without_what_it_uses(world, used_in, with_uses, expected, copied):
    bot = world.add(CHATBOT, 'bot', 'a')
    world.use(bot, world.add(LLM_CONFIG, 'model', used_in))
    world.add(LLM_CONFIG, 'unrelated', 'a')

    assert world.check('b', bot, with_uses=with_uses) == expected
    assert world.copied == copied


def test_what_uses_it_stays(world):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(world.add(CHATBOT, 'bot', 'a'), model)

    assert world.check('b', model, with_uses=True) == FINE
    assert world.copied == {'model'}


def test_all_the_way_down(world):
    """A workflow, its agent, what that calls, and what those use."""
    service = world.add(API_SERVICE, 'crm', 'a')
    object.__setattr__(service, 'id', 'crm')
    world.snapshot.copies[(API_SERVICE, 'crm')] = [service]
    world.refer(service, SECRET, 'key')
    world.add(SECRET, 'key', 'a')
    world.add(CONFIGURATION, 'limits', 'a')
    world.function('sum', 'a', "surfboard.configuration.get('a', 'limits')")
    world.agent('triage', 'a', 'sum', 'crm_lookup')
    flow = world.workflow('flow', 'a', 'a/triage')

    assert world.check('b', flow, with_uses=True) == FINE
    assert world.copied == {'flow', 'triage', 'sum', 'crm', 'key', 'limits'}
    assert world.check('b', flow)[0] == ['would_break']


def test_two_that_use_each_other(world):
    one = world.workflow('one', 'a')
    two = world.workflow('two', 'a')
    world.use(one, two)
    world.use(two, one)

    assert world.check('b', one, with_uses=True) == FINE
    assert world.copied == {'one', 'two'}


def test_what_the_target_has_is_not_copied(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(bot, model)
    world.copy(model, 'b')

    blockers, warnings = world.check('b', bot, with_uses=True)

    assert (blockers, warnings) == ([], ['uses_another_copy'])
    assert world.copied == {'bot'}


def test_what_the_target_has_by_that_name(world):
    """An agent's tool is found by its name, whatever its id."""
    world.function('sum', 'a')
    world.function('sum', 'b')
    agent = world.agent('triage', 'a', 'sum')

    assert world.check('b', agent, with_uses=True) == ([], ['uses_another_copy'])
    assert world.copied == {'triage'}


def test_another_function_with_that_name(world):
    """The name leads to the one in the target, but the id decides what runs."""
    function = world.function('sum', 'a')
    tool = {'name': 'sum', 'prefilled_params': {'message_processor_id': function.id}}
    agent = world.agent('triage', 'a', tool)
    assert world.check('b', agent, with_uses=True) == FINE
    assert world.copied == {'triage', 'sum'}

    world.function('sum', 'b')
    assert world.check('b', agent, with_uses=True)[0] == ['name_taken']
    assert world.check('b', agent)[0] == ['would_break']


def test_what_the_target_still_misses(world):
    """Its own agent is there without the model that it needs."""
    agent = world.agent('triage', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    flow = world.workflow('flow', 'a', 'a/triage')
    own = world.copy(agent, 'b')
    world.write(own, agent_with())
    world.use(own, model)

    # The workflow gets another agent, and that agent another model.
    warnings = ['uses_another_copy', 'uses_another_copy']
    assert world.check('b', flow, with_uses=True) == ([], warnings)
    assert world.copied == {'flow', 'model'}


def test_again_for_what_was_forgotten(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(bot, model)
    own = world.copy(bot, 'b')
    world.use(own, model)

    assert world.check('b', own)[0] == ['id_taken']
    assert world.check('b', own, with_uses=True) == FINE
    assert world.copied == {'model'}


def test_what_a_namespace_still_uses_from_default(world):
    """As after the upgrade, which leaves nearly everything there."""
    key = world.add(SECRET, 'key', 'default')
    crm = service(world, 'crm', 'default')
    world.refer(crm, SECRET, 'key')
    model = world.add(LLM_CONFIG, 'model', 'default')
    world.use(world.add(CHATBOT, 'stays', 'default'), model)
    agent = world.agent('triage', 'b', 'crm_lookup')
    world.use(agent, model)

    assert world.check('b', agent, with_uses=True) == FINE
    assert {*world.plan.moving} == {key, crm, model}


@pytest.mark.parametrize('namespace', ['a', 'default'])
def test_an_existing_workflow_goes_on_naming_the_one_elsewhere(world, namespace):
    world.agent('triage', namespace)
    flow = world.workflow('flow', 'b', f'{namespace}/triage')

    assert world.check('b', flow, with_uses=True) == ([], ['broken_already'])
    assert world.copied == set()


@pytest.mark.parametrize(
    'kind, id, namespace, problem',
    [
        (CHATBOT, 'nothing', None, 'not_found'),
        (EMAIL_CONNECTION, 'x', None, 'not_copyable'),
        ('spaceship', 'x', None, 'not_copyable'),
    ],
)
def test_what_cannot_be_asked_for(world, kind, id, namespace, problem):
    plan = check_copy(world.snapshot, [(kind, id, namespace)], 'b', False)
    assert [finding['problem'] for finding in plan.blockers] == [problem]


def test_which_one_is_copied(world):
    first = world.add(LLM_CONFIG, 'first', 'a')
    second = world.copy(first, 'c', name='second')
    deleted = world.add(LLM_CONFIG, 'deleted', 'a', deleted=True)

    def copied(*item):
        plan = check_copy(world.snapshot, [(LLM_CONFIG, *item)], 'b', False)
        return [entity.name for entity in plan.moving]

    assert copied(first.id) == ['first']
    assert copied(first.id, 'c') == ['second']
    assert copied(first.id, 'b') == []
    assert copied(deleted.id) == []
    # Both would have the same id.
    assert world.check('b', first, second)[0] == ['id_taken']
    # The same one twice is only one.
    assert world.check('b', first, first) == FINE


def test_where_to(world):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.snapshot.aliases = {'old-b': 'b', 'id-of-b': 'b', 'old-a': 'a'}

    assert world.check('nowhere', model)[0] == ['no_namespace']
    assert world.check('default', model) == FINE
    assert world.check('a', model)[0] == ['id_taken']
    for called in ('b', 'old-b', 'id-of-b'):
        assert world.check(called, model) == FINE
        assert world.plan.target == 'b'
    plan = check_copy(world.snapshot, [(LLM_CONFIG, model.id, 'old-a')], 'b', False)
    assert plan.moving == [model]


def test_every_kind_can_be_copied_or_says_why_not():
    assert len(COPYABLE_KINDS) == len(COPYABLE)
    everything = {kind for kind, *_ in ENTITIES}
    assert COPYABLE_KINDS.isdisjoint(NOT_COPYABLE)
    assert everything <= COPYABLE_KINDS | {*NOT_COPYABLE}


# --- One with its id or its name is there -------------------------------------


@pytest.mark.parametrize('deleted', [False, True])
def test_one_with_its_id_is_there(world, deleted):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.copy(model, 'b', deleted=deleted)

    expected = FINE if deleted else (['id_taken'], [])
    assert world.check('b', model) == expected


@pytest.mark.parametrize('kind', [*sorted(COPYABLE_KINDS)])
def test_names_that_are_only_unique_in_a_namespace(world, kind):
    one = world.add(kind, 'same', 'a')
    world.add(kind, 'same', 'b')
    blockers, _ = world.check('b', one)
    free = {LLM_CONFIG, 'tts_config', 'stt_config', 'telephony_config'}
    # An API service is its own id, and these may share a name.
    free |= {API_SERVICE, DATASOURCE, VOICE_AGENT}
    assert blockers == ([] if kind in free else ['name_taken'])


def test_two_copies_with_one_name(world):
    one = world.add(SECRET, 'key', 'a')
    two = world.add(SECRET, 'key', 'c')
    assert world.check('b', one, two)[0] == ['name_taken']


def test_a_deleted_tool_keeps_its_name(world):
    tool = world.add(VOICE_TOOL, 'look up', 'a')
    world.copy(tool, 'b', deleted=True)
    # Written over.
    assert world.check('b', tool)[0] == []

    world.add(VOICE_TOOL, 'look up', 'b', deleted=True)
    assert world.check('b', tool)[0] == ['name_taken']


def test_a_deleted_copy_hides_the_original(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(bot, model)
    world.copy(model, 'b', deleted=True)

    assert world.check('b', bot)[0] == ['would_break']
    assert world.check('b', bot, with_uses=True) == FINE
    assert world.copied == {'bot', 'model'}


# --- Names with a namespace in them -------------------------------------------


def test_the_copies_name_each_other(world):
    world.agent('triage', 'a')
    flow = world.workflow('flow', 'a', 'a/triage')
    flow_and_old_name = world.workflow('both', 'a', 'old-a/triage', 'a/triage')
    world.snapshot.aliases = {'old-a': 'a'}

    world.check('b', flow, with_uses=True)
    assert world.new(flow)['arium'] == {
        'agents': [{'name': 'b/triage'}],
        'function_nodes': [],
        'workflow': {'start': 'b/triage'},
    }
    assert world.plan.rewritten == [
        {
            'kind': WORKFLOW,
            'id': flow.id,
            'name': 'flow',
            'namespace': 'a',
            'versions': [1],
        }
    ]
    # Read with its old name, it still leads to the same agent.
    world.snapshot.uses.clear()
    world.snapshot.texts.clear()
    world.write(flow_and_old_name, workflow_with('old-a/triage', 'a/triage'))
    world.agent('spare', 'a')
    assert world.check('b', flow_and_old_name)[0] == ['would_break']


def test_an_agent_in_default(world):
    agent = world.agent('triage', 'default')
    flow = world.workflow('flow', 'a', 'default/triage')

    assert world.check('b', flow)[0] == ['would_break']
    assert world.check('b', flow, with_uses=True) == FINE
    assert world.copied == {'flow', 'triage'}
    assert world.new(flow)['arium']['workflow'] == {'start': 'b/triage'}

    world.write(world.copy(agent, 'b'), agent_with())
    assert world.check('b', flow, with_uses=True) == ([], ['uses_another_copy'])
    assert world.new(flow)['arium']['workflow'] == {'start': 'b/triage'}


def test_the_agent_of_the_same_name(world):
    """`a/triage` can only become `b/triage`, whoever made that."""
    world.agent('triage', 'a')
    world.agent('triage', 'b')
    flow = world.workflow('flow', 'a', 'a/triage')

    assert world.check('b', flow, with_uses=True) == ([], ['uses_another_copy'])
    assert world.copied == {'flow'}
    assert world.new(flow)['arium']['workflow'] == {'start': 'b/triage'}


def test_versions(world):
    agent = world.agent('triage', 'a')
    world.write(agent, agent_with('sum'), version=2, current=False)
    world.function('sum', 'a')
    flow = world.workflow('flow', 'a', 'a/triage')

    # Nothing asks for the old one, so what it uses is not copied for it.
    assert world.check('b', flow, with_uses=True) == ([], ['old_version_breaks'])
    assert world.copied == {'flow', 'triage'}

    pinning = world.workflow('pinning', 'a', 'a/triage@2')
    assert world.check('b', pinning, with_uses=True) == FINE
    assert world.copied == {'pinning', 'triage', 'sum'}
    assert world.new(pinning)['arium']['workflow'] == {'start': 'b/triage@2'}
    assert world.plan.versions[agent] == {1, 2}


def test_a_version_that_the_target_does_not_have(world):
    agent = world.agent('triage', 'a')
    world.write(agent, agent_with(), version=2, current=False)
    world.write(world.copy(agent, 'b'), agent_with())
    pinning = world.workflow('pinning', 'a', 'a/triage@2')

    assert world.check('b', pinning, with_uses=True)[0] == ['would_break']


@pytest.mark.parametrize('kind', [AGENT, WORKFLOW, FUNCTION])
def test_a_configuration_is_read_from_the_target(world, kind):
    world.add(CONFIGURATION, 'limits', 'a')
    call = fetch('a', 'limits')
    node = {'function_name': call.pop('name'), 'name': 'node', **call}
    reader = {
        AGENT: lambda: world.agent('x', 'a', fetch('a', 'limits')),
        WORKFLOW: lambda: world.workflow('x', 'a', functions=[node]),
        FUNCTION: lambda: world.function(
            'x', 'a', 'const k = "limits"\nsurfboard.configuration.get("a", k)'
        ),
    }[kind]()

    # Left out, it would quietly read the original's.
    assert world.check('b', reader)[0] == ['would_break']

    assert world.check('b', reader, with_uses=True) == FINE
    assert world.copied == {'x', 'limits'}
    new = world.new(reader)
    if kind == AGENT:
        assert new['agent']['tools'] == [fetch('b', 'limits')]
    elif kind == WORKFLOW:
        (node,) = new['arium']['function_nodes']
        assert node['prefilled_params'] == {'namespace': 'b', 'key': 'limits'}
    else:
        code = 'const k = "limits"\nsurfboard.configuration.get("b", k)'
        assert new['function']['code'] == code


@pytest.mark.parametrize(
    'code, expected, warned',
    [
        # Which one is only known later, but not whose.
        ("surfboard.configuration.get('a', key)", "get('b', key)", True),
        ("surfboard.configuration.get('default', key)", "get('b', key)", True),
        ("surfboard.configuration.get('nowhere', key)", "get('nowhere', key)", True),
        ("surfboard.configuration.get(ns, 'limits')", "get(ns, 'limits')", True),
        ("surfboard.configuration.get('b', 'own')", "get('b', 'own')", False),
    ],
)
def test_a_configuration_that_is_only_known_later(world, code, expected, warned):
    world.add(CONFIGURATION, 'own', 'b')
    function = world.function('x', 'a', code)

    warnings = ['filled_in_at_run_time'] if warned else []
    assert world.check('b', function) == ([], warnings)
    assert world.new(function)['function']['code'].endswith(expected)


@pytest.mark.parametrize(
    'code',
    [
        "const ns = 'a'\nsurfboard.configuration.get(ns, 'limits')",
        # A string that YAML has to escape is not found as it is written.
        "const ns = 'a';\tsurfboard.configuration.get(ns, 'limits')",
        # Whose is known, though not which one.
        "const ns = 'a'\nsurfboard.configuration.get(ns, key)",
        "const ns = 'old-a'\nsurfboard.configuration.get(ns, key)",
        "const ns = 'default'\nsurfboard.configuration.get(ns, key)",
        "const ns = 'a';\tsurfboard.configuration.get('a', key)",
    ],
)
def test_a_namespace_that_cannot_be_changed(world, code):
    world.snapshot.aliases['old-a'] = 'a'
    world.add(CONFIGURATION, 'limits', 'a')
    function = world.function('x', 'a', code)

    blockers, _ = world.check('b', function, with_uses=True)

    assert blockers == ['cannot_rewrite']
    (blocker,) = world.plan.blockers
    assert blocker['source']['name'] == 'x'
    assert blocker['locations'][0]['path'].startswith('function.code line')


@pytest.mark.parametrize('namespace', ['b', 'nowhere'])
def test_a_namespace_that_can_stay(world, namespace):
    code = f"const ns = '{namespace}'\nsurfboard.configuration.get(ns, key)"
    function = world.function('x', 'a', code)
    assert world.check('b', function) == ([], ['filled_in_at_run_time'])


def test_a_namespace_that_cannot_be_changed_in_an_old_version(world):
    """That nobody runs, unless they ask for it."""
    # An anchor with the same name, so it is not clear what to replace.
    call = '{name: fetch_configuration, prefilled_params: {namespace: &a a}}'
    agent = world.agent('x', 'a')
    world.write(agent, f'agent: {{tools: [{call}]}}', version=2, current=False)
    assert world.check('b', agent) == ([], ['filled_in_at_run_time'])

    other = world.add(AGENT, 'y', 'a')
    world.write(other, f'agent: {{tools: [{call}]}}')
    assert world.check('b', other) == (['cannot_rewrite'], [])


def test_an_agent_inside_a_workflow_as_yaml_in_yaml(world):
    world.add(CONFIGURATION, 'limits', 'a')
    flow = world.add(WORKFLOW, 'flow', 'a')
    inner = agent_with(fetch('a', 'limits'))
    world.write(
        flow,
        yaml.safe_dump({'arium': {'agents': [{'name': 'x', 'yaml_config': inner}]}}),
    )
    assert world.check('b', flow, with_uses=True)[0] == ['cannot_rewrite']


# --- What is reported ---------------------------------------------------------


@pytest.mark.parametrize('kind', [EMAIL_CONNECTION, IMAGE_KNOWLEDGE_BASE])
def test_what_it_needs_and_is_never_copied(world, kind):
    """A warning: with a blocker, it could never be copied."""
    agent = world.agent('triage', 'a')
    world.use(agent, world.add(kind, 'needed', 'a'))

    assert world.check('b', agent, with_uses=True) == ([], ['not_copied'])
    assert world.copied == {'triage'}


@pytest.mark.parametrize('kind', [TRIGGER, SCHEDULED_JOB])
def test_what_starts_it_is_not_copied(world, kind):
    agent = world.agent('triage', 'a')
    world.use(world.add(kind, 'every day', 'a'), agent)
    world.use(world.add(kind, 'of another', 'c'), world.agent('other', 'c'))

    assert world.check('b', agent, with_uses=True) == ([], ['not_copied'])
    (warning,) = world.plan.warnings
    assert warning['source']['name'] == 'every day'


def test_voice_agents_and_datasources(world):
    voice = world.add(VOICE_AGENT, 'voice', 'a')
    world.use(voice, world.add(VOICE_TOOL, 'tool', 'a'))
    orders = world.add(DATASOURCE, 'orders', 'a')

    _, warnings = world.check('b', voice, orders, with_uses=True)
    assert sorted(warnings) == ['not_copied', 'same_data', 'unseen_callers']
    # Its address can name the namespace too.
    assert "'a'" in world.plan.warnings[-1]['message']


def test_an_id_that_is_only_mentioned(world):
    voice = world.add(CHATBOT, 'bot', 'a')
    base = world.add(KNOWLEDGE_BASE, 'manuals', 'a')
    world.refer(voice, None, base.id, document='notes')
    world.refer(voice, None, '99999999-0000-4000-8000-000000000000')

    assert world.check('b', voice, with_uses=True) == ([], ['mentioned_in_text'])
    assert world.copied == {'bot'}


def test_what_was_missing_already(world):
    agent = world.agent('triage', 'a', 'gone')
    world.use(agent, world.add(LLM_CONFIG, 'deleted', 'a', deleted=True))

    blockers, warnings = world.check('b', agent, with_uses=True)
    assert (blockers, {*warnings}) == ([], {'broken_already'})
    assert world.copied == {'triage'}


def test_what_is_there_and_finds_a_copy_now(world):
    """An agent in the target that uses what is in `default`, by name."""
    world.function('sum', 'default')
    own = world.function('sum', 'a')
    world.agent('there', 'b', 'sum')
    world.agent('elsewhere', 'c', 'sum')

    assert world.check('b', own) == ([], ['uses_another_copy'])
    (warning,) = world.plan.warnings
    assert warning['source']['name'] == 'there'


def test_services_there_that_hold_a_secret(world):
    key = world.add(SECRET, 'key', 'a')
    there, elsewhere = (world.add(API_SERVICE, ns, ns) for ns in ('b', 'c'))
    for service in (there, elsewhere):
        world.refer(service, SECRET, 'key')

    # They used the original, which `off` lets them.
    assert world.check('b', key) == ([], ['uses_another_copy'])
    assert world.plan.using_secrets == {there}


@pytest.mark.parametrize('kind', [AGENT, FUNCTION, API_SERVICE])
def test_a_file_that_cannot_be_read(world, kind):
    broken = world.add(kind, 'broken', 'a')
    fine = world.add(CHATBOT, 'fine', 'a')
    world.snapshot.unread.append(Unread('a path', 'ParserError', broken, 'definition'))

    assert world.check('b', fine) == FINE
    assert world.check('b', broken)[0] == ['not_checked']
    assert 'a path' not in str(world.plan.blockers)


@pytest.mark.parametrize(
    'kind, problem', [(AGENT, 'files_missing'), (FUNCTION, 'not_checked')]
)
def test_a_file_that_is_missing(world, kind, problem):
    """An old version may have none. A function is nothing without it."""
    thing = world.agent('x', 'a') if kind == AGENT else world.add(kind, 'x', 'a')
    world.snapshot.live_versions[thing] = {1, 2}
    world.snapshot.unread.append(
        Unread('a path', 'CloudStorageFileNotFoundError', thing, 'version 2')
    )

    expected = ([], [problem]) if kind == AGENT else ([problem], [])
    assert world.check('b', thing) == expected
    if kind == AGENT:
        assert world.plan.versions == {thing: {1, 2}}
        assert [write.new_text is None for write in world.plan.writes] == [False, True]


def test_a_table_that_could_not_be_read(world):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.snapshot.failed_queries.append(Unread('secret rows', 'SQLAlchemyError'))
    assert world.check('b', model)[0] == ['not_checked']


def test_the_snapshot_stays_as_it_is(world):
    """The copy is only added to what is computed from it."""
    bot = world.add(CHATBOT, 'bot', 'a')
    world.use(bot, world.add(OAUTH_APP, 'app', 'a'))
    entities, copies = [*world.snapshot.entities], {**world.snapshot.copies}

    world.check('b', bot, with_uses=True)

    assert world.snapshot.entities == entities
    assert {**world.snapshot.copies} == copies


def service(world, id, namespace):
    """An API service, whose id is a word."""
    entity = world.add(API_SERVICE, id, namespace)
    object.__setattr__(entity, 'id', id)
    world.snapshot.copies[(API_SERVICE, id)] = [entity]
    return entity


def test_a_tool_reference_that_only_the_service_answers(world):
    service(world, 'crm', 'a')
    agent = world.add(AGENT, 'triage', 'a')
    world.refer(agent, TOOL, 'crm_lookup')
    world.snapshot.live_versions[agent] = set()

    assert world.check('b', agent, with_uses=True) == FINE
    assert world.copied == {'triage', 'crm'}


@pytest.mark.parametrize(
    'order, used_from', [(('c', 'a'), 'a'), (('a', 'c'), 'a'), (('c', 'default'), 'c')]
)
def test_a_name_that_two_have(world, order, used_from):
    """What is in ``a`` uses its own, however old the other is, or else the oldest."""
    for namespace in order:
        world.add(SECRET, 'key', namespace)
        world.function('sum', namespace)
    crm = world.add(API_SERVICE, 'crm', 'a')
    world.refer(crm, SECRET, 'key')
    agent = world.agent('x', 'a', 'sum')

    assert world.check('b', crm, agent)[0] == ['would_break'] * 2
    assert world.check('b', crm, agent, with_uses=True) == FINE
    assert world.copied == {'crm', 'x', 'key', 'sum'}
    used = {e.namespace for e in world.plan.moving if e.name in ('key', 'sum')}
    assert used == {used_from}


def test_a_tool_name_that_another_has_a_function_for(world):
    world.function('crm_sync', 'c')
    service(world, 'crm', 'a')
    agent = world.agent('x', 'a', 'crm_sync')

    assert world.check('b', agent, with_uses=True) == FINE
    assert world.copied == {'x', 'crm'}


def test_a_tool_that_only_another_has(world):
    """The function first, as when it runs."""
    service(world, 'crm', 'c')
    world.function('crm_sync', 'c')
    agent = world.agent('x', 'a', 'crm_sync')

    assert world.check('b', agent)[0] == ['would_break']
    assert world.check('b', agent, with_uses=True) == FINE
    assert world.copied == {'x', 'crm_sync'}
