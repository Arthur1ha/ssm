"""Offline source projection checks; no models, device or runtime files."""
from copy import deepcopy
import json

import pytest

from cloud.cards.registry import CardRegistry
from cloud.space.events import extract_lamp_action_events, extract_snapshot_events


def card(unit='lamp'):
    return {'unit_id': unit, 'skills': [{'params_schema': {'properties': {
        key: {'type': 'integer'} for key in ('r', 'g', 'b', 'brightness')}}}],
        'state_machine': {'regions': [{'state_field': 'ism',
            'states': ['OFF', 'ON', 'BLINKING'], 'transitions': [
                {'action': action} for action in ('SET_STEADY', 'TURN_OFF', 'BLINK')]}]}}


def state(ism='OFF', **extra):
    return {'ism': ism, 'r': 0, 'g': 0, 'b': 0, 'brightness': 0, 'ts': 100,
            **extra}


def delta(before, after, source=None):
    return {'unit_id': (source or card())['unit_id'], 'card': source or card(),
            'previous': before, 'current': after, 'received_at': 100, 'baseline': False}


def test_registry_returns_only_accepted_deltas_and_first_live_is_baseline():
    registry = CardRegistry()
    registry._cards['lamp'] = card()
    topic = 'ssm/agents/lamp/state'
    retained = registry.handle_message(topic, json.dumps(state()), retained=True)
    assert retained['baseline'] is True
    first_live = registry.handle_message(topic, json.dumps(state('ON', r=20)), received_at=100)
    assert first_live['baseline'] is True
    assert extract_snapshot_events(first_live, now=100) == []
    change = registry.handle_message(topic, json.dumps(state('BLINKING', r=20)), received_at=100)
    assert change['baseline'] is False
    assert change['previous']['ism'] == 'ON'
    assert change['current']['ism'] == 'BLINKING'
    assert [event['id'] for event in extract_snapshot_events(change, now=100)] == ['device.state_changed']
    # Mutating returned deltas must not mutate authoritative registry facts.
    change['current']['ism'] = 'OFF'
    assert registry._states['lamp']['ism'] == 'BLINKING'


@pytest.fixture
def first_command():
    effective = {'r': 202, 'g': 94, 'b': 255, 'brightness': 30}
    before = state(ts=80, task_id='old_task')
    current = state('ON', **effective, ts=100, task_id='new_task')
    change = {**delta(before, current), 'baseline': True}
    reservation = {'unit_id': 'lamp', 'task_id': 'new_task', 'action': 'SET_STEADY',
                   'created_at': 100.2, 'training': {'effective_params': effective}}
    change['received_at'] = 100.5
    return change, reservation


@pytest.mark.parametrize('action,ism,effective,output', [
    ('SET_STEADY', 'ON', {'r': 202, 'g': 94, 'b': 255, 'brightness': 30},
     {'r': 202, 'g': 94, 'b': 255, 'brightness': 30}),
    ('TURN_OFF', 'OFF', {}, {'r': 0, 'g': 0, 'b': 0, 'brightness': 0}),
    ('BLINK', 'BLINKING', {'r': 202, 'g': 94, 'b': 255, 'count': 0},
     {'r': 202, 'g': 94, 'b': 255, 'count': 0, 'brightness': 255}),
])
def test_new_command_output_can_be_first_live_change(first_command, action, ism, effective, output):
    change, reservation = first_command
    change['previous'] = state('ON', r=255, brightness=30, ts=80, task_id='old_task')
    change['current'].update(ism=ism, **output)
    reservation.update(action=action, training={'effective_params': effective})
    events = extract_snapshot_events(change, reservation=reservation, live_since=90, now=100.5,
                                     cause={'goal_revision': 7})
    color = next(item for item in events if item['values'].get('parameter') == 'color')
    assert color['source_request_id'] == 'new_task'
    assert color['goal_revision'] == 7
    assert color['ts'] == 100
    assert color['values'] == {'parameter': 'color', **{
        key: output[key] for key in ('r', 'g', 'b')}}
    assert change['baseline'] is True  # Projection never changes registry facts.


@pytest.mark.parametrize('case', [
    'retained', 'no_previous', 'same_task', 'other_task', 'other_unit',
    'old_task', 'before_dispatch', 'future_dispatch', 'epoch_changed',
    'unchanged_output', 'wrong_color', 'wrong_state', 'wrong_brightness',
    'unknown_effective', 'missing_effective_channel', 'failed_command',
    'historical_receipt', 'completed_task', 'executing_task',
    'stale_snapshot', 'stale_delivery', 'no_lifetime',
])
def test_initial_sync_and_unproven_command_output_never_trigger(first_command, case):
    change, reservation = first_command
    live_since = 90
    if case == 'retained':
        change['received_at'] = None
    elif case == 'no_previous':
        change['previous'] = {}
    elif case == 'same_task':
        change['previous']['task_id'] = 'new_task'
    elif case == 'other_task':
        reservation['task_id'] = 'unrelated'
    elif case == 'other_unit':
        reservation['unit_id'] = 'unrelated'
    elif case == 'old_task':
        reservation['created_at'] = 89
    elif case == 'before_dispatch':
        change['current']['ts'] = 99
    elif case == 'future_dispatch':
        reservation['created_at'] = 101
    elif case == 'epoch_changed':
        change['current']['epoch'] = 'new_connection'
    elif case == 'unchanged_output':
        change['previous'] = {**change['current'], 'task_id': 'old_task', 'ts': 80}
    elif case == 'wrong_color':
        change['current']['r'] = 20
    elif case == 'wrong_state':
        change['current']['ism'] = 'BLINKING'
    elif case == 'wrong_brightness':
        change['current']['brightness'] = 31
    elif case == 'unknown_effective':
        reservation['training']['effective_params'] = None
    elif case == 'missing_effective_channel':
        reservation['training']['effective_params'].pop('brightness')
    elif case == 'failed_command':
        reservation['result'] = {'result': 'error', 'ts': 100}
    elif case == 'historical_receipt':
        reservation['result'] = {'result': 'ok', 'ts': 80}
    elif case == 'completed_task':
        reservation['result'] = {'result': 'ok', 'ts': 100}
    elif case == 'executing_task':
        reservation['result'] = {'result': 'executing', 'ts': 100}
    elif case == 'stale_snapshot':
        change['current']['ts'] = 94
    elif case == 'stale_delivery':
        change['received_at'] = 94
    elif case == 'no_lifetime':
        live_since = None
    assert extract_snapshot_events(change, reservation=reservation,
                                   live_since=live_since, now=100.5) == []


def test_registry_rejects_old_versions_and_equal_version_fact_changes():
    registry = CardRegistry()
    registry._cards['go2'] = card('go2')
    topic = 'ssm/agents/go2/state'
    snapshot = state('ON', state_schema_version=2, epoch='one', revision=2)
    registry.handle_message(topic, json.dumps(snapshot), received_at=100)
    assert registry.handle_message(topic, json.dumps({**snapshot, 'revision': 1}), received_at=100) is None
    assert registry.handle_message(topic, json.dumps({**snapshot, 'ism': 'OFF'}), received_at=100) is None
    heartbeat = registry.handle_message(topic, json.dumps(snapshot), received_at=100)
    assert extract_snapshot_events(heartbeat, now=100) == []
    replacement = registry.handle_message(topic, json.dumps({**snapshot, 'epoch': 'two', 'revision': 0}), received_at=100)
    assert replacement['baseline'] is True
    assert registry.handle_message(topic, json.dumps({**snapshot, 'revision': 99}), received_at=100) is None


def test_same_state_color_and_brightness_changes_remain_visible_events():
    before = state('ON', r=255, brightness=30)
    after = state('ON', b=255, brightness=40, task_id='exact_color_task')
    events = extract_snapshot_events(delta(before, after), now=100)
    assert [item['values'] for item in events] == [
        {'parameter': 'color', 'r': 0, 'g': 0, 'b': 255},
        {'parameter': 'brightness', 'brightness': 40}]
    assert all(item['id'] == 'device.parameter_changed' for item in events)
    assert all(item['source_request_id'] == 'exact_color_task' for item in events)
    assert extract_snapshot_events(delta(after, after), now=100) == []


def test_late_or_unknown_state_cannot_become_a_fresh_event():
    change = delta(state(), state('ON', ts=90))
    assert extract_snapshot_events(change, now=100) == []
    change = delta(state(), state('ON'))
    change['received_at'] = 90
    assert extract_snapshot_events(change, now=100) == []
    assert extract_snapshot_events(delta(state(), state('invented')), now=100) == []


def test_action_stages_keep_original_request_parameters_and_physical_evidence():
    source = {'unit_id': 'go2', 'skills': [], 'state_machine': {'regions': [
        {'state_field': 'body_state', 'states': ['standing'],
         'transitions': [{'action': 'Dance1'}]}]}}
    before = {'epoch': 'dog', 'revision': 1, 'ts': 100, 'pending_action': None}
    pending = {'command': 'Dance1', 'request_id': 'native_dance', 'params': {},
               'phase': 'accepted', 'started_at': 100}
    after = {**before, 'revision': 2, 'pending_action': pending}
    assert extract_snapshot_events(delta(before, after, source), now=100) == []
    pending = {**pending, 'phase': 'executing', 'motion_observed': True}
    executing = {**after, 'pending_action': pending}
    events = extract_snapshot_events(delta(before, executing, source), now=100)
    assert len(events) == 1
    assert events[0]['id'] == 'device.action_started'
    assert events[0]['source_request_id'] == 'native_dance'
    assert events[0]['values'] == {'action': 'Dance1', 'params': {}}
    assert events[0]['causal_chain'] == [{'unit_id': 'go2', 'action': 'Dance1', 'params': {}}]
    executing['pending_action']['goal_revision'] = 7
    assert extract_snapshot_events(delta(before, executing, source), now=100)[0]['goal_revision'] == 7
    no_params = deepcopy(executing)
    no_params['pending_action'].pop('params')
    assert extract_snapshot_events(delta(before, no_params, source), now=100) == []
    completed = {**executing, 'revision': 3, 'pending_action': None, 'last_action': {
        **pending, 'phase': 'completed', 'result': 'ok',
        'confirmation': 'joint_posture', 'finished_at': 100}}
    assert [item['id'] for item in extract_snapshot_events(delta(executing, completed, source), now=100)] == ['device.action_completed']
    completed['last_action']['confirmation'] = 'sport_rpc'
    assert extract_snapshot_events(delta(executing, completed, source), now=100) == []


def test_body_completion_state_inherits_only_its_current_request_effect():
    source = {'unit_id': 'go2', 'skills': [], 'state_machine': {'regions': [
        {'state_field': 'body_state', 'states': ['standing', 'sitting'],
         'transitions': [{'action': 'Sit'}]}]}}
    before = {'epoch': 'dog', 'revision': 1, 'ts': 100, 'body_state': None}
    pending = {'command': 'Sit', 'request_id': 'native_sit', 'params': {},
               'goal_revision': 7, 'motion_observed': True}
    after = {**before, 'revision': 2, 'body_state': 'sitting',
             'body_confirmation': 'observed', 'body_telemetry_fresh': True,
             'pending_action': pending}
    event = extract_snapshot_events(delta(before, after, source), now=100)[0]
    assert event['goal_revision'] == 7
    assert event['source_request_id'] == 'native_sit'
    assert event['causal_chain'] == [{'unit_id': 'go2', 'action': 'Sit', 'params': {}}]
    # A retained last action from another request must not claim a new pose.
    after.update(pending_action=None, last_action={**pending, 'command': 'Dance1'})
    event = extract_snapshot_events(delta(before, after, source), now=100)[0]
    assert event['causal_chain'] == []
    assert 'goal_revision' not in event


def test_life_state_uses_only_the_exact_commit_cause_and_changed_fields():
    from cloud.go2.state import Go2State
    from cloud.agents.common.training.events import training_event_scope
    from cloud.space.execution import ExecutionContext, use_context
    runtime = Go2State()
    runtime.commit('baseline', connection_state='online', activity_state='rest')
    before = {**runtime.snapshot(), 'ts': 100}
    cause = {'id': 'device.state_changed', 'event_id': 'lamp-event', 'ts': 100,
             'deadline': 105, 'source_unit_id': 'lamp', 'values': {'state_field': 'ism', 'value': 'ON'}}
    with use_context(ExecutionContext('automatic', 'visitor', False, origin_kind='agent_autonomous', goal_revision=7)):
        with training_event_scope(cause, unit_id='go2', action='LIFE', params={'action': 'wake'}):
            runtime.commit('wake', activity_state='active')
    after = {**runtime.snapshot(), 'ts': 100}
    source = {'unit_id': 'go2', 'skills': [], 'state_machine': {'regions': [
        {'state_field': 'activity_state', 'states': ['active', 'rest'], 'transitions': []}]}}
    event = extract_snapshot_events(delta(before, after, source), now=100)[0]
    assert event['parent_event_id'] == 'lamp-event'
    assert event['goal_revision'] == 7
    assert event['causal_chain'] == [{'unit_id': 'go2', 'action': 'LIFE', 'params': {'action': 'wake'}}]
    # A later commit cannot attribute an unrelated field change to old cause.
    unrelated = deepcopy(after)
    unrelated['last_transition']['changed_fields'] = ['life_state']
    assert extract_snapshot_events(delta(before, unrelated, source), now=100)[0]['causal_chain'] == []
    unrelated['last_transition'] = {**after['last_transition'], 'revision': after['revision'] - 1}
    assert extract_snapshot_events(delta(before, unrelated, source), now=100)[0]['causal_chain'] == []


def test_coalesced_body_completion_preserves_exact_request_cause_without_history_guess():
    source = {'unit_id': 'go2', 'skills': [], 'state_machine': {'regions': [
        {'state_field': 'body_state', 'states': ['standing', 'sitting'],
         'transitions': [{'action': 'Sit'}]}]}}
    pending = {'command': 'Sit', 'request_id': 'native_sit', 'params': {},
               'goal_revision': 7, 'target_state': 'sitting'}
    before = {'epoch': 'dog', 'revision': 1, 'ts': 100, 'body_state': None,
              'pending_action': pending, 'last_action': None}
    after = {**before, 'revision': 2, 'body_state': 'sitting',
             'body_confirmation': 'observed', 'body_telemetry_fresh': True,
             'pending_action': None, 'last_action': {
                 **pending, 'phase': 'completed', 'result': 'ok',
                 'confirmation': 'joint_posture', 'finished_at': 100},
             'last_transition': {'revision': 2, 'changed_fields': ['life_state']}}
    events = extract_snapshot_events(delta(before, after, source), now=100)
    body = next(event for event in events if event['id'] == 'device.state_changed')
    assert body['source_request_id'] == 'native_sit'
    assert body['goal_revision'] == 7
    assert body['causal_chain'] == [{'unit_id': 'go2', 'action': 'Sit', 'params': {}}]
    unrelated = deepcopy(before)
    unrelated['pending_action']['request_id'] = 'another_request'
    body = next(event for event in extract_snapshot_events(delta(unrelated, after, source), now=100)
                if event['id'] == 'device.state_changed')
    assert body['causal_chain'] == []


def test_direct_life_action_seeds_its_exact_effect():
    from cloud.go2.state import Go2State
    from cloud.space.execution import ExecutionContext, use_context
    runtime = Go2State()
    runtime.commit('baseline', activity_state='rest')
    before = {**runtime.snapshot(), 'ts': 100}
    with use_context(ExecutionContext('user', 'visitor', False, goal_revision=7)):
        runtime.commit('wake', activity_state='active')
    after = {**runtime.snapshot(), 'ts': 100}
    source = {'unit_id': 'go2', 'skills': [], 'state_machine': {'regions': [
        {'state_field': 'activity_state', 'states': ['active', 'rest'], 'transitions': []}]}}
    event = extract_snapshot_events(delta(before, after, source), now=100)[0]
    assert event['goal_revision'] == 7
    assert event['causal_chain'] == [{'unit_id': 'go2', 'action': 'LIFE', 'params': {'action': 'wake'}}]


@pytest.mark.parametrize('params,first,second,expected', [
    ({'r': 0, 'g': 0, 'b': 255, 'count': 0}, {}, {'result': 'ok'}, ['device.action_started']),
    ({'r': 128, 'g': 0, 'b': 128, 'count': 3}, {}, {'result': 'executing'}, ['device.action_started']),
    ({'r': 128, 'g': 0, 'b': 128, 'count': 3}, {'result': 'executing'}, {'result': 'ok'}, ['device.action_completed']),
])
def test_lamp_receipt_phases_preserve_exact_effective_color(params, first, second, expected):
    reservation = {'unit_id': 'lamp', 'task_id': 'task_one', 'action': 'BLINK', 'params': params}
    result = {'unit_id': 'lamp', 'task_id': 'task_one', 'ts': 100, **second}
    events = extract_lamp_action_events(reservation, first, result, now=100)
    assert [item['id'] for item in events] == expected
    assert events[0]['values'] == {'action': 'BLINK', 'params': params}
    assert extract_lamp_action_events(reservation, result, result, now=100) == []
    another = {**reservation, 'task_id': 'task_two'}
    again = extract_lamp_action_events(another, first, {**result, 'task_id': 'task_two'}, now=100)
    assert again[0]['event_id'] != events[0]['event_id']


def test_historical_receipts_and_another_tasks_result_cannot_trigger():
    reservation = {'unit_id': 'lamp', 'task_id': 'one', 'action': 'TURN_OFF', 'params': {}}
    result = {'unit_id': 'lamp', 'task_id': 'one', 'result': 'ok', 'ts': 90}
    assert extract_lamp_action_events(reservation, {}, result, now=100) == []
    assert extract_lamp_action_events(reservation, {}, {**result, 'ts': 100, 'task_id': 'two'}, now=100) == []


def test_lamp_wire_defaults_and_original_steady_preflight_resolve_effective_params():
    result = {'unit_id': 'lamp', 'task_id': 'one', 'result': 'ok', 'ts': 100}
    reservation = {'unit_id': 'lamp', 'task_id': 'one', 'action': 'BLINK', 'params': {'count': 0}}
    event = extract_lamp_action_events(reservation, {}, result, now=100)[0]
    assert event['values']['params'] == {'r': 255, 'g': 255, 'b': 255, 'count': 0}
    assert event['causal_chain'] == [{'unit_id': 'lamp', 'action': 'BLINK',
                                     'params': {'r': 255, 'g': 255, 'b': 255, 'count': 0}}]
    reservation.update(action='SET_STEADY', params={})
    assert extract_lamp_action_events(reservation, {}, result, now=100) == []
    effective = {'r': 31, 'g': 42, 'b': 53, 'brightness': 30}
    reservation['training'] = {'effective_params': effective, 'goal_revision': 8}
    events = extract_lamp_action_events(reservation, {}, result, now=100)
    assert all(event['values']['params'] == effective for event in events)
    assert all(event['goal_revision'] == 8 for event in events)


def test_event_cause_is_copied_from_original_task_only():
    cause = {'event_id': 'source_event', 'root_event_id': 'original_event', 'goal_revision': 7,
             'causal_chain': [{'unit_id': 'lamp', 'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}]}
    reservation = {'unit_id': 'lamp', 'task_id': 'task_one', 'action': 'BLINK',
                   'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0},
                   'training': {'trigger_event': cause}}
    result = {'unit_id': 'lamp', 'task_id': 'task_one', 'ts': 100, 'result': 'ok'}
    event = extract_lamp_action_events(reservation, {}, result, now=100)[0]
    assert event['root_event_id'] == 'original_event'
    assert event['parent_event_id'] == 'source_event'
    assert event['goal_revision'] == 7
    assert event['causal_chain'] == cause['causal_chain']
    event['causal_chain'][0]['params']['r'] = 255
    assert cause['causal_chain'][0]['params']['r'] == 0


def test_reservation_metadata_rejects_untrusted_ids_and_exposes_only_original_task(tmp_path, monkeypatch):
    from cloud.esp32 import physical_tasks
    directory = tmp_path / 'physical'
    monkeypatch.setattr(physical_tasks, 'PHYSICAL_TASKS_DIR', directory)
    for value in (None, 5, '../other', 'bad!'):
        assert physical_tasks.reservation_metadata(value) is None
    assert not directory.exists()
    physical_tasks.reserve('task_one', unit_id='lamp', session_id='test_session',
        action='BLINK', params={'count': 0}, training={'goal_revision': 7})
    metadata = physical_tasks.reservation_metadata('task_one')
    assert metadata['task_id'] == 'task_one'
    assert metadata['params'] == {'count': 0}
    assert metadata['training'] == {'goal_revision': 7}
    assert 'request_fingerprint' not in metadata
    assert 'request_params' not in metadata
