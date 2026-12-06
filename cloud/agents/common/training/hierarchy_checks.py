"""Composite behaviors share one checkpoint and exact parent/child authority."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.graph_definition import validate_behavior_references
from cloud.agents.common.training.graph_runtime import active_event_intent, active_observations, prepare_event_resume
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401
from cloud.agents.common.training.policy import validate_definition


def hierarchy(env, *, completion='return', chain=False):
    child = deepcopy(env.record)
    child['teaching_id'] = 'child-behavior'
    if chain:
        child['definition']['steps'] = [deepcopy(edge['steps'][0])
                                       for edge in child['definition']['graph']['transitions']]
        child['definition']['graph'] = None
    store.commit(child, expected_revision=0, proposal_id='child-fixture')
    definition = deepcopy(env.record['definition'])
    up = deepcopy(definition['graph']['transitions'][0]['steps'])
    definition['graph'] = {'entry': 'start', 'terminals': ['done'], 'nodes': [
        {'id': 'start', 'field': 'pose', 'value': 'idle'},
        {'id': 'returned', 'field': 'pose', 'value': 'idle'},
        {'id': 'done', 'field': 'pose', 'value': 'active'}], 'transitions': [
            {'id': 'call-child', 'source': 'start', 'target': 'returned', 'steps': [],
             'behavior': {'teaching_id': 'child-behavior', 'completion': completion}},
            {'id': 'finish', 'source': 'returned', 'target': 'done', 'steps': up}]}
    definition = validate_definition(definition, env.catalog)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
        validate_behavior_references(data['records'][env.record['teaching_id']], data['records'], env.catalog)
    env.record['definition'] = definition
    env.prepared['record'] = env.record
    return child


@pytest.mark.asyncio
async def test_child_wait_resumes_original_stack_then_returns_to_parent(graph_env, monkeypatch):
    env = graph_env
    hierarchy(env)
    env.record['definition']['graph']['decisions'] = [
        {'source': 'start', 'trigger': None, 'mode': 'agent', 'instructions': ''}]
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = deepcopy(env.record['definition'])
        data['records']['child-behavior']['name'] = '等待回应'
    async def choose(_unit, _policy, choices, *_):
        assert choices[0]['teaching_id'] == 'call-child'
        assert choices[0]['name'] == '等待回应'
        assert choices[0]['behavior_ref'] == {'teaching_id': 'child-behavior', 'revision': 1}
        assert 'UP' in choices[0]['summary'] and 'DOWN' in choices[0]['summary']
        return {'choice': 'select', 'teaching_id': 'call-child', 'reason': '', 'evidence_refs': []}
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    result = await run(env)
    assert result['behavior_graph_waiting'] and result['teaching_id'] == 'child-behavior'
    assert [part['teaching_id'] for part in result['behavior_path']] == ['graph-behavior', 'child-behavior']
    assert [call[0] for call in env.calls] == ['UP']
    assert env.calls[0][2].training_ancestors == [
        {'teaching_id': 'graph-behavior', 'revision': 1, 'transition_id': 'call-child'}]
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    assert intent and intent['matched']
    prepared, context, _ = prepare_event_resume(intent, env.context)
    finished = await run(env, prepared, context)
    assert finished['behavior_graph_finished'] and finished['teaching_id'] == 'graph-behavior'
    assert finished['node_id'] == 'done'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']
    assert len({call[1] for call in env.calls}) == 3


@pytest.mark.asyncio
async def test_finish_child_ends_response_without_parent_followup(graph_env):
    env = graph_env
    hierarchy(env, completion='finish')
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    prepared, context, _ = prepare_event_resume(intent, env.context)
    result = await run(env, prepared, context)
    assert result['result'] == 'ok' and result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']


@pytest.mark.asyncio
async def test_finite_chain_is_a_child_frame_with_original_step_authority(graph_env):
    env = graph_env
    hierarchy(env, chain=True)
    result = await run(env)
    assert result['result'] == 'ok' and result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']
    assert env.calls[0][2].training_ref == 'child-behavior'
    assert env.calls[0][2].training_transition_id is None


@pytest.mark.asyncio
async def test_parent_revision_change_invalidates_waiting_child(graph_env):
    env = graph_env
    hierarchy(env)
    await run(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        row = data['records']['graph-behavior']
        row['history'].append({key: deepcopy(value) for key, value in row.items() if key != 'history'})
        row['revision'] += 1
    assert active_event_intent(env.card['unit_id'], env.event(), env.state) is None
    assert [call[0] for call in env.calls] == ['UP']


def test_reference_cycles_and_physical_boundary_mismatch_are_rejected(graph_env):
    env = graph_env
    hierarchy(env)
    records = {row['teaching_id']: row for row in store.list_records(env.card['unit_id'], space_id='main')}
    parent = records['graph-behavior']
    parent['definition']['graph']['nodes'][1]['value'] = 'active'
    with pytest.raises(ValueError, match='behavior_reference_exit_mismatch'):
        validate_behavior_references(parent, records, env.catalog)
    parent['definition']['graph']['transitions'][0]['behavior']['teaching_id'] = 'graph-behavior'
    with pytest.raises(ValueError, match='behavior_reference_cycle'):
        validate_behavior_references(parent, records, env.catalog)


def same_pose_parent_handler(env, *, mode=None):
    hierarchy(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        child = data['records']['child-behavior']['definition']['graph']
        up, down = [deepcopy(edge['steps'][0]) for edge in child['transitions']]
        child['nodes'][1]['value'] = 'idle'
        for edge in child['transitions']:
            edge['steps'] = [deepcopy(up), deepcopy(down)]
        parent = data['records']['graph-behavior']['definition']['graph']
        parent['transitions'].append({'id': 'parent-event', 'source': 'start', 'target': 'done',
            'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
            'conditions': [], 'steps': [deepcopy(up)], 'behavior': None, 'situation': ''})
        env.record = deepcopy(data['records']['graph-behavior'])
    env.prepared['record'] = env.record


@pytest.mark.asyncio
async def test_unhandled_child_event_bubbles_to_configured_parent_once(graph_env):
    env = graph_env
    same_pose_parent_handler(env)
    await run(env)
    assert env.state['pose'] == 'idle'
    event = env.event(event_id='parent-signal', values={'detected': False})
    intent = active_event_intent(env.card['unit_id'], event, env.state)
    assert intent['matched'] and intent['resume_depth'] == 0
    prepared, context, _ = prepare_event_resume(intent, env.context)
    result = await run(env, prepared, context)
    assert result['behavior_graph_finished'] and result['node_id'] == 'done'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']
    duplicate = active_event_intent(env.card['unit_id'], event, env.state)
    assert duplicate['matched'] and duplicate['replayed']


@pytest.mark.asyncio
async def test_perception_demand_includes_active_parent_handlers(graph_env):
    env = graph_env
    same_pose_parent_handler(env)
    await run(env)
    demand = active_observations(env.card['unit_id'], env.state)
    assert any(item['teaching_id'] == 'child-behavior'
               and item['definition']['trigger']['where']['detected'] is True for item in demand)
    assert any(item['teaching_id'] == 'graph-behavior'
               and item['definition']['trigger']['where']['detected'] is False for item in demand)


@pytest.mark.asyncio
async def test_child_handler_wins_over_parent_for_same_event(graph_env):
    env = graph_env
    same_pose_parent_handler(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records']['graph-behavior']['definition']['graph']['transitions'][-1]['trigger']['where']['detected'] = True
        env.record = deepcopy(data['records']['graph-behavior'])
    env.prepared['record'] = env.record
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    assert intent['resume_depth'] == 1
    prepared, context, _ = prepare_event_resume(intent, env.context)
    result = await run(env, prepared, context)
    assert result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP', 'DOWN', 'UP']


@pytest.mark.asyncio
async def test_unknown_child_action_retains_original_frame_and_does_not_dispatch_again(graph_env):
    env = graph_env
    hierarchy(env)
    calls = []
    async def unknown(*args):
        calls.append(args)
        return {'result': 'unknown', 'task_id': 'child-original'}
    first = await run(env, execute=unknown)
    assert first['result'] == 'unknown' and len(first['behavior_path']) == 2
    replay = await run(env, execute=unknown)
    assert replay['replayed'] and len(calls) == 1


@pytest.mark.asyncio
async def test_child_decision_skip_consumes_event_without_bubbling_to_parent(graph_env, monkeypatch):
    env = graph_env
    same_pose_parent_handler(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        child = data['records']['child-behavior']['definition']['graph']
        child['transitions'][1]['conditions'] = [{'field': 'pose', 'op': 'eq', 'value': 'active'}]
        child['decisions'] = [{'source': 'waiting', 'trigger': deepcopy(child['transitions'][1]['trigger']),
                               'mode': 'conditions', 'instructions': ''}]
        data['records']['graph-behavior']['definition']['graph']['transitions'][-1]['trigger']['where']['detected'] = True
        env.record = deepcopy(data['records']['graph-behavior'])
    env.prepared['record'] = env.record
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    assert intent['resume_depth'] == 1
    prepared, context, _ = prepare_event_resume(intent, env.context)
    result = await run(env, prepared, context)
    assert result['choice'] == 'skip'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']


@pytest.mark.asyncio
async def test_autonomous_root_policy_authorizes_exact_child_chain(graph_env):
    from cloud.agents.common.training.responses.service import save
    env = graph_env
    hierarchy(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records']['child-behavior']['loaded_revision'] = 1
    session = {'session_id': 'editor', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}
    policy = save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': 'Composite response', 'definition': {
            'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
            'mode': 'fixed', 'candidates': [{'teaching_id': 'graph-behavior', 'revision': 1}]}}, session)['policy']
    occurrence = env.event(event_id='root-start', values={'detected': False})
    automatic = replace(env.context, origin_kind='agent_autonomous', actor='visitor',
        response_policy_id=policy['policy_id'], response_policy_revision=1, trigger_event=occurrence)
    prepared = {**env.prepared, 'response_policy_id': policy['policy_id'],
                'response_policy_revision': 1, 'trigger_event': occurrence}
    first = await run(env, prepared, automatic)
    assert first['behavior_graph_waiting'] and [call[0] for call in env.calls] == ['UP']
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    resumed, trusted, _ = prepare_event_resume(intent, automatic)
    result = await run(env, resumed, trusted)
    assert result['result'] == 'ok' and result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']


@pytest.mark.asyncio
async def test_current_child_version_change_cannot_resume_under_old_root(graph_env):
    env = graph_env
    hierarchy(env)
    await run(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        row = data['records']['child-behavior']
        row['history'].append({key: deepcopy(value) for key, value in row.items() if key != 'history'})
        row['revision'] += 1
    assert active_event_intent(env.card['unit_id'], env.event(), env.state) is None
    assert [call[0] for call in env.calls] == ['UP']


@pytest.mark.asyncio
async def test_stale_resume_position_cannot_restore_an_unrelated_frame(graph_env):
    env = graph_env
    hierarchy(env)
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    prepared, context, _ = prepare_event_resume(intent, env.context)
    prepared['graph_resume_position']['node'] = 'different-stage'
    result = await run(env, prepared, context)
    assert result['result'] == 'blocked' and result['error'] == 'behavior_event_context_changed'
    assert [call[0] for call in env.calls] == ['UP']


def test_call_only_behavior_retains_external_timer_normalization(graph_env):
    from cloud.agents.common.training.responses.validation import validate_policy_definition
    env = graph_env
    hierarchy(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        graph = data['records']['graph-behavior']['definition']['graph']
        graph['nodes'] = graph['nodes'][:2]
        graph['terminals'] = ['returned']
        graph['transitions'] = graph['transitions'][:1]
    records = store.list_records(env.card['unit_id'], space_id='main')
    checked = validate_policy_definition({'trigger': {'event_id': 'system.timer',
        'where': {'kind': 'daily', 'time': '08:00'}}, 'mode': 'fixed',
        'candidates': [{'teaching_id': 'graph-behavior', 'revision': 1}]}, records, env.catalog)
    assert checked['trigger']['where']['timezone'] == 'Asia/Shanghai'


@pytest.mark.asyncio
async def test_parent_start_event_matches_child_entry_once_without_reusing_later_wait(graph_env):
    from cloud.agents.common.training.responses.service import save
    env = graph_env
    hierarchy(env)
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': True}}
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records']['graph-behavior']['definition']['graph']['transitions'][0]['trigger'] = deepcopy(trigger)
        data['records']['child-behavior']['definition']['graph']['transitions'][0]['trigger'] = deepcopy(trigger)
        data['records']['child-behavior']['loaded_revision'] = 1
        env.record = deepcopy(data['records']['graph-behavior'])
    env.prepared['record'] = env.record
    configured = save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '进入后直接回应', 'definition': {
            'trigger': trigger, 'mode': 'fixed',
            'candidates': [{'teaching_id': 'graph-behavior', 'revision': 1}]}},
        {'session_id': 'entry-editor', 'actor': 'admin', 'space_id': 'main',
         'expires_at': time.time() + 300})['policy']
    occurrence = env.event(event_id='start-and-enter')
    context = replace(env.context, origin_kind='agent_autonomous', actor='visitor',
        response_policy_id=configured['policy_id'], response_policy_revision=1, trigger_event=occurrence)
    prepared = {**env.prepared, 'response_policy_id': configured['policy_id'],
                'response_policy_revision': 1, 'trigger_event': occurrence}
    first = await run(env, prepared, context)
    assert first['behavior_graph_waiting'] and first['node_id'] == 'waiting'
    assert [call[0] for call in env.calls] == ['UP']
    assert env.calls[0][2].training_graph_event['event_id'] == occurrence['event_id']
    duplicate = active_event_intent(env.card['unit_id'], occurrence, env.state)
    assert duplicate['matched'] and duplicate['replayed']
    assert [call[0] for call in env.calls] == ['UP']
    intent = active_event_intent(env.card['unit_id'], env.event(event_id='next-real-event'), env.state)
    resumed, trusted, _ = prepare_event_resume(intent, context)
    result = await run(env, resumed, trusted)
    assert result['behavior_graph_finished'] and [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']
