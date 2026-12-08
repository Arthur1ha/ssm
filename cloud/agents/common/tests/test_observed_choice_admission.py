"""An admitted visual choice stays bound to its original run and live source."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training.graph_decision_checks import branch_graph
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401
from cloud.space.execution import current_context


@pytest.fixture
def observed_choice(graph_env, monkeypatch):
    env = graph_env
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': True}}
    branch_graph(env, trigger=trigger)
    clock = [time.time()]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    event = env.event(deadline=clock[0] + 30)
    calls = []
    current_checks = []
    valid = [True]
    receipt = {'event_id': event['event_id'], 'deadline': event['deadline'],
        'training_graph_run_id': 'whole-graph', 'training_ref': env.record['teaching_id'],
        'training_revision': env.record['revision'], 'session_id': env.context.session_id,
        'goal_revision': 0, 'device_epoch': env.state['epoch'],
        'camera_session_id': 'camera-1', 'frame_id': 10, 'captured_at': clock[0]}

    async def choose(*args):
        trusted = current_context()
        assert trusted.actor == 'visitor' and trusted.persist is False
        assert trusted.session_id == env.context.session_id
        assert trusted.training_graph_run_id == 'whole-graph'
        assert trusted.training_ref == env.record['teaching_id']
        assert trusted.training_graph_event == event
        calls.append(trusted)
        clock[0] += 6
        return {'choice': 'select', 'teaching_id': 'other', 'reason': '依据当次观察',
                'evidence_refs': [], 'observation_receipt': deepcopy(receipt)}

    def source_current(observation, occurrence, snapshot):
        current_checks.append((deepcopy(observation), deepcopy(occurrence)))
        return valid[0]

    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._select_branch', choose)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *_: None)
    monkeypatch.setattr('cloud.agents.go2.workflows.response_observation.response_observation_current', source_current)
    return env, event, receipt, clock, calls, current_checks, valid


async def test_observation_admission_keeps_original_time_and_rechecks_before_action(observed_choice):
    env, event, receipt, clock, choices, checks, valid = observed_choice
    original = deepcopy(event)
    result = await run(env, context=replace(env.context, trigger_event=event))
    assert result['result'] == 'ok' and result['behavior_graph_finished'], result
    assert len(env.calls) == len(choices) == 1
    assert len(checks) >= 2
    assert event == original and checks[-1][1] == original
    assert result['decision']['observation_receipt']['captured_at'] == receipt['captured_at']
    assert clock[0] - event['ts'] == 6
    replay = await run(env)
    assert replay['replayed'] and len(env.calls) == len(choices) == 1


@pytest.mark.parametrize('field', ['event_id', 'deadline', 'training_graph_run_id', 'training_ref',
                                  'training_revision', 'session_id', 'goal_revision', 'device_epoch'])
async def test_observation_receipt_cannot_cross_choice_scope(observed_choice, field):
    env, event, receipt, _, choices, checks, _ = observed_choice
    receipt[field] = 999 if isinstance(receipt[field], (int, float)) else 'other'
    result = await run(env, context=replace(env.context, trigger_event=event))
    assert result['result'] == 'blocked' and result['error'] == 'behavior_observation_expired'
    assert len(choices) == 1 and not env.calls
    assert not checks


async def test_live_source_loss_after_selection_blocks_physical_dispatch(observed_choice, monkeypatch):
    env, event, _, _, choices, checks, valid = observed_choice
    original = env.execute

    async def dispatch(action, params, trusted, request_id):
        # Simulate a source/connection change after the workflow's preflight;
        # the final device boundary still sees the graph's server-owned guard.
        valid[0] = False
        from cloud.go2.dispatch_guard import validate_semantic_dispatch
        try:
            validate_semantic_dispatch(action, env.state, context=trusted, admit=True)
        except ValueError as exc:
            return {'result': 'blocked', 'error': str(exc)}
        return await original(action, params, trusted, request_id)

    result = await run(env, context=replace(env.context, trigger_event=event), execute=dispatch)
    assert result['result'] == 'blocked' and result['error'] == 'semantic_observation_expired'
    assert len(choices) == 1 and not env.calls and len(checks) >= 3


async def test_observation_failure_never_reaches_an_executor(observed_choice):
    env, event, _, _, choices, checks, valid = observed_choice
    valid[0] = False
    result = await run(env, context=replace(env.context, trigger_event=event))
    assert result['result'] == 'blocked' and result['error'] == 'behavior_observation_expired'
    assert len(choices) == 1 and not env.calls and len(checks) == 1


async def test_original_deadline_still_blocks_a_slow_observed_choice(observed_choice):
    env, event, receipt, clock, choices, checks, valid = observed_choice
    event['deadline'] = receipt['deadline'] = clock[0] + 5
    result = await run(env, context=replace(env.context, trigger_event=event))
    assert result['result'] == 'blocked' and result['error'] == 'behavior_observation_expired'
    assert len(choices) == 1 and not env.calls and not checks


async def test_observation_guard_reaches_referenced_behavior_first_dispatch(observed_choice, monkeypatch):
    env, event, _, _, _, checks, valid = observed_choice
    from cloud.agents.common.training import store
    from cloud.agents.common.training.policy import validate_definition
    child = deepcopy(env.record)
    child['teaching_id'], child['name'] = 'observed-child', 'observed child'
    child['definition'] = validate_definition({
        'steps': deepcopy(env.record['definition']['graph']['transitions'][0]['steps']),
        'origins': ['user_delegated', 'agent_autonomous'], 'reusable': True}, env.catalog)
    store.commit(child, expected_revision=0, proposal_id='observed-child')
    definition = deepcopy(env.record['definition'])
    edge = definition['graph']['transitions'][1]
    edge['steps'] = []
    edge['behavior'] = {'teaching_id': child['teaching_id'], 'completion': 'finish'}
    definition = validate_definition(definition, env.catalog)
    env.record['definition'] = env.prepared['record']['definition'] = definition
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
    original = env.execute

    async def dispatch(action, params, trusted, request_id):
        valid[0] = False
        from cloud.go2.dispatch_guard import validate_semantic_dispatch
        try:
            validate_semantic_dispatch(action, env.state, context=trusted, admit=True)
        except ValueError as exc:
            return {'result': 'blocked', 'error': str(exc)}
        return await original(action, params, trusted, request_id)

    result = await run(env, context=replace(env.context, trigger_event=event), execute=dispatch)
    assert result['result'] == 'blocked' and result['error'] == 'semantic_observation_expired', result
    assert not env.calls and len(checks) >= 4
