"""Resolve finite lamp completion from original checkpoints and real state.

A completed action may occupy a graph position drawn at its running state.
That position is never a physical observation or permission to change actions.
"""
from copy import deepcopy
import math
import time


def _equivalent(left, right):
    keys = ('region', 'state_field', 'action', 'trigger', 'selector_params',
            'params_schema', 'fixed_params', 'parent', 'dst', 'completion_state',
            'completion', 'skill_id', 'trainable')
    # Cloud messaging preserves whichever physical state finite BLINK restored.
    if left.get('cloud_action') and right.get('cloud_action') and left['action'] == 'send_message':
        keys = tuple(key for key in keys if key not in ('dst', 'completion_state'))
    return all(left.get(key) == right.get(key) for key in keys)


def _fresh_lamp(snapshot):
    received = snapshot.get('_received_at')
    return (type(received) in (int, float) and math.isfinite(received)
            and 0 <= time.time() - received <= 30
            and snapshot.get('connected', snapshot.get('_connected', snapshot.get('online'))) is not False)


def finite_blink(step):
    count = (step.get('params') or {}).get('count', 0)
    return step.get('action') == 'BLINK' and type(count) is int and count > 0


def finite_step_confirmed(resolved, result, catalog, snapshot):
    """A finite command's accepted receipt never releases its successor."""
    if not finite_blink(resolved):
        return True
    receipt = {**resolved, 'result': result}
    return _finite_restoration(receipt, [edge for edge in catalog['transitions']
                                       if edge['id'] == resolved['transition_id']], catalog, snapshot)


def _finite_restoration(receipt, declared, catalog, snapshot):
    from cloud.agents.common.training.execution_events import terminal_phase
    if not _fresh_lamp(snapshot) or not isinstance(receipt, dict):
        return False
    count = (receipt.get('params') or {}).get('count', 0)
    if (receipt.get('action') != 'BLINK' or type(count) is not int or count <= 0
            or (receipt.get('result') or {}).get('skipped')
            or terminal_phase(receipt.get('result')) != 'ended'):
        return False
    transitions = catalog['transitions']
    invoked = next((edge for edge in transitions if edge['id'] == receipt.get('transition_id')), None)
    if (invoked is None or invoked['state_field'] != 'ism' or invoked['action'] != 'BLINK'
            or not any(_equivalent(invoked, edge) for edge in declared)):
        return False
    restored = {edge['dst'] for edge in transitions if edge['state_field'] == 'ism'
                and edge['src'] == invoked['dst'] and edge['trigger'] == 'BLINK_DONE' and not edge['action']}
    actual = snapshot.get('ism')
    return actual in restored and (invoked['src'] not in restored or actual == invoked['src'])


def finite_graph_position(state, node):
    receipts = state.get('receipts') or []
    steps = ((receipts[-1].get('result') or {}).get('steps') or []) if receipts else []
    return (node['field'] == 'ism' and node['value'] == 'BLINKING'
            and bool(steps) and finite_blink(steps[-1]))


def completed_graph_source(state, node, snapshot):
    """Prove the immediately preceding finite action completed at this position."""
    if not finite_graph_position(state, node):
        return False
    graph = state['prepared']['record']['definition']['graph']
    receipts = state.get('receipts') or []
    previous = receipts[-1] if receipts else {}
    edge = next((edge for edge in graph['transitions']
                 if edge['id'] == previous.get('training_transition_id') and edge['target'] == node['id']), None)
    result = previous.get('result') or {}
    if (edge is None or edge.get('behavior') or not edge.get('steps')
            or previous.get('training_graph_run_id') != state.get('run_id')
            or previous.get('training_graph_visit') != state.get('visit', 0) - 1
            or result.get('training_ref') != state['reference']
            or result.get('training_revision') != state['revision']):
        return False
    steps = result.get('steps') or []
    last = steps[-1] if steps else {}
    if last.get('step_index') != len(edge['steps']) - 1:
        return False
    declared = [spec for spec in state['prepared']['catalog']['transitions']
                if spec['id'] in edge['steps'][-1]['transition_ids']]
    return _finite_restoration(last, declared, state['prepared']['catalog'], snapshot)


def _graph_source(record, catalog, context, snapshot, edge):
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.common.training.graph_runtime import _head
    from cloud.space.user_goals import get_goal_registry
    pointer = FileRunIndex().active_behavior(record['unit_id'], context.space_id)
    state = _head(pointer)
    if (not state or state.get('run_id') != context.training_graph_run_id
            or state.get('reference') != record['teaching_id'] or state.get('revision') != record['revision']
            or state.get('transition_id') != edge['id'] or state.get('node') != edge['source']
            or state.get('visit') != context.training_graph_visit
            or not get_goal_registry().is_current(context.goal_revision)
            or any(state['context'].get(key) != getattr(context, key)
                   for key in ('space_id', 'session_id', 'actor', 'origin_kind', 'goal_revision'))
            or state.get('epoch') is not None and snapshot.get('epoch') != state['epoch']):
        return False
    node = next(node for node in record['definition']['graph']['nodes'] if node['id'] == edge['source'])
    return completed_graph_source(state, node, snapshot) if finite_graph_position(state, node) else None


def _ordered_source(record, catalog, context, snapshot, index):
    from cloud.agents.common.checkpoint import FileCheckpointSaver
    from cloud.agents.common.training.workflow import checkpoint_thread_id
    if index < 1 or not context.training_run_id:
        return None
    thread_id = checkpoint_thread_id(record['unit_id'], record['teaching_id'], record['revision'],
                                     context, context.training_run_id)
    head = FileCheckpointSaver().get_tuple({'configurable': {'thread_id': thread_id}})
    state = head.checkpoint.get('channel_values', {}) if head else {}
    receipts = state.get('receipts') or []
    if state.get('index') != index or state.get('stopped') or len(receipts) != index:
        return None
    previous = receipts[-1]
    if previous.get('step_index') != index - 1 or not finite_blink(previous):
        return None
    ids = record['definition']['steps'][index - 1]['transition_ids']
    return _finite_restoration(previous, [edge for edge in catalog['transitions'] if edge['id'] in ids],
                               catalog, snapshot)


def execution_projection(record, catalog, context, snapshot, index):
    """Recheck the saved step and original receipt at selection and dispatch.

    Only an equivalent Card variant for the actual restored source is added;
    saved actions, parameters, conditions and completion semantics stay exact.
    """
    from cloud.agents.common.training.graph_definition import is_graph, graph_transition, project_transition
    projected, completed_source = record, None
    if is_graph(record['definition']):
        edge = graph_transition(record, context.training_transition_id)
        projected = project_transition(record, edge['id'])
        if index == 0:
            source = next(node for node in record['definition']['graph']['nodes'] if node['id'] == edge['source'])
            if source['field'] == 'ism' and source['value'] == 'BLINKING':
                completed_source = _graph_source(record, catalog, context, snapshot, edge)
    if type(index) is not int or not 0 <= index < len(projected['definition']['steps']):
        return projected, completed_source
    step = projected['definition']['steps'][index]
    declared = [edge for edge in catalog['transitions'] if edge['id'] in step['transition_ids']]
    ordered_source = (_ordered_source(projected, catalog, context, snapshot, index)
                      if declared and declared[0]['state_field'] == 'ism' else None)
    if completed_source is False or ordered_source is False:
        raise ValueError('finite_blink_restoration_unconfirmed')
    if not declared or any(snapshot.get(edge['state_field']) == edge['src'] for edge in declared):
        return projected, completed_source
    if not (completed_source or ordered_source):
        return projected, completed_source
    variants = [edge for edge in catalog['transitions']
                if edge['src'] == snapshot.get('ism') and edge['state_field'] == 'ism'
                and any(_equivalent(edge, saved) for saved in declared)]
    if len(variants) != 1:
        raise ValueError('completion_transition_unavailable' if not variants else 'transition_ambiguous')
    projected = deepcopy(projected)
    projected['definition']['steps'][index]['transition_ids'].append(variants[0]['id'])
    return projected, completed_source
