"""Trusted lifecycle facts from the existing teaching executors.

This is an output adapter, not an execution queue. The original checkpoint and
effect ledger keep invocation identity; delivery never grants execution rights.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import logging
import time

from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.training.events import event_cause, repeated_event_effect


logger = logging.getLogger(__name__)
_sink = None


def configure_event_sink(sink):
    """Set the API's schedule-only trusted shared-event ingress."""
    global _sink
    _sink = sink


def bind_execution(record, context, run_id, *, subject=None, cause=None,
                   root_run_id=None, parent_run_id=None):
    """Bind the exact saved subject once; callers persist this in their Graph."""
    if subject is None:
        from cloud.agents.common.training.events import resolve_execution_subject
        try:
            subject = resolve_execution_subject(record, space_id=context.space_id)
        except Exception:
            logger.warning('Execution event subject unavailable', exc_info=True)
            return None
    if not subject:
        return None
    return {'unit_id': record['unit_id'], 'space_id': context.space_id,
            'subject': deepcopy(subject), 'run_id': run_id,
            'root_run_id': root_run_id or run_id, 'parent_run_id': parent_run_id,
            'goal_revision': context.goal_revision,
            'cause': event_cause(cause or context.trigger_event)}


def invocation_id(run_id, frames):
    """Each child visit is distinct, including repeated calls of one behavior."""
    if not frames:
        return run_id
    path = [(frame['reference'], frame['visit'], frame['transition_id']) for frame in frames]
    return run_id + ':execution:' + sha256(json.dumps(path, separators=(',', ':')).encode()).hexdigest()[:24]


def _identity(binding, phase):
    return (binding['unit_id'], 'execution-event:' + binding['space_id'],
            binding['run_id'], phase)


def _effect(binding):
    subject = binding['subject']
    return 'execution:' + subject['execution_kind'] + ':' + subject['execution_id']


def _occurrence(binding, phase, *, steps=()):
    subject = binding['subject']
    token = sha256(json.dumps([*_identity(binding, phase), subject], sort_keys=True,
                             separators=(',', ':')).encode()).hexdigest()[:32]
    now = time.time()
    cause = binding.get('cause')
    event = {'id': 'device.execution', 'event_id': 'execution_' + token,
             'source_unit_id': binding['unit_id'], 'ts': now, 'deadline': now + 5,
             'source_request_id': binding['run_id'],
             'goal_revision': binding['goal_revision'],
             'root_event_id': (cause or {}).get('root_event_id') or (cause or {}).get('event_id') or 'execution_' + token,
             'causal_chain': deepcopy((cause or {}).get('causal_chain') or []),
             'values': {key: deepcopy(subject[key]) for key in (
                 'execution_kind', 'execution_id', 'revision', 'teaching_id', 'teaching_revision') if key in subject}}
    event['values'].update(phase=phase, run_id=binding['run_id'], root_run_id=binding['root_run_id'])
    if binding.get('parent_run_id'):
        event['values']['parent_run_id'] = binding['parent_run_id']
    if cause and cause.get('event_id'):
        event['parent_event_id'] = cause['event_id']
    for step in steps:
        result = step.get('result') or {}
        if result.get('result') == 'ok' and not result.get('skipped') and step.get('action'):
            effect = {'unit_id': binding['unit_id'], 'action': step['action'],
                      'params': deepcopy(step.get('effect_params', step.get('params') or {}))}
            if effect not in event['causal_chain']:
                event['causal_chain'].append(effect)
    effect = {'unit_id': binding['unit_id'], 'action': _effect(binding), 'params': {}}
    if effect not in event['causal_chain']:
        event['causal_chain'].append(effect)
    event_cause(event)  # Apply the same bounded causal-chain contract as actions.
    return event


def _publish(binding, phase, *, steps=()):
    ledger = FileEffectLedger()
    identity = _identity(binding, 'started' if phase == 'started' else 'terminal')
    claim = ledger.reserve(*identity, 'device.execution', binding['subject'])
    if claim['reservation'] != 'new':
        return
    event = _occurrence(binding, phase, steps=steps)
    # Persist before delivery. A crash/restart cannot publish this occurrence
    # again, nor can a later observation refresh its original timestamp.
    ledger.mark_result(*identity, {'result': 'ok', 'event': event, 'binding': binding})
    if _sink is not None:
        _sink([event])


def start_execution(binding):
    if binding is None:
        return
    # A new invocation in the same automatic causal chain must not publish its
    # own started event and recurse before any physical-action cycle is seen.
    try:
        existing = FileEffectLedger().read(*_identity(binding, 'started'))
    except Exception:
        logger.warning('Execution event history unavailable', exc_info=True)
        return
    if existing is None and repeated_event_effect(binding.get('cause'), binding['unit_id'], _effect(binding), {}):
        raise ValueError('event_execution_cycle')
    try:
        _publish(binding, 'started')
    except Exception:
        logger.warning('Execution started event unavailable', exc_info=True)


def terminal_phase(result, *, steps=()):
    """Classify real executor outcomes without upgrading acceptance to proof."""
    if not isinstance(result, dict) or result.get('behavior_graph_waiting') or result.get('status') == 'waiting':
        return None

    def uncertain(receipt):
        if not isinstance(receipt, dict):
            return False
        if receipt.get('result') in {'accepted', 'executing', 'timeout', 'unknown', 'needs_clarification'}:
            return True
        if receipt.get('device_result') in {'accepted', 'executing', 'timeout', 'unknown'}:
            return True
        if receipt.get('confirmation_scope') == 'request':
            return True
        if receipt.get('physical_stop') not in (None, 'confirmed', 'not_required', 'not_dispatched'):
            return True
        stop = receipt.get('stop')
        if isinstance(stop, dict) and (stop.get('result') != 'ok' or uncertain(stop)):
            return True
        return uncertain(receipt.get('last_step_result'))

    if uncertain(result):
        return None
    blinking = False
    for step in steps:
        receipt = step.get('result') or {}
        if uncertain(receipt):
            return None
        if receipt.get('result') != 'ok' or receipt.get('skipped'):
            continue
        if step.get('action') == 'BLINK':
            count = (step.get('params') or {}).get('count', 0)
            blinking = type(count) is not int or count <= 0
        elif step.get('action') in {'TURN_OFF', 'SET_STEADY'}:
            blinking = False
    if blinking:
        return None  # Continuous BLINK success proves startup only.
    status = result.get('result')
    if status == 'ok':
        return 'ended'
    if status == 'cancelled':
        return 'cancelled'
    if status in {'error', 'blocked', 'rejected', 'partial'}:
        return 'failed'
    return None


def finish_execution(binding, result, *, steps=(), cause=None):
    if binding is None:
        return
    phase = terminal_phase(result, steps=steps)
    if phase is None:
        return
    try:
        started = FileEffectLedger().read(*_identity(binding, 'started'))
        if started is None or not (started.get('result') or {}).get('event'):
            return  # An admission rejection never became a running process.
        if cause:
            combined = event_cause(cause)
            if combined:
                for effect in (binding.get('cause') or {}).get('causal_chain') or []:
                    if effect not in combined['causal_chain']:
                        combined['causal_chain'].append(deepcopy(effect))
                binding = {**binding, 'cause': combined}
        _publish(binding, phase, steps=steps)
    except Exception:
        logger.warning('Execution terminal event unavailable', exc_info=True)


def graph_steps(state, frame=None):
    offset = (frame or {}).get('execution_receipt_offset', 0)
    return [step for item in state.get('receipts', [])[offset:]
            for step in (item.get('result') or {}).get('steps', [])]


def finish_graph_executions(state, result=None):
    """Finish current child and ancestors only when their whole run finishes."""
    outcome = result or state.get('result') or {}
    for frame in [state, *reversed(state.get('frames') or [])]:
        finish_execution(frame.get('execution_binding'), outcome, steps=graph_steps(state, frame),
                         cause=state.get('cause'))


def reconcile_execution_result(prepared, context, run_id, result, *, physical_idle=False):
    """Publish a service's confirmed interruption using the original checkpoint.

    An interrupted physical waiter remains unknown. The service may confirm
    cancellation between steps, but cannot replace an uncertain receipt with
    a new result or refresh a previously published event.
    """
    if (result.get('replayed') or result.get('result') not in {'cancelled', 'error'}
            or not physical_idle or terminal_phase(result) is None):
        return
    try:
        from cloud.agents.common.checkpoint import FileCheckpointSaver
        record = prepared['record']
        graph = record['definition'].get('graph')
        reference = prepared.get('graph_root_ref', prepared['training_ref']) if graph else prepared['training_ref']
        revision = prepared.get('graph_root_revision', prepared['training_revision']) if graph else prepared['training_revision']
        key = sha256('\0'.join((context.space_id, prepared['unit_id'], context.session_id,
                                run_id, reference, str(revision))).encode()).hexdigest()
        saved = FileCheckpointSaver().get_tuple({'configurable': {
            'thread_id': ('behavior-graph:' if graph else 'teaching:') + key}})
        state = saved.checkpoint.get('channel_values', {}) if saved else {}
        pending = (state.get('pending') or {}).get('result')
        if pending and terminal_phase(pending) is None:
            return
        if graph:
            finish_graph_executions(state, result)
        else:
            finish_execution(state.get('execution_binding'), result, steps=state.get('receipts') or [])
    except Exception:
        logger.warning('Execution interruption event unavailable', exc_info=True)

