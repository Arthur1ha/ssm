"""Project new shared facts into teaching events without storing device state.

The caller supplies a change already accepted by CardRegistry or a receipt
already matched to its original task reservation. Reading shared context never
calls these adapters and cannot manufacture an event.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import time


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _event(kind, unit_id, identity, values, *, observed_at, now, state=None,
           request_id=None, cause=None):
    identity = [kind, unit_id, identity, values]
    token = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()
    result = {'id': kind, 'event_id': 'evt_' + token[:32],
              'source_unit_id': unit_id, 'ts': observed_at,
              'deadline': observed_at + 5, 'values': deepcopy(values),
              'root_event_id': 'evt_' + token[:32], 'causal_chain': []}
    if state:
        if isinstance(state.get('epoch'), str):
            result['source_epoch'] = state['epoch']
        if type(state.get('revision')) is int:
            result['source_revision'] = state['revision']
    if request_id:
        result['source_request_id'] = request_id
    if isinstance(cause, dict):
        for key in ('causal_chain', 'root_event_id', 'goal_revision'):
            if key in cause:
                result[key] = deepcopy(cause[key])
        if cause.get('event_id'):
            result['parent_event_id'] = cause['event_id']
            result['root_event_id'] = cause.get('root_event_id') or cause['event_id']
    if (kind in {'device.action_started', 'device.action_completed'}
            and not result['causal_chain'] and isinstance(values.get('params'), dict)):
        # The original user/device action is itself the first real effect in
        # the chain. Do not allow it to run once more before a loop is noticed.
        result['causal_chain'] = [{'unit_id': unit_id, 'action': values['action'],
                                  'params': deepcopy(values['params'])}]
    return result


def _new_command_snapshot(change, reservation, live_since):
    """Recognize a live output of a command issued during this API lifetime.

    Retained/boot snapshots remain baselines. Only the exact new reservation,
    matching physical output and an earlier known snapshot allow a comparison;
    a restored task or a republished snapshot cannot create a new occurrence.
    """
    if not isinstance(reservation, dict) or not _number(live_since):
        return False
    previous, current = change.get('previous') or {}, change.get('current') or {}
    created = reservation.get('created_at')
    received, source_at = change.get('received_at'), current.get('ts')
    prior_at = previous.get('ts')
    task_id = reservation.get('task_id')
    if (not isinstance(task_id, str) or not task_id
            or reservation.get('unit_id') != change.get('unit_id')
            or current.get('task_id') != task_id or previous.get('task_id') == task_id
            or not all(_number(value) for value in (created, received, source_at, prior_at))
            or not live_since <= created <= received
            # Edge timestamps have whole-second precision.
            or not prior_at < created or source_at < max(prior_at, math.floor(created))
            or previous.get('epoch') != current.get('epoch')):
        return False
    result = reservation.get('result') or {}
    # Firmware publishes changed output before the execution receipt. A task
    # whose execution was already observed is synchronization, even if a
    # reconnect republishes its state with a new timestamp.
    if result and result.get('result') != 'accepted':
        return False
    effective = (reservation.get('training') or {}).get('effective_params')
    if not isinstance(effective, dict):
        return False
    action = reservation.get('action')
    if action == 'SET_STEADY':
        expected = {key: effective.get(key) for key in ('r', 'g', 'b', 'brightness')}
        target = 'ON'
    elif action == 'TURN_OFF':
        expected = dict.fromkeys(('r', 'g', 'b', 'brightness'), 0)
        target = 'OFF'
    elif action == 'BLINK':
        expected = {key: effective.get(key) for key in ('r', 'g', 'b', 'count')}
        expected['brightness'] = 255
        target = 'BLINKING'
    else:
        return False
    return current.get('ism') == target and all(
        type(value) is int and type(current.get(key)) is int and current[key] == value
        for key, value in expected.items())


def extract_snapshot_events(change, *, now=None, cause=None, reservation=None, live_since=None):
    """Return new declared state/parameter/action facts from an accepted delta.

    Retained deliveries and initial synchronization are baselines. An exact new
    command's live output may still be compared with the previous snapshot.
    Equal state heartbeats produce no occurrences. The delta is the original
    registry transition, not a second cached copy of the device state.
    """
    if not isinstance(change, dict):
        return []
    if change.get('baseline') and not _new_command_snapshot(change, reservation, live_since):
        return []
    now = time.time() if now is None else now
    observed_at = change.get('received_at')
    if not _number(observed_at) or not 0 <= now - observed_at <= 5:
        return []
    card = change.get('card') or {}
    unit_id = change.get('unit_id')
    if not isinstance(unit_id, str) or card.get('unit_id') != unit_id:
        return []
    previous, current = change.get('previous') or {}, change.get('current') or {}
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return []
    source_at = current.get('ts')
    if not _number(source_at) or not 0 <= now - source_at <= 5:
        return []
    observed_at = source_at
    if previous.get('epoch') != current.get('epoch'):
        return []
    if (type(previous.get('revision')) is int and type(current.get('revision')) is int
            and current['revision'] <= previous['revision']):
        return []
    identity = [current.get('epoch'), current.get('revision'),
                current.get('task_id'), current.get('ts')]
    events = []
    regions = (card.get('state_machine') or {}).get('regions') or []
    actions = {edge.get('action') for region in regions for edge in region.get('transitions', [])
               if edge.get('action') and not edge.get('safety')}
    pending = current.get('pending_action') or {}
    body_source = None
    if (isinstance(pending, dict) and pending.get('request_id')
            and pending.get('command') in actions and pending.get('motion_observed') is True
            and isinstance(pending.get('params'), dict)):
        body_source = pending
    else:
        completed, previous_pending = current.get('last_action') or {}, previous.get('pending_action') or {}
        if (isinstance(completed, dict) and isinstance(previous_pending, dict)
                and completed.get('request_id')
                and completed.get('request_id') == previous_pending.get('request_id')
                and completed != previous.get('last_action')
                and completed.get('command') in actions and isinstance(completed.get('params'), dict)
                and completed.get('phase') == 'completed' and completed.get('result') == 'ok'
                and completed.get('confirmation') == 'joint_posture'
                and completed.get('target_state') == current.get('body_state')):
            # A synchronized batch can publish body completion and task
            # cleanup together. Both sides identify this exact same request.
            body_source = completed
    for region in regions:
        field = region.get('state_field')
        value = current.get(field)
        if value is None or value == previous.get(field) or value not in region.get('states', []):
            continue
        if field == 'body_state' and (current.get('body_telemetry_fresh') is not True
                or current.get('body_confirmation') not in {'observed', 'previous_observation'}):
            continue
        state_cause = cause
        state_request_id = current.get('task_id') if isinstance(current.get('task_id'), str) else None
        transition = current.get('last_transition') or {}
        if (isinstance(transition, dict) and transition.get('revision') == current.get('revision')
                and field in (transition.get('changed_fields') or [])):
            if isinstance(transition.get('trigger_event'), dict):
                state_cause = transition['trigger_event']
            elif (state_cause is None and type(transition.get('goal_revision')) is int
                  and (transition['goal_revision'] > 0 or transition.get('origin_kind') != 'system')):
                state_cause = {'goal_revision': transition['goal_revision']}
            effect = transition.get('effect')
            if (isinstance(effect, dict) and isinstance(effect.get('action'), str)
                    and isinstance(effect.get('params'), dict)
                    and (not state_cause or not state_cause.get('causal_chain'))):
                state_cause = {**(state_cause or {}), 'causal_chain': [{
                    'unit_id': unit_id, 'action': effect['action'], 'params': deepcopy(effect['params'])}]}
        if field == 'body_state' and body_source is not None:
            state_request_id = body_source['request_id']
            if isinstance(body_source.get('trigger_event'), dict):
                state_cause = body_source['trigger_event']
            elif cause is None:
                state_cause = {'causal_chain': [{
                    'unit_id': unit_id, 'action': body_source['command'],
                    'params': deepcopy(body_source['params'])}]}
                if type(body_source.get('goal_revision')) is int:
                    state_cause['goal_revision'] = body_source['goal_revision']
        events.append(_event('device.state_changed', unit_id, [identity, field],
            {'state_field': field, 'value': value}, observed_at=observed_at, now=now,
            state=current, request_id=state_request_id, cause=state_cause))

    # These parameters are confirmed output settings, not declarations of a
    # requested color and not the on/off phases inside a physical blink cycle.
    properties = {key for skill in card.get('skills', [])
                  for key in (skill.get('params_schema') or {}).get('properties', {})}
    channels = ('r', 'g', 'b')
    if (set(channels) <= properties and all(type(current.get(key)) is int
            and 0 <= current[key] <= 255 for key in channels)
            and all(type(previous.get(key)) is int for key in channels)
            and any(current[key] != previous[key] for key in channels)):
        events.append(_event('device.parameter_changed', unit_id, [identity, 'color'],
            {'parameter': 'color', **{key: current[key] for key in channels}},
            observed_at=observed_at, now=now, state=current,
            request_id=current.get('task_id'), cause=cause))
    brightness = current.get('brightness')
    if ('brightness' in properties and type(brightness) is int and 0 <= brightness <= 255
            and type(previous.get('brightness')) is int and brightness != previous['brightness']):
        events.append(_event('device.parameter_changed', unit_id, [identity, 'brightness'],
            {'parameter': 'brightness', 'brightness': brightness},
            observed_at=observed_at, now=now, state=current,
            request_id=current.get('task_id'), cause=cause))

    old_pending = previous.get('pending_action') or {}
    old_last = previous.get('last_action') or {}
    last = current.get('last_action') or {}
    for kind, row, old_row in (
            ('device.action_started', pending, old_pending),
            ('device.action_completed', last, old_last)):
        if not isinstance(row, dict) or not isinstance(old_row, dict):
            continue
        action, request_id, params = row.get('command'), row.get('request_id'), row.get('params')
        if action not in actions or not isinstance(request_id, str) or not request_id or not isinstance(params, dict):
            continue
        if kind == 'device.action_started':
            confirmed = row.get('phase') == 'executing' and row.get('motion_observed') is True
            duplicate = (old_row.get('request_id') == request_id and
                         old_row.get('motion_observed') is True)
        else:
            confirmed = (row.get('phase') == 'completed' and row.get('result') == 'ok'
                         and row.get('confirmation') == 'joint_posture')
            duplicate = (old_row.get('request_id') == request_id and
                         old_row.get('phase') == row.get('phase'))
        if confirmed and not duplicate:
            action_at = row.get('started_at' if kind == 'device.action_started' else 'finished_at')
            if not _number(action_at) or not 0 <= now - action_at <= 5:
                continue
            action_cause = row.get('trigger_event') if isinstance(row.get('trigger_event'), dict) else cause
            if action_cause is None and type(row.get('goal_revision')) is int:
                action_cause = {'goal_revision': row['goal_revision']}
            events.append(_event(kind, unit_id, [current.get('epoch'), request_id],
                {'action': action, 'params': params}, observed_at=action_at, now=now,
                state=current, request_id=request_id,
                cause=action_cause))
    return events


def extract_lamp_action_events(reservation, previous_result, result, *, now=None):
    """Project only new real edge phases owned by one original reservation.

    Continuous BLINK success confirms startup, not eventual completion. Finite
    BLINK completes only on its final edge success. Identical commands with
    different task IDs remain distinct occurrences.
    """
    if not all(isinstance(item, dict) for item in (reservation, previous_result, result)):
        return []
    now = time.time() if now is None else now
    task_id, unit_id = reservation.get('task_id'), reservation.get('unit_id')
    action, params = reservation.get('action'), reservation.get('params')
    if (not isinstance(task_id, str) or not isinstance(unit_id, str) or not isinstance(params, dict)
            or action not in {'SET_STEADY', 'TURN_OFF', 'BLINK'}
            or result.get('task_id') != task_id or result.get('unit_id') != unit_id
            or result.get('result') not in {'executing', 'ok'}):
        return []
    # A restored receipt after restart/query is a historical result, not a
    # newly observed action. The original edge time must still be recent.
    ts = result.get('ts')
    if not _number(ts) or not 0 <= now - ts <= 5:
        return []
    if previous_result.get('result') in {'ok', 'blocked', 'rejected', 'error', 'cancelled'}:
        return []
    if previous_result.get('result') == result['result']:
        return []
    training = reservation.get('training') or {}
    effective = training.get('effective_params')
    if isinstance(effective, dict):
        params = deepcopy(effective)
    else:
        params = deepcopy(params)
        if action == 'BLINK':
            for channel in ('r', 'g', 'b'):
                params.setdefault(channel, 255)
            params.setdefault('count', 0)
        elif action == 'SET_STEADY' and not all(key in params for key in ('r', 'g', 'b', 'brightness')):
            # An omitted steady field inherits firmware memory. Without the
            # original preflight's resolved settings no exact color is known.
            return []
    count = params.get('count', 0)
    finite = action == 'BLINK' and type(count) is int and count > 0
    values = {'action': action, 'params': deepcopy(params)}
    cause = training.get('trigger_event')
    if cause is None and type(training.get('goal_revision')) is int:
        cause = {'goal_revision': training['goal_revision']}
    kinds = []
    if result['result'] == 'executing':
        if action == 'BLINK' and finite:
            kinds.append('device.action_started')
    elif finite:
        kinds.append('device.action_completed')
    else:
        kinds.append('device.action_started')
        if action != 'BLINK':
            kinds.append('device.action_completed')
    return [_event(kind, unit_id, task_id, values, observed_at=ts, now=now,
                   request_id=task_id, cause=cause) for kind in kinds]
