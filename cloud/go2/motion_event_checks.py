"""Fresh motion observations use the original teaching Graph and permissions."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from itertools import count
import time

import pytest

from cloud.go2 import training_events as events
from cloud.go2.training_event_checks import listener, flush
from cloud.agents.common.training.catalog import catalog_for, capability_matches
from cloud.agents.common.training.policy import validate_definition


@pytest.fixture
def motion(listener, monkeypatch):
    adapter, robot, snapshot, drive, calls = listener
    robot._odom_session_id = 'camera'
    goals = SimpleNamespace(current=lambda: {'revision': 7}, is_current=lambda value: value == 7)
    monkeypatch.setattr(events, 'get_goal_registry', lambda: goals)
    monkeypatch.setattr('cloud.space.user_goals.get_goal_registry', lambda: goals)
    records = events.list_records('go2')
    adapter._test_policies[0]['definition']['trigger'] = {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Thumb_Up'}}
    return adapter, calls, records, snapshot


def sample(index=1, *, gesture='Thumb_Up', fired=True, **overrides):
    return {'frame_id': index, 'source_frame_id': index, 'camera_session_id': 'camera',
            'goal_revision': 7, 'ts': time.time() - .05,
            'observations': {'vision.hand_gesture': None if gesture is None else {'gesture': gesture}},
            'events': [{'event_id': 'vision.hand_gesture', 'values': {'gesture': gesture}}] if fired else [],
            **overrides}


def posture_sample(index=1, *, posture='standing', fired=True, **overrides):
    return sample(index,
                  observations={'vision.body_posture': {
                      'postures': [posture] if posture else [], 'body': posture, 'arms': None}},
                  events=[{'event_id': 'vision.body_posture', 'values': {'posture': posture}}]
                  if fired else [], **overrides)


async def drain(adapter):
    for worker in adapter._motion_listeners:
        await flush(worker)


async def test_motion_uses_original_graph_and_exact_predicate(motion):
    adapter, calls, _, _ = motion
    adapter.on_motion_frame(sample())
    await drain(adapter)
    assert len(calls) == 1, [(worker.last_result, worker.last_trigger) for worker in adapter._motion_listeners]
    context = calls[0][2]
    assert context.goal_revision == 7 and context.actor == 'visitor'
    assert context.trigger_observation_id == 'vision.hand_gesture'
    adapter.on_motion_frame(sample(2, fired=False))
    await drain(adapter)
    assert len(calls) == 1
    other = next(worker for worker in adapter._motion_listeners
                 if worker.values == {'gesture': 'Closed_Fist'})
    assert not other.allows(context)


async def test_no_candidate_trace_explains_body_state_gate(motion):
    adapter, calls, _, snapshot = motion
    snapshot['body_state'] = 'sitting'
    adapter.on_motion_frame(sample())
    await drain(adapter)
    worker = next(item for item in adapter._motion_listeners if item.values == {'gesture': 'Thumb_Up'})
    assert calls == []
    assert worker.last_trigger['status'] == 'not_selected'
    assert worker.last_trigger['decision']['reason'] == 'response_no_available_behavior'
    assert worker.last_trigger['body_state'] == 'sitting'
    assert worker.last_trigger['unavailable'][0]['reasons'] == [{'code': 'source_state_unavailable'}]


def test_sibling_coordination_cannot_reuse_a_revoked_predicates_epoch(motion, monkeypatch):
    adapter, _, _, _ = motion
    standing, raised = [next(worker for worker in adapter._motion_listeners
                              if worker.values == {'posture': value})
                         for value in ('standing', 'both_hands_raised')]
    adapter._motion_listeners = [standing, raised]
    monkeypatch.setattr(events, '_MOTION_GENERATIONS', count(1))
    standing.interrupt()
    raised.interrupt()
    for worker in (standing, raised):
        worker._presence = True
        worker._frame_ts = time.time()
    # Repeated person/identity teachings revoke both simultaneous body facts.
    for _ in range(5):
        adapter._interrupt_other_observers()
    captured = []
    monkeypatch.setattr(raised, '_start', lambda event, context: captured.append(context))
    raised._submit(time.time(), 'source', goal_revision=7)
    old_context = captured[0]
    raised.interrupt()
    assert not raised.allows(old_context)
    assert not standing.allows(old_context)
    assert not adapter.allows(old_context)


def test_same_frame_body_actions_have_distinct_task_identities(motion, monkeypatch):
    adapter, _, _, _ = motion
    captured = []
    now = time.time()
    for value in ('standing', 'crouch_to_stand'):
        worker = next(item for item in adapter._motion_listeners if item.values == {'posture': value})
        monkeypatch.setattr(worker, '_start', lambda event, context: captured.append(event['event_id']))
        worker._submit(now, 'camera:1', goal_revision=7)
    assert len(captured) == len(set(captured)) == 2


@pytest.mark.parametrize('overrides', [
    {'goal_revision': 6}, {'camera_session_id': 'retired'}, {'ts': time.time() - 10},
    {'ts': float('nan')}, {'source_frame_id': None},
])
async def test_retired_and_invalid_sources_do_not_dispatch(motion, overrides):
    adapter, calls, _, _ = motion
    adapter.on_motion_frame(sample(**overrides))
    await drain(adapter)
    assert calls == []


async def test_duplicate_source_cannot_create_another_event(motion):
    adapter, calls, _, _ = motion
    first = sample()
    adapter.on_motion_frame(first)
    await drain(adapter)
    adapter.on_motion_frame(first)
    await drain(adapter)
    assert len(calls) == 1


@pytest.mark.parametrize('posture_first', [False, True])
async def test_same_capture_reaches_both_independent_motion_graphs(motion, posture_first):
    adapter, calls, records, _ = motion
    body_record = deepcopy(records[0])
    body_record['teaching_id'] = 'body-teaching'
    records.append(body_record)
    response = deepcopy(adapter._test_policies[0])
    response['policy_id'] = 'body-policy'
    response['definition']['trigger'] = {'event_id': 'vision.body_posture', 'where': {'posture': 'standing'}}
    response['definition']['candidates'][0]['teaching_id'] = body_record['teaching_id']
    adapter._test_policies.append(response)
    hand, body = sample(), posture_sample()
    for frame in ((body, hand) if posture_first else (hand, body)):
        adapter.on_motion_frame(frame)
        await drain(adapter)
    assert len(calls) == 2
    assert {call[2].trigger_observation_id for call in calls} == {
        'vision.hand_gesture', 'vision.body_posture'}


def test_crossed_arrivals_deduplicate_only_their_own_observation_stream(motion, monkeypatch):
    adapter, _, _, _ = motion
    for worker in adapter._motion_listeners:
        monkeypatch.setattr(worker, '_try_waiting_appearance', lambda: None)
    hand = next(worker for worker in adapter._motion_listeners
                if worker.values == {'gesture': 'Thumb_Up'})
    body = next(worker for worker in adapter._motion_listeners
                if worker.values == {'posture': 'standing'})
    adapter.on_motion_frame(sample(10))
    adapter.on_motion_frame(posture_sample(5))
    assert hand._frame_id == 10 and body._frame_id == 5
    hand_waiting, body_waiting = hand._waiting_appearance, body._waiting_appearance
    adapter.on_motion_frame(sample(9, gesture='Open_Palm'))
    adapter.on_motion_frame(posture_sample(4, posture='crouching'))
    adapter.on_motion_frame(sample(10, gesture='Open_Palm'))
    adapter.on_motion_frame(posture_sample(5, posture='crouching'))
    assert hand._frame_id == 10 and body._frame_id == 5
    assert hand._waiting_appearance == hand_waiting
    assert body._waiting_appearance == body_waiting
    assert hand._latched and body._latched


def test_partial_unknown_and_rearming_leave_sibling_evidence_unchanged(motion, monkeypatch):
    adapter, _, _, _ = motion
    for worker in adapter._motion_listeners:
        monkeypatch.setattr(worker, '_try_waiting_appearance', lambda: None)
    hand = next(worker for worker in adapter._motion_listeners
                if worker.values == {'gesture': 'Thumb_Up'})
    body = next(worker for worker in adapter._motion_listeners
                if worker.values == {'posture': 'standing'})
    adapter.on_motion_frame(sample(1))
    hand_waiting = hand._waiting_appearance
    adapter.on_motion_frame(posture_sample(1))
    body_waiting = body._waiting_appearance
    assert hand._presence is True and hand._waiting_appearance == hand_waiting
    adapter.on_motion_frame(sample(2, gesture=None, fired=False))
    assert hand._presence is None and hand._waiting_appearance is None and hand._latched
    assert body._presence is True and body._waiting_appearance == body_waiting
    assert body._frame_id == 1
    adapter.on_motion_frame(sample(3))
    assert hand._waiting_appearance is None, 'Unknown cannot rearm a held gesture'
    adapter.on_motion_frame(sample(4, gesture='Open_Palm'))
    adapter.on_motion_frame(sample(5))
    assert hand._waiting_appearance is not None and hand._frame_id == 5
    assert body._waiting_appearance == body_waiting and body._frame_id == 1


def test_camera_change_resets_both_streams_and_rejects_retired_branch(motion, monkeypatch):
    adapter, _, _, _ = motion
    for worker in adapter._motion_listeners:
        monkeypatch.setattr(worker, '_try_waiting_appearance', lambda: None)
    hand = next(worker for worker in adapter._motion_listeners
                if worker.values == {'gesture': 'Thumb_Up'})
    body = next(worker for worker in adapter._motion_listeners
                if worker.values == {'posture': 'standing'})
    adapter.on_motion_frame(sample(10))
    adapter.on_motion_frame(posture_sample(8))
    events.go2._odom_session_id = 'replacement'
    adapter.on_motion_frame(sample(1, camera_session_id='replacement'))
    assert hand._presence is True and hand._frame_id == 1
    assert body._presence is None and not body._latched and body._waiting_appearance is None
    adapter.on_motion_frame(posture_sample(11))
    assert body._presence is None
    adapter.on_motion_frame(posture_sample(1, camera_session_id='replacement'))
    assert body._presence is True and body._frame_id == 1


def test_person_detection_captured_before_handoff_cannot_create_new_goal_appearance(motion, monkeypatch):
    adapter, _, _, snapshot = motion
    revision = {'value': 7}
    monkeypatch.setattr(events, 'get_goal_registry', lambda: SimpleNamespace(
        current=lambda: {'revision': revision['value']},
        is_current=lambda value: value == revision['value']))
    snapshot['body_telemetry_fresh'] = False
    captured = {'frame_id': 1, 'ts': time.time() - .1,
                'goal_revision': 7, 'persons': {'detected': True},
                'faces': {'detected': True, 'count': 1}}
    revision['value'] = 8
    adapter.interrupt()
    adapter.on_vision_frame(captured)
    for worker in (adapter, adapter._owner_listener, adapter._stranger_listener):
        assert worker._presence is None and worker._frame_id is None
        assert worker._waiting_appearance is None and not worker._frame_goal_revisions
    adapter.on_vision_frame({**captured, 'frame_id': 2, 'goal_revision': 8,
                             'ts': time.time() - .05})
    assert adapter._presence is True and adapter._frame_id == 2
    assert adapter._waiting_appearance is not None and adapter._waiting_goal_revision == 8
    assert adapter._frame_goal_revisions == {2: 8}


async def test_motion_respects_remote_control_and_new_goal(motion):
    adapter, calls, _, snapshot = motion
    snapshot['control_mode'] = 'remote'
    adapter.on_motion_frame(sample())
    await drain(adapter)
    assert calls == []
    snapshot['control_mode'] = 'normal'
    adapter.on_motion_frame(sample(2, fired=False))
    await drain(adapter)
    assert calls == []  # No replay of the event dropped while blocked.


def test_motion_card_schema_requires_current_capabilities():
    from cloud.go2.card import _build_go2_card
    card = _build_go2_card()
    current = catalog_for(card)
    old_card = deepcopy(card)
    old_ids = {'vision.hand_gesture', 'vision.body_posture'}
    old_card['observations'] = [event for event in old_card['observations'] if event['id'] not in old_ids]
    for region in old_card['state_machine']['regions']:
        for edge in region['transitions']:
            edge['training_events'] = [key for key in edge.get('training_events', []) if key not in old_ids]
    previous = catalog_for(old_card)
    assert previous['hash'] != current['hash']
    edge = next(edge for edge in current['transitions'] if edge['action'] == 'Hello' and edge['src'] == 'standing')
    definition = {'steps': [{'transition_ids': [edge['id']], 'conditions': [], 'defaults': {}}],
                  'origins': ['agent_autonomous'], 'cooldown_s': None,
                  'trigger': {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Thumb_Up'}}}
    validate_definition(definition, current)
    record = {'capability_hash': previous['hash'], 'definition': definition}
    assert not capability_matches(record, current)
    record['definition']['trigger'] = {'event_id': 'vision.person_presence', 'where': {'detected': True}}
    assert not capability_matches(record, current)
    record['capability_hash'] = current['hash']
    assert capability_matches(record, current)
    for values in ({}, {'gesture': 'wave'}, {'gesture': 'Thumb_Up', 'extra': True}):
        definition['trigger'] = {'event_id': 'vision.hand_gesture', 'where': values}
        with pytest.raises(ValueError):
            validate_definition(definition, current)
    body = next(event for event in current['events'] if event['id'] == 'vision.body_posture')
    assert list(body['params_schema']['properties']) == ['posture']
    assert 'crouch_to_stand' in body['params_schema']['properties']['posture']['enum']
    assert not any(event['id'] == 'vision.body_posture_changed' for event in current['events'])
    definition['trigger'] = {'event_id': 'vision.body_posture', 'where': {'posture': 'crouch_to_stand'}}
    validate_definition(definition, current)
    definition['trigger']['where'] = {'from': 'crouching', 'to': 'standing'}
    with pytest.raises(ValueError):
        validate_definition(definition, current)


def test_provider_health_does_not_change_capability_hash():
    from cloud.go2.card import _build_go2_card
    card = _build_go2_card()
    first = catalog_for(card)
    for event in card['observations']:
        event['available'] = not event.get('available', True)
        event['unavailable_reason'] = 'provider_temporarily_unavailable'
    second = catalog_for(card)
    assert first['hash'] == second['hash']


async def test_held_gesture_and_unknown_do_not_rearm(motion):
    adapter, calls, _, _ = motion
    adapter.on_motion_frame(sample())
    await drain(adapter)
    adapter.on_motion_frame(sample(2, gesture=None, fired=False))
    adapter.on_motion_frame(sample(3))
    await drain(adapter)
    assert len(calls) == 1
    adapter.on_motion_frame(sample(4, gesture='Closed_Fist'))
    adapter.on_motion_frame(sample(5))
    await drain(adapter)
    assert len(calls) == 2


async def test_complete_body_action_requires_event_and_keeps_unknown_separate(motion):
    adapter, calls, records, _ = motion
    adapter._test_policies[0]['definition']['trigger'] = {
        'event_id': 'vision.body_posture', 'where': {'posture': 'crouch_to_stand'}}
    def body(index, value, fired=False):
        return sample(index, observations={'vision.body_posture': {'postures': [value] if value else [],
                                                                      'body': value, 'arms': None}},
                      events=[{'event_id': 'vision.body_posture',
                               'values': {'posture': 'crouch_to_stand'}}] if fired else [])
    adapter.on_motion_frame(body(1, 'standing'))
    await drain(adapter)
    assert calls == []  # Standing alone never proves a squat-to-stand transition.
    adapter.on_motion_frame(body(2, 'standing', True))
    await drain(adapter)
    assert len(calls) == 1
    adapter.on_motion_frame(body(3, None))
    adapter.on_motion_frame(body(4, 'standing', True))
    await drain(adapter)
    assert len(calls) == 1
    adapter.on_motion_frame(body(5, 'crouching'))
    adapter.on_motion_frame(body(6, 'standing', True))
    await drain(adapter)
    assert len(calls) == 2


async def test_frontal_crouch_confirms_once_and_selects_saved_stand_down(motion):
    from cloud.go2.perception.human_motion import MotionStabilizer, classify_posture
    from cloud.go2.tests.test_human_motion import landmarks
    adapter, calls, records, _ = motion
    edge = next(edge for edge in events.catalog_for({})['transitions']
                if edge['action'] == 'StandDown' and edge['src'] == 'standing')
    adapter._test_policies[0]['definition']['trigger'] = {'event_id': 'vision.body_posture', 'where': {'posture': 'crouching'}}
    records[0]['definition'].update(
        steps=[{'transition_ids': [edge['id']], 'conditions': [], 'defaults': {}, 'goal_state': 'lying'}],
        cooldown_s=None)
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    for index in (25, 26):
        world[index]['z'] = -.3
    pose = classify_posture(points, world_landmarks=world)
    stabilizer = MotionStabilizer()
    for index in (1, 2, 3):
        frame = sample(index)
        adapter.on_motion_frame({**frame, **stabilizer.observe(frame, None, pose)})
        await drain(adapter)
        assert len(calls) == (0 if index == 1 else 1)
    assert calls[0][0:2] == ('go2_sport', {'cmd': 'StandDown'})
    worker = next(worker for worker in adapter._motion_listeners if worker.values == {'posture': 'crouching'})
    assert worker.last_trigger['status'] == 'result'
    assert worker._frame_id == 3
    worker._trace_trigger('result')
    assert worker.last_trigger['frame_id'] == worker.last_trigger['source_frame_id'] == 2


async def test_unmatched_motion_keeps_diagnostic_instead_of_silently_disappearing(motion):
    adapter, calls, records, _ = motion
    records[0]['desired_status'] = 'removed'
    adapter.on_motion_frame(sample())
    await drain(adapter)
    worker = next(worker for worker in adapter._motion_listeners if worker.values == {'gesture': 'Thumb_Up'})
    assert not calls
    assert worker.last_trigger['status'] == 'not_selected'
    assert worker.last_result['response_decision']['reason'] == 'candidate_unavailable'
    assert worker.last_trigger['decision']['reason'] == 'candidate_unavailable'
