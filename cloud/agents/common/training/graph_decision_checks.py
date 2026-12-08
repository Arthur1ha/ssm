"""Internal choices retain the original Graph and per-action authority."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.graph_definition import graph_decision
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401


def branch_graph(env, *, mode='agent', trigger=None):
    definition = deepcopy(env.record['definition'])
    graph = definition['graph']
    graph['nodes'] = [graph['nodes'][0], graph['nodes'][1],
                      {**graph['nodes'][1], 'id': 'alternative'}]
    graph['terminals'] = ['waiting', 'alternative']
    edge = {**graph['transitions'][0], 'trigger': trigger, 'situation': ''}
    graph['transitions'] = [edge, {**deepcopy(edge), 'id': 'other', 'target': 'alternative'}]
    graph['decisions'] = [{'source': 'start', 'trigger': trigger, 'mode': mode, 'instructions': ''}]
    definition = validate_definition(definition, env.catalog)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
    env.record['definition'] = definition
    env.prepared['record'] = env.record
    return definition


def test_decision_scope_does_not_merge_different_events(graph_env):
    definition = branch_graph(graph_env)
    graph = definition['graph']
    assert graph_decision(graph, graph['transitions'])['mode'] == 'agent'
    assert graph_decision(graph, [graph['transitions'][0],
        {**graph['transitions'][1], 'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}}}]) is None


def test_graph_rejects_missing_fixed_or_duplicate_decision_groups(graph_env):
    definition = branch_graph(graph_env)
    definition['graph']['decisions'][0]['mode'] = 'fixed'
    with pytest.raises(ValueError, match='invalid_behavior_decision_branches'):
        validate_definition(definition, graph_env.catalog)
    definition['graph']['decisions'][0]['mode'] = 'agent'
    definition['graph']['decisions'].append(deepcopy(definition['graph']['decisions'][0]))
    with pytest.raises(ValueError, match='invalid_behavior_decision'):
        validate_definition(definition, graph_env.catalog)


@pytest.mark.asyncio
async def test_agent_selects_one_original_branch_and_replay_does_not_infer_again(graph_env, monkeypatch):
    branch_graph(graph_env)
    selected = []
    async def choose(unit_id, policy, choices, event, snapshot, space):
        selected.append(choices)
        return {'choice': 'select', 'teaching_id': 'other', 'reason': '', 'evidence_refs': [],
                'decision_basis': {'reason': 'Current observation', 'evidence': []}}
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(graph_env)
    assert result['result'] == 'ok' and result['node_id'] == 'alternative'
    assert len(graph_env.calls) == 1 and graph_env.calls[0][2].training_transition_id == 'other'
    assert len(selected) == 1
    assert (await run(graph_env))['replayed'] and len(selected) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('choice', ['skip', 'insufficient_information'])
async def test_non_action_choice_finishes_without_moving_or_faking_state(graph_env, monkeypatch, choice):
    branch_graph(graph_env)
    async def choose(*_):
        return {'choice': choice, 'teaching_id': None, 'reason': '', 'evidence_refs': []}
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(graph_env)
    assert result['behavior_graph_finished'] and result['skipped']
    assert result['choice'] == choice and graph_env.state['pose'] == 'idle'
    assert not graph_env.calls


@pytest.mark.asyncio
async def test_ambiguous_condition_choice_does_not_pick_array_order(graph_env, monkeypatch):
    branch_graph(graph_env, mode='conditions')
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(graph_env)
    assert result['choice'] == 'insufficient_information' and not graph_env.calls


@pytest.mark.asyncio
async def test_unknown_model_branch_never_becomes_an_action(graph_env, monkeypatch):
    branch_graph(graph_env)
    async def choose(*_):
        return {'choice': 'select', 'teaching_id': 'invented', 'reason': '', 'evidence_refs': []}
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(graph_env)
    assert result['choice'] == 'insufficient_information' and not graph_env.calls


@pytest.mark.asyncio
async def test_overlapping_trigger_groups_cannot_bypass_agent_choice_after_filtering(graph_env, monkeypatch):
    env = graph_env
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': True}}
    branch_graph(env, trigger=trigger)
    definition = deepcopy(env.record['definition'])
    definition['graph']['transitions'][1]['trigger']['where'] = {}
    definition['graph']['transitions'][1]['conditions'] = [{'field': 'pose', 'op': 'eq', 'value': 'active'}]
    definition = validate_definition(definition, env.catalog)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
    env.record['definition'] = definition
    env.prepared['record'] = env.record
    result = await run(env, context=replace(env.context, trigger_event=env.event()))
    assert result['result'] == 'blocked' and result['error'] == 'behavior_decision_ambiguous'
    assert not env.calls


@pytest.mark.asyncio
async def test_model_wait_cannot_preserve_stale_branch_conditions(graph_env, monkeypatch):
    env = graph_env
    branch_graph(env)
    async def choose(*_):
        env.state['pose'] = 'active'
        return {'choice': 'select', 'teaching_id': 'other', 'reason': '', 'evidence_refs': []}
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(env)
    assert result['result'] == 'blocked' and result['error'] == 'source_state_unavailable'
    assert not env.calls


@pytest.mark.asyncio
@pytest.mark.parametrize('choice', ['skip', 'insufficient_information', 'select'])
async def test_slow_decision_keeps_no_action_result_without_allowing_stale_dispatch(
        graph_env, monkeypatch, choice):
    env = graph_env
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': True}}
    branch_graph(env, trigger=trigger)
    now = time.time()
    clock = [now]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    event = env.event()
    published = []

    async def choose(*_):
        # The event was fresh at admission, but inference takes longer than
        # its five-second window, as in the real person-greeting incident.
        clock[0] += 6
        return {'choice': choice, 'teaching_id': 'other' if choice == 'select' else None,
                'reason': '没有足够的当次观察，保持安静。' if choice != 'select' else '选择动作',
                'evidence_refs': []}

    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch',
                        lambda state, decision, event: published.append(decision))
    result = await run(env, context=replace(env.context, trigger_event=event))
    assert result['behavior_graph_finished'] and not env.calls
    assert result['decision']['choice'] == choice
    assert [decision['choice'] for decision in published] == [choice]
    if choice == 'select':
        assert result['result'] == 'blocked' and result['error'] == 'behavior_event_expired'
    else:
        assert result['result'] == 'ok' and result['skipped'] and result['choice'] == choice
        assert '没有足够的当次观察' in result['reason']
    replay = await run(env)
    assert replay['replayed'] and replay['result'] == result['result']
    if choice != 'select':
        assert replay['choice'] == choice and replay['reason'] == result['reason']
    assert len(published) == 1 and not env.calls
