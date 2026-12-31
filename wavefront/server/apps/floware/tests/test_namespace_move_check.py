"""What a move would break, from a hand-built deployment."""

from dataclasses import replace

import pytest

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
    SECRET,
    TOOL,
    TRIGGER,
    VOICE_AGENT,
    VOICE_TOOL,
    WORKFLOW,
    Entity,
    Location,
    Reference,
    Snapshot,
    Unread,
    Use,
)
from db_repo_module.models.guardrail_policy import GuardrailPolicy
from floware.namespace_audit.loader import ENTITIES, MOVABLE_KINDS
from floware.namespace_move.check import (
    GUARDRAIL_POLICY,
    NOT_MOVABLE,
    check_move,
)
from namespaces_module.services.namespace_service import KINDS


class World:
    def __init__(self):
        self.snapshot = Snapshot(namespaces=['a', 'b', 'c', 'default'])

    def add(self, kind, name, namespace, **fields):
        number = len(self.snapshot.entities) + 1
        id = f'{number:08d}-0000-4000-8000-000000000000'
        entity = Entity(kind, id, name, namespace, **fields)
        self.snapshot.add_entity(entity)
        return entity

    def copy(self, entity, namespace, **fields):
        copy = replace(entity, namespace=namespace, is_original=False, **fields)
        self.snapshot.add_entity(copy)
        return copy

    def use(self, source, target, **where):
        self.refer(source, target.kind, target.id, **where)

    def refer(
        self,
        source,
        kind,
        key,
        version=None,
        document='doc',
        current=None,
        namespace=None,
    ):
        self.snapshot.uses.append(
            Use(
                source,
                Location(document, 'here', current),
                Reference('here', kind, key, version, namespace=namespace),
            )
        )

    def move(self, target, *entities):
        """The problems a move would have: what blocks it, and what it warns of."""
        items = [
            (e.kind, e.id) if e.is_original else (e.kind, e.id, e.namespace)
            for e in entities
        ]
        self.plan = check_move(self.snapshot, items, target)
        blockers = [finding['problem'] for finding in self.plan.blockers]
        warnings = [finding['problem'] for finding in self.plan.warnings]
        # Always there, and for every agent and workflow.
        assert warnings.pop() == 'unseen_callers'
        always = ['called_by_name', 'other_guardrails']
        if {entity.kind for entity in self.plan.moving} & {AGENT, WORKFLOW}:
            assert warnings[-2:] == always
        return blockers, [w for w in warnings if w not in always]


@pytest.fixture
def world():
    return World()


BLOCKED = (['would_break'], [])
BROKEN = ([], ['broken_already'])
FINE = ([], [])


@pytest.mark.parametrize(
    'user, used, moves, target, expected',
    [
        # Away from what it uses, and away from what uses it.
        ('a', 'a', 'user', 'b', BLOCKED),
        ('a', 'a', 'used', 'b', BLOCKED),
        # `default` is like any other.
        ('a', 'a', 'used', 'default', BLOCKED),
        ('default', 'default', 'user', 'b', BLOCKED),
        ('default', 'default', 'used', 'b', BLOCKED),
        # Together.
        ('a', 'a', 'both', 'b', FINE),
        ('default', 'default', 'both', 'b', FINE),
        ('a', 'b', 'both', 'c', FINE),
        # Not allowed today: mended, or no worse.
        ('a', 'b', 'user', 'b', FINE),
        ('a', 'b', 'used', 'a', FINE),
        ('a', 'b', 'used', 'c', BROKEN),
        ('a', 'b', 'user', 'c', BROKEN),
        ('a', 'default', 'used', 'a', FINE),
        ('a', 'default', 'used', 'b', BROKEN),
        ('a', 'default', 'user', 'b', BROKEN),
    ],
)
def test_a_reference_before_and_after(world, user, used, moves, target, expected):
    bot = world.add(CHATBOT, 'bot', user)
    model = world.add(LLM_CONFIG, 'model', used)
    world.use(bot, model)

    moving = {'user': [bot], 'used': [model], 'both': [bot, model]}[moves]
    assert world.move(target, *moving) == expected
    # The order they are named in does not matter.
    assert world.move(target, *reversed(moving)) == expected


def test_a_blocker_names_both_ends_and_every_place(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(bot, model, document='one')
    world.use(bot, model, document='two')

    world.move('b', model)

    (blocker,) = world.plan.blockers
    assert blocker['source'] == {
        'kind': CHATBOT,
        'id': bot.id,
        'name': 'bot',
        'namespace': 'a',
    }
    assert blocker['target']['id'] == model.id
    assert blocker['target']['namespace'] == 'a'
    assert [place['document'] for place in blocker['locations']] == ['one', 'two']
    assert "chatbot 'bot' in 'a' uses llm config 'model' in 'b'" in blocker['message']


@pytest.mark.parametrize(
    'kind, moves, way_out',
    [
        (LLM_CONFIG, 'used', "Move both, or copy llm config 'used' instead."),
        (LLM_CONFIG, 'user', "Move both, or copy llm config 'used' to 'b' first."),
        (AGENT, 'used', "Move both, or copy agent 'used' instead."),
        # The user would go on naming `a/used`.
        (AGENT, 'user', 'Move both.'),
        # Never copied.
        (EMAIL_CONNECTION, 'used', 'Move both.'),
        (EMAIL_CONNECTION, 'user', 'Move both.'),
        # Never moved.
        (CONFIGURATION, 'user', "Save it in 'b' too, and use that one first."),
    ],
)
def test_the_way_out(world, kind, moves, way_out):
    user, used = world.add(WORKFLOW, 'user', 'a'), world.add(kind, 'used', 'a')
    world.use(user, used)

    assert world.move('b', {'user': user, 'used': used}[moves]) == BLOCKED
    assert world.plan.blockers[0]['message'].endswith(f'. {way_out}')


def test_what_does_not_move_is_not_mentioned(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    world.use(bot, world.add(LLM_CONFIG, 'elsewhere', 'b'))
    world.refer(bot, LLM_CONFIG, 'gone')
    world.refer(bot, DATASOURCE, None)

    assert world.move('b', world.add(SECRET, 'KEY', 'a')) == FINE


@pytest.mark.parametrize(
    'kind, document, expected',
    [
        (VOICE_TOOL, 'config', BLOCKED),
        (API_SERVICE, 'definition', BLOCKED),
        (VOICE_AGENT, 'config_overrides', BLOCKED),
        (VOICE_AGENT, 'system_prompt', ([], ['mentioned_in_text'])),
        (CHATBOT, 'system_prompt', ([], ['mentioned_in_text'])),
        (AGENT, 'version 1', ([], ['mentioned_in_text'])),
    ],
)
def test_an_id_in_a_text(world, kind, document, expected):
    source = world.add(kind, 'source', 'a')
    base = world.add(KNOWLEDGE_BASE, 'base', 'a')
    world.refer(source, None, base.id, document=document)
    world.refer(source, None, 'no-id-of-anything', document=document)

    assert world.move('b', base) == expected


@pytest.mark.parametrize(
    'pin, expected',
    [
        (None, ([], ['old_version_breaks'])),
        # Another version, then the one that would break.
        (2, ([], ['old_version_breaks'])),
        (1, BLOCKED),
    ],
)
def test_an_old_version_counts_if_a_workflow_pins_it(world, pin, expected):
    agent = world.add(AGENT, 'helper', 'a')
    workflow = world.add(WORKFLOW, 'flow', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(agent, model, document='version 1', current=False)
    world.refer(workflow, AGENT, 'a/helper', version=pin, current=True)

    assert world.move('b', model) == expected


def test_the_current_version_blocks_whatever_old_ones_do(world):
    agent = world.add(AGENT, 'helper', 'a')
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.use(agent, model, document='version 1', current=False)
    world.use(agent, model, document='version 2', current=True)

    assert world.move('b', model) == (['would_break'], ['old_version_breaks'])


def test_a_trigger_is_where_its_agent_is(world):
    agent = world.add(AGENT, 'helper', 'a')
    trigger = world.add(TRIGGER, 'mail', 'b')
    world.snapshot.trigger_targets[trigger.id] = (AGENT, agent.id)
    mailbox = world.add(EMAIL_CONNECTION, 'mailbox', 'default')
    world.use(trigger, mailbox)

    assert world.move('a', mailbox) == FINE
    assert world.move('b', mailbox) == BROKEN


def test_a_trigger_goes_with_its_agent(world):
    agent = world.add(AGENT, 'helper', 'a')
    trigger = world.add(TRIGGER, 'mail', 'a')
    world.snapshot.trigger_targets[trigger.id] = (AGENT, agent.id)
    mailbox = world.add(EMAIL_CONNECTION, 'mailbox', 'a')
    world.use(trigger, mailbox)

    assert world.move('b', agent) == BLOCKED
    (blocker,) = world.plan.blockers
    assert blocker['source']['kind'] == TRIGGER
    assert world.move('b', agent, mailbox) == FINE
    assert (world.plan.following, world.plan.after[trigger]) == ({trigger}, 'b')


def test_a_workflow_that_names_the_new_place_already(world):
    """Left by a move that broke off."""
    agent = world.add(AGENT, 'helper', 'a')
    flow = world.add(WORKFLOW, 'flow', 'a')
    world.refer(flow, AGENT, 'b/helper')

    assert world.move('b', agent, flow) == FINE


def test_what_is_missing_or_only_known_later(world):
    job = world.add(VOICE_AGENT, 'voice', 'a')
    world.refer(job, LLM_CONFIG, 'gone')
    deleted = world.add(LLM_CONFIG, 'old', 'a', deleted=True)
    world.use(job, deleted)
    world.refer(job, None, 'an-id-of-nothing')
    world.refer(job, DATASOURCE, None)

    assert world.move('b', job) == (
        [],
        ['broken_already', 'broken_already', 'filled_in_at_run_time'],
    )


@pytest.mark.parametrize(
    'namespace, current, expected',
    [
        ('a', None, BLOCKED),
        # By the name it had before.
        ('old-a', None, BLOCKED),
        ('a', False, ([], ['old_version_breaks'])),
        ('c', None, BROKEN),
        ('b', None, ([], ['filled_in_at_run_time'])),
        ('nowhere', None, ([], ['filled_in_at_run_time'])),
        (None, None, ([], ['filled_in_at_run_time'])),
    ],
)
def test_a_configuration_of_a_fixed_namespace(world, namespace, current, expected):
    """Whose it is can be known when its key is not."""
    world.snapshot.aliases['old-a'] = 'a'
    function = world.add(FUNCTION, 'reads', 'a')
    world.refer(function, CONFIGURATION, None, current=current, namespace=namespace)

    assert world.move('b', function) == expected


def test_a_configuration_of_a_fixed_namespace_in_a_version_that_is_pinned(world):
    helper = world.add(AGENT, 'helper', 'a')
    old = {'document': 'version 1', 'current': False}
    world.refer(helper, CONFIGURATION, None, namespace='a', **old)
    flow = world.add(WORKFLOW, 'flow', 'a')
    world.refer(flow, AGENT, 'a/helper', version=1)

    assert world.move('b', helper, flow) == BLOCKED
    (blocker,) = world.plan.blockers
    assert blocker['source']['name'] == 'helper'
    assert "a configuration of 'a'" in blocker['message']


@pytest.mark.parametrize(
    'kind, moved, target, listed',
    [
        (DATASOURCE, DATASOURCE, 'b', True),
        (TOOL, FUNCTION, 'b', True),
        (TOOL, API_SERVICE, 'b', True),
        (DATASOURCE, SECRET, 'b', False),
        (DATASOURCE, DATASOURCE, 'default', True),
        # To the one that may use it.
        (DATASOURCE, DATASOURCE, 'a', False),
    ],
)
def test_someone_else_may_turn_out_to_use_it(world, kind, moved, target, listed):
    world.refer(world.add(AGENT, 'helper', 'a'), kind, None)

    expected = ([], ['filled_in_at_run_time'] if listed else [])
    assert world.move(target, world.add(moved, 'moved', 'c')) == expected


def test_a_failed_query_blocks_and_an_unread_file_warns(world):
    failed = Unread('chatbot rows', 'DBAPIError')
    world.snapshot.unread += [
        failed,
        Unread('agents/a/x/1.yaml', 'CloudStorageFileNotFoundError'),
    ]
    world.snapshot.failed_queries.append(failed)
    secret = world.add(SECRET, 'KEY', 'a')

    assert world.move('b', secret) == (['not_checked'], ['not_read'])
    (files, _) = world.plan.warnings
    assert files['sources'] == [
        {'source': 'agents/a/x/1.yaml', 'reason': 'the file is missing'}
    ]


@pytest.mark.parametrize(
    'kind, id, hints',
    [
        (SECRET, None, []),
        (API_SERVICE, None, ['/v1/api-services/']),
        (VOICE_TOOL, None, ['/v1/api-services/']),
        (VOICE_AGENT, None, ['/v1/api-services/']),
        (IMAGE_KNOWLEDGE_BASE, None, []),
        (IMAGE_KNOWLEDGE_BASE, 'pictures', ['not a UUID']),
    ],
)
def test_the_reminder_says_what_cannot_be_seen(world, kind, id, hints):
    entity = world.add(kind, 'x', 'a')
    if id:
        entity = Entity(kind, id, 'x', 'a')
        world.snapshot.add_entity(entity)

    world.move('b', entity)

    message = world.plan.warnings[-1]['message']
    for hint in ('/v1/api-services/', 'not a UUID'):
        assert (hint in message) == (hint in hints)


@pytest.mark.parametrize('kind', [CHATBOT, AGENT, WORKFLOW, FUNCTION])
def test_names_that_are_only_unique_in_a_namespace(world, kind):
    first = world.add(kind, 'bot', 'a')
    second = world.add(kind, 'bot', 'b')
    world.add(kind, 'bot', 'c', deleted=True)
    # The same name for another kind of thing is no problem.
    world.add(SECRET, 'bot', 'c')

    assert world.move('b', first) == (['name_taken'], [])
    assert world.move('c', first) == FINE
    # Two of one batch.
    assert world.move('c', first, second) == (['name_taken'] * 2, [])


def test_a_deleted_tool_keeps_its_name(world):
    world.add(VOICE_TOOL, 'lookup', 'b', deleted=True)

    assert world.move('b', world.add(VOICE_TOOL, 'lookup', 'a'))[0] == ['name_taken']


# --- The same id in several namespaces ---------------------------------------


def test_two_with_the_same_id_cannot_meet(world):
    original = world.add(LLM_CONFIG, 'model', 'a')
    copy = world.copy(original, 'b')

    assert world.move('b', original) == (['id_taken'], [])
    assert world.move('a', copy) == (['id_taken'], [])
    assert world.move('c', original, copy) == (['id_taken'] * 2, [])


@pytest.mark.parametrize('kind', [LLM_CONFIG, VOICE_TOOL])
def test_a_deleted_one_with_its_id_makes_room(world, kind):
    """Nobody sees it, so nobody could remove it."""
    thing = world.add(kind, 'thing', 'a')
    deleted = world.copy(thing, 'b', deleted=True)
    voice = world.add(VOICE_AGENT, 'voice', 'a')
    world.use(voice, thing)

    assert world.move('b', thing, voice) == FINE
    assert world.plan.replaced == {deleted}
    assert world.move('b', voice) == BLOCKED
    assert world.plan.replaced == set()


def test_which_of_them_moves(world):
    original = world.add(LLM_CONFIG, 'model', 'a')
    copy = world.copy(original, 'b')

    assert world.move('c', copy) == FINE
    assert world.plan.moving == [copy]
    # Without a namespace, the original.
    assert world.move('c', original) == FINE
    assert world.plan.moving == [original]
    # The same move again, after it was done.
    world.move('b', replace(copy, namespace='a-namespace-that-it-left'))
    assert (world.plan.moving, world.plan.in_place) == ([], [copy])


def test_into_a_namespace_with_a_copy_of_what_it_uses(world):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.copy(model, 'b')
    bot = world.add(CHATBOT, 'bot', 'a')
    world.use(bot, model)

    assert world.move('b', bot) == ([], ['uses_another_copy'])
    assert "no longer the one in 'a'" in world.plan.warnings[0]['message']
    # It has none in `c`, so it would still use the one in `a`.
    assert world.move('c', bot) == BLOCKED


def test_into_a_namespace_where_its_copy_was_deleted(world):
    model = world.add(LLM_CONFIG, 'model', 'a')
    world.copy(model, 'b', deleted=True)
    bot = world.add(CHATBOT, 'bot', 'a')
    world.use(bot, model)

    assert world.move('b', bot) == BLOCKED
    assert 'which is deleted' in world.plan.blockers[0]['message']


@pytest.mark.parametrize('original_in', ['default', 'a'])
def test_a_copy_that_leaves_what_uses_it(world, original_in):
    """Which then finds the original, and may not use that."""
    copy = world.copy(world.add(LLM_CONFIG, 'model', original_in), 'b')
    world.use(world.add(CHATBOT, 'bot', 'b'), copy)

    assert world.move('c', copy) == BLOCKED
    (blocker,) = world.plan.blockers
    assert blocker['target']['namespace'] == original_in
    # It is the copy that would have to stay.
    assert blocker['message'].endswith("or copy llm config 'model' instead.")


def test_a_trigger_starts_the_one_in_its_own_namespace(world):
    agent = world.add(AGENT, 'helper', 'a')
    copy = world.copy(agent, 'b')
    mine, theirs = world.add(TRIGGER, 'mail', 'a'), world.add(TRIGGER, 'mail', 'b')
    for trigger in (mine, theirs):
        world.snapshot.trigger_targets[trigger.id] = (AGENT, agent.id)

    world.move('c', copy)
    assert world.plan.following == {theirs}
    world.move('c', agent)
    assert world.plan.following == {mine}


def test_what_cannot_move(world):
    gone = world.add(SECRET, 'OLD', 'a', deleted=True)
    here = world.add(SECRET, 'KEY', 'a')
    unknown = Entity('spaceship', '1', 'x')
    missing = Entity(SECRET, 'no-such-id', 'x')

    for entity, problem in (
        (gone, 'not_found'),
        (missing, 'not_found'),
        (unknown, 'not_movable'),
    ):
        # What is fine does not move without it either.
        assert world.move('b', here, entity) == ([problem], [])
    for kind in (TRIGGER, CONFIGURATION, GUARDRAIL_POLICY):
        assert world.move('b', world.add(kind, 'x', 'a')) == (['not_movable'], [])
    assert world.move('nowhere', here) == (['no_namespace'], [])


@pytest.mark.parametrize('called', ['before', 'id-of-b'])
def test_a_target_by_its_old_name_or_its_id(world, called):
    world.snapshot.aliases = {'before': 'b', 'id-of-b': 'b'}
    bot = world.add(CHATBOT, 'bot', 'a')

    assert world.move(called, bot) == FINE
    assert (world.plan.target, world.plan.after[bot]) == ('b', 'b')


def test_what_is_there_already_is_fine(world):
    bot = world.add(CHATBOT, 'bot', 'a')
    model = world.add(LLM_CONFIG, 'model', 'b')
    world.use(bot, model)

    assert world.move('a', bot, bot) == FINE
    assert (world.plan.moving, world.plan.in_place) == ([], [bot])


def test_api_services_that_hold_a_secret(world):
    secret = world.add(SECRET, 'KEY', 'a')
    service = world.add(API_SERVICE, 'crm', 'a')
    world.refer(service, SECRET, 'KEY')

    # Also when nothing moves, which is how a failed reload is repeated.
    for target in ('b', 'a'):
        world.move(target, secret)
        assert world.plan.using_secrets == {service}


def test_every_kind_can_move_or_says_why_not():
    models = {kind: id.class_ for kind, id, *_ in ENTITIES}
    models[GUARDRAIL_POLICY] = GuardrailPolicy

    assert not MOVABLE_KINDS & NOT_MOVABLE.keys()
    assert MOVABLE_KINDS | NOT_MOVABLE.keys() == models.keys()
    assert set(models.values()) == set(KINDS.values())


def test_a_secret_that_another_has_too(world):
    """What is in ``a`` uses its own, however old the other is."""
    world.add(SECRET, 'key', 'c')
    key = world.add(SECRET, 'key', 'a')
    crm = world.add(API_SERVICE, 'crm', 'a')
    world.refer(crm, SECRET, 'key')

    assert world.move('b', key)[0] == ['would_break']
    assert world.plan.using_secrets == {crm}
    # Which it may not use. Where it is now does not count any more.
    assert world.plan.blockers[0]['target']['namespace'] == 'c'


def test_a_tool_whose_name_an_api_service_answers_too(world):
    """That gets the calls from then on."""
    function = world.add(FUNCTION, 'crm_sync', 'a')
    service = world.add(API_SERVICE, 'crm', 'a')
    object.__setattr__(service, 'id', 'crm')
    world.snapshot.copies[(API_SERVICE, 'crm')] = [service]
    world.refer(world.add(AGENT, 'x', 'a'), TOOL, 'crm_sync')

    assert world.move('b', function) == ([], ['uses_another_copy'])
