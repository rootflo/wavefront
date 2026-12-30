"""Findings and suggestions, from a hand-built deployment."""

from dataclasses import replace

import pytest

from floware.namespace_audit.analysis import analyse
from agents_module.utils.entity_model import (
    AGENT,
    API_SERVICE,
    CONFIGURATION,
    DATASOURCE,
    EMAIL_CONNECTION,
    FUNCTION,
    SCHEDULED_JOB,
    TOOL,
    TRIGGER,
    VOICE_AGENT,
    WORKFLOW,
    Entity,
    Location,
    Reference,
    Snapshot,
    Use,
)


class World:
    def __init__(self):
        self.snapshot = Snapshot(namespaces=['a', 'b', 'default'])
        self._count = 0

    def add(self, kind, name, namespace='default', **fields):
        self._count += 1
        entity_id = f'{self._count:08d}-0000-4000-8000-000000000000'
        if kind == API_SERVICE:
            entity_id = name
        entity = Entity(kind, entity_id, name, namespace, **fields)
        self.snapshot.add_entity(entity)
        return entity

    def use(self, source, target, current=None, version=None):
        self.refer(source, target.kind, target.id, current, version)

    def refer(self, source, kind, key, current=None, version=None):
        self.snapshot.uses.append(
            Use(
                source,
                Location('doc', 'here', current),
                Reference('here', kind, key, version),
            )
        )

    def findings(self, name):
        return analyse(self.snapshot)['findings'][name]

    def suggestion(self, entity):
        """What to do, and for which namespaces. None if there is nothing to do."""
        for found in analyse(self.snapshot)['suggestions']:
            if found['entity']['id'] == entity.id:
                return found['suggestion'], *found['namespaces']

    def names_to_change(self):
        """For everything in `default`, whatever has to call it something else."""
        return {
            found['entity']['name']: [
                (user['source']['name'], len(user['locations']))
                for user in found['change_name_in']
            ]
            for found in analyse(self.snapshot)['suggestions']
        }


@pytest.fixture
def world():
    return World()


def crossings(world):
    return [
        (
            (found['from_namespace'], found['source']['name']),
            (found['to_namespace'], found['target']['name']),
        )
        for found in world.findings('cross_namespace')
    ]


def test_a_crossing(world):
    workflow = world.add(WORKFLOW, 'w', 'a')
    world.add(AGENT, 'helper', 'b')
    world.refer(workflow, AGENT, 'b/helper', current=False)

    (crossing,) = world.findings('cross_namespace')
    assert (crossing['from_namespace'], crossing['to_namespace']) == ('a', 'b')
    assert crossing['in_current_version'] is False
    assert crossing['locations'] == [
        {'document': 'doc', 'path': 'here', 'current_version': False}
    ]


def test_every_step_that_crosses_is_one(world):
    workflow = world.add(WORKFLOW, 'w', 'a')
    function = world.add(FUNCTION, 'f')
    world.add(CONFIGURATION, 'limits', 'b')
    world.use(workflow, function)
    world.refer(function, CONFIGURATION, 'b/limits')

    assert crossings(world) == [
        (('default', 'f'), ('b', 'limits')),
        (('a', 'w'), ('default', 'f')),
    ]


def test_an_old_version_does_not_hide_that_the_current_one_crosses(world):
    workflow = world.add(WORKFLOW, 'w', 'a')
    function = world.add(FUNCTION, 'f')
    world.use(workflow, function, current=False)
    world.use(workflow, function, current=True)

    (crossing,) = world.findings('cross_namespace')
    assert crossing['in_current_version'] is True
    assert len(crossing['locations']) == 2


@pytest.mark.parametrize('namespace', ['a', 'default'])
def test_the_same_namespace_is_not_a_crossing(namespace, world):
    agent = world.add(AGENT, 'x', namespace)
    world.use(world.add(WORKFLOW, 'w', namespace), agent)
    assert crossings(world) == []


# What to do about the things in `default`


def test_what_one_namespace_uses_moves_there(world):
    """Also what it only uses through something else in `default`."""
    function = world.add(FUNCTION, 'f')
    datasource = world.add(DATASOURCE, 'd')
    world.use(world.add(WORKFLOW, 'w', 'a'), function)
    world.use(function, datasource)
    assert world.suggestion(function) == ('move', 'a')
    assert world.suggestion(datasource) == ('move', 'a')


def test_what_several_use_is_copied_to_each(world):
    datasource = world.add(DATASOURCE, 'd')
    for namespace in ('b', 'a'):
        world.use(world.add(WORKFLOW, 'w', namespace), datasource)
    assert world.suggestion(datasource) == ('copy', 'a', 'b')


def test_what_is_needed_in_default_too_is_copied(world):
    """Also what it only needs through something that is copied."""
    function = world.add(FUNCTION, 'f')
    datasource = world.add(DATASOURCE, 'd')
    world.use(world.add(WORKFLOW, 'w', 'a'), function)
    world.use(world.add(SCHEDULED_JOB, 'job'), function)
    world.use(function, datasource)
    assert world.suggestion(function) == ('copy', 'a')
    assert world.suggestion(datasource) == ('copy', 'a')


def test_what_is_never_copied_has_to_be_made_again(world):
    mailbox = world.add(EMAIL_CONNECTION, 'c')
    world.use(world.add(AGENT, 'x', 'a'), mailbox)
    assert world.suggestion(mailbox) == ('move', 'a')
    world.use(world.add(AGENT, 'x', 'b'), mailbox)
    assert world.suggestion(mailbox) == ('make_another', 'a', 'b')


def test_a_configuration_is_never_moved(world):
    limits = world.add(CONFIGURATION, 'limits')
    world.refer(world.add(AGENT, 'x', 'a'), CONFIGURATION, 'default/limits')
    assert world.suggestion(limits) == ('copy', 'a')


def test_what_only_default_uses_stays(world):
    datasource = world.add(DATASOURCE, 'd')
    voice_agent = world.add(VOICE_AGENT, 'v')
    unused = world.add(DATASOURCE, 'unused')
    world.use(voice_agent, datasource)
    for entity in (datasource, voice_agent, unused):
        assert world.suggestion(entity) is None


def test_the_search_ends_at_another_namespace(world):
    agent = world.add(AGENT, 'helper', 'b')
    datasource = world.add(DATASOURCE, 'd')
    world.use(world.add(WORKFLOW, 'w', 'a'), agent)
    world.use(agent, datasource)
    # That a uses b's agent does not mean that it needs one of its own.
    assert world.suggestion(datasource) == ('move', 'b')
    assert world.suggestion(agent) is None


def test_deleted_things_need_nothing(world):
    gone = world.add(DATASOURCE, 'gone', deleted=True)
    world.use(world.add(VOICE_AGENT, 'v', 'a'), gone)
    assert world.suggestion(gone) is None


def test_reference_cycles_finish(world):
    first, second = world.add(FUNCTION, 'f'), world.add(FUNCTION, 'g')
    world.use(world.add(WORKFLOW, 'w', 'a'), first)
    world.use(first, second)
    world.use(second, first)
    world.use(first, first)
    assert world.suggestion(second) == ('move', 'a')


def test_the_names_that_a_copy_leaves_as_they_were(world):
    helper, inner = world.add(AGENT, 'helper'), world.add(WORKFLOW, 'inner')
    world.add(CONFIGURATION, 'limits')
    model = world.add(DATASOURCE, 'd')
    flow = world.add(WORKFLOW, 'flow', 'a')
    world.refer(flow, AGENT, 'default/helper')
    world.refer(flow, AGENT, 'default/helper', version=1)
    world.refer(flow, WORKFLOW, 'default/inner')
    # Found by its id, so nothing changes.
    world.use(flow, model)
    # A copy of this gets the new name, and the one in `default` keeps the old.
    world.refer(inner, AGENT, 'default/helper')
    world.refer(helper, CONFIGURATION, 'default/limits')
    assert world.names_to_change() == {
        # Moved, which changes the names.
        'helper': [],
        'inner': [],
        'd': [],
        # Its user moves along, but is not changed.
        'limits': [('helper', 1)],
    }

    stays = world.add(WORKFLOW, 'stays')
    world.refer(stays, WORKFLOW, 'default/inner')
    world.refer(stays, DATASOURCE, model.id)
    assert world.names_to_change() == {
        'helper': [('flow', 2)],
        'inner': [('flow', 1)],
        'd': [],
        'limits': [],
    }


def test_dangling(world):
    workflow = world.add(WORKFLOW, 'w', 'a')
    gone = world.add(EMAIL_CONNECTION, 'gone', deleted=True)
    agent = world.add(AGENT, 'x', 'a')
    world.snapshot.live_versions[agent] = {1, 3}
    world.refer(workflow, AGENT, 'a/nobody')
    world.use(workflow, gone)
    world.refer(workflow, AGENT, 'a/x', version=2)
    world.refer(workflow, AGENT, 'a/x', version=3)

    assert [(f['target'], f['problem']) for f in world.findings('dangling')] == [
        ('a/nobody', 'missing'),
        (gone.id, 'deleted'),
        ('a/x@2', 'version_missing'),
    ]


def test_an_id_means_the_one_in_the_same_namespace_or_the_original(world):
    original = world.add(DATASOURCE, 'd', 'a')
    world.snapshot.add_entity(replace(original, namespace='b', is_original=False))
    for name in ('b', 'c'):
        world.use(world.add(WORKFLOW, 'w', name), original)

    (crossing,) = world.findings('cross_namespace')
    assert (crossing['from_namespace'], crossing['to_namespace']) == ('c', 'a')


def test_a_name_means_the_one_in_the_same_namespace_or_the_first(world):
    for name in ('a', 'b'):
        world.add(FUNCTION, 'score', name)
    for name in ('b', 'c'):
        world.refer(world.add(AGENT, 'x', name), TOOL, 'score')

    (crossing,) = world.findings('cross_namespace')
    assert (crossing['from_namespace'], crossing['to_namespace']) == ('c', 'a')


def test_an_id_of_the_wrong_kind_is_dangling(world):
    datasource = world.add(DATASOURCE, 'd')
    world.refer(world.add(WORKFLOW, 'w', 'a'), FUNCTION, datasource.id)
    assert len(world.findings('dangling')) == 1


def test_an_unknown_id_in_text_is_ignored(world):
    unknown = '99999999-0000-4000-8000-000000000000'
    world.refer(world.add(WORKFLOW, 'w', 'a'), None, unknown)
    assert world.findings('dangling') == []


def test_nothing_is_dangling_when_its_table_was_not_read(world):
    world.snapshot.unread_kinds.add(FUNCTION)
    world.refer(world.add(AGENT, 'x', 'a'), TOOL, 'score_claim')
    assert world.findings('dangling') == []


def test_unresolved(world):
    world.refer(world.add(WORKFLOW, 'w', 'a'), DATASOURCE, None)
    (unresolved,) = world.findings('unresolved')
    assert unresolved['target_kind'] == DATASOURCE


def test_tool_names(world):
    agent = world.add(AGENT, 'x', 'a')
    function = world.add(FUNCTION, 'crm_get')
    service = world.add(API_SERVICE, 'crm')
    world.refer(agent, TOOL, 'crm_get')
    assert world.suggestion(function) == ('move', 'a')
    assert world.suggestion(service) is None
    world.refer(agent, TOOL, 'crm_list_all')
    assert world.suggestion(service) == ('move', 'a')


def test_a_tool_name_means_ones_own_first(world):
    """Even where it could also be a function elsewhere, which is found first."""
    world.add(FUNCTION, 'crm_get')
    world.add(API_SERVICE, 'crm', 'a')
    world.refer(world.add(AGENT, 'x', 'a'), TOOL, 'crm_get')
    assert crossings(world) == []


def test_a_trigger_belongs_to_its_targets_namespace(world):
    workflow = world.add(WORKFLOW, 'w', 'b')
    connection = world.add(EMAIL_CONNECTION, 'c')
    right = world.add(TRIGGER, 't1', 'b')
    wrong = world.add(TRIGGER, 't2', 'a')
    for trigger in (right, wrong):
        world.snapshot.trigger_targets[trigger.id] = (WORKFLOW, workflow.id)
        world.use(trigger, workflow)
        world.use(trigger, connection)

    assert [f['trigger']['name'] for f in world.findings('trigger_mismatch')] == ['t2']
    assert {*crossings(world)} == {
        (('b', 't1'), ('default', 'c')),
        (('b', 't2'), ('default', 'c')),
    }
    assert world.suggestion(connection) == ('move', 'b')


def test_names(world):
    world.snapshot.namespaces = ['Claims', 'claims', 'a/b', 'shared', 'fine']
    problems = {f['namespace']: f['problems'] for f in world.findings('name_problem')}
    assert problems == {
        'Claims': ['differs_only_by_case'],
        'claims': ['differs_only_by_case'],
        'a/b': ['breaks_name_rule', 'contains_slash'],
    }


def test_what_is_in_a_namespace_already_gets_no_suggestion(world):
    datasource = world.add(DATASOURCE, 'd', 'a')
    world.use(world.add(WORKFLOW, 'w', 'b'), datasource)
    assert world.suggestion(datasource) is None
