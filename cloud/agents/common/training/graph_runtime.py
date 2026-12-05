"""Durable event-driven behaviors on the existing LangGraph/step executor.

Only a routing pointer lives in the run index. Waiting Graphs hold no task or
device lease; each fresh event resumes their original checkpoint.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
import math
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.run_index import FileRunIndex
from cloud.agents.common.runner import invoke_blocking
from cloud.space.execution import ExecutionContext


class BehaviorState(TypedDict, total=False):
    run_id: str
    thread_id: str
    unit_id: str
    reference: str
    revision: int
    context: dict
    prepared: dict
    node: str
    visit: int
    started: bool
    event: dict | None
    cause: dict | None
    transition_id: str | None
    waiting: bool
    done: bool
    result: dict
    receipts: list[dict]
    epoch: str | None
    wait_since: float


def _config(thread_id):
    return {'configurable': {'thread_id': thread_id}}


def _event_identity(unit_id, event_id):
    identity = sha256((unit_id + '\0' + event_id).encode()).hexdigest()
    return (unit_id, 'behavior-event:' + unit_id, identity, 'consume')


def _fresh(event, *, now=None):
    now = time.time() if now is None else now
    if not isinstance(event, dict) or event.get('simulation') is True or not event.get('event_id'):
        return False
    ts, deadline = event.get('ts'), event.get('deadline')
    return (type(ts) in (int, float) and math.isfinite(ts) and ts <= now + 5
        and type(deadline) in (int, float) and math.isfinite(deadline)
        and deadline > now and now - ts <= 5)


def _head(pointer, saver=None):
    if not pointer:
        return None
    saved = (saver or FileCheckpointSaver()).get_tuple(_config(pointer['thread_id']))
    return saved.checkpoint.get('channel_values', {}) if saved else None


def _current(state, snapshot):
    from cloud.space.user_goals import get_goal_registry
    from cloud.agents.common.training import store
    ctx = state['context']
    active = FileRunIndex().active_behavior(state['unit_id'], ctx['space_id'])
    if (active is None or active.get('graph_run_id') != state['run_id']
            or active['thread_id'] != state['thread_id']):
        return False
    if not get_goal_registry().is_current(ctx.get('goal_revision', 0)):
        return False
    if ctx.get('origin_kind') != 'agent_autonomous' and ctx.get('expires_at', 0) \
            and ctx['expires_at'] <= time.time():
        return False
    if snapshot.get('connected') is False or snapshot.get('online') is False:
        return False
    if state.get('epoch') is not None and snapshot.get('epoch') != state['epoch']:
        return False
    if not state['prepared'].get('transient'):
        record = next((row for row in store.list_records(state['unit_id'], space_id=ctx['space_id'])
            if row['teaching_id'] == state['reference']), None)
        if (record is None or record['desired_status'] != 'enabled'
                or record['revision'] != state['revision']):
            return False
    if ctx.get('response_policy_id'):
        from cloud.agents.common.training.responses.service import list_policies
        policy = next((row for row in list_policies(state['unit_id'], ctx['space_id'])
            if row['policy_id'] == ctx['response_policy_id']), None)
        if (policy is None or policy['desired_status'] != 'enabled'
                or policy['revision'] != ctx['response_policy_revision']):
            return False
    return True


def _matching(state, event, snapshot, *, automatic=False):
    from cloud.agents.common.training.events import event_matches
    from cloud.agents.common.training.policy import evaluate_conditions
    graph = state['prepared']['record']['definition']['graph']
    node = next(row for row in graph['nodes'] if row['id'] == state['node'])
    error = _state_error(node, snapshot)
    if error:
        raise ValueError(error)
    if snapshot.get(node['field']) != node['value']:
        raise ValueError('state_unknown' if snapshot.get(node['field']) is None else 'source_state_unavailable')
    matches = []
    for edge in graph['transitions']:
        if edge['source'] != state['node']:
            continue
        trigger = edge.get('trigger')
        if automatic and trigger is not None:
            continue
        if not automatic and (trigger is None or not event or not event_matches(trigger, event)):
            continue
        conditions = evaluate_conditions(edge.get('conditions', []),
                {'state': snapshot, 'state_fresh': True,
                 'requester': state['context'].get('requester')}, now=time.time())
        if any(reason['code'] == 'condition_unknown' for reason in conditions):
            raise ValueError('behavior_condition_unknown')
        if conditions:
            continue
        matches.append(edge)
    return matches


def _state_error(node, snapshot):
    field = node['field']
    if field == 'body_state' and snapshot.get('body_telemetry_fresh') is not True:
        return 'state_unknown'
    if field == 'ism':
        received = snapshot.get('_received_at')
        if (type(received) not in (int, float) or not math.isfinite(received)
                or not 0 <= time.time() - received <= 30):
            return 'state_unknown'
    return None


def active_event_intent(unit_id: str, event: dict, snapshot: dict,
                        *, space_id: str = 'main') -> dict | None:
    """Resolve internal ownership before global event rules, without executing."""
    if not isinstance(event, dict) or not isinstance(event.get('event_id'), str):
        return None
    event_ledger = FileEffectLedger()
    identity = _event_identity(unit_id, event['event_id'])
    consumed = event_ledger.read(*identity) if event_ledger._paths(identity)[0].exists() else None
    if consumed is not None:
        return {'matched': True, 'replayed': True, 'event': event}
    pointer = FileRunIndex().active_behavior(unit_id, space_id)
    state = _head(pointer)
    if not state or state.get('done'):
        return None
    snapshot = snapshot() if callable(snapshot) else snapshot
    if not _current(state, snapshot):
        FileRunIndex().clear_active_behavior(unit_id, space_id, state['run_id'])
        return None
    if event.get('goal_revision', state['context']['goal_revision']) != state['context']['goal_revision']:
        return None
    # A duplicate event is consumed even when the Graph has since changed node.
    ledger = FileEffectLedger()
    prior = ledger.read(unit_id, pointer['thread_id'], state['run_id'], 'event:' + event['event_id'])
    if prior is not None:
        return {'matched': True, 'replayed': True, 'state': state, 'event': event}
    if not state.get('waiting') or not _fresh(event) or event['ts'] < state.get('wait_since', 0):
        return None
    try:
        matches = _matching(state, event, snapshot)
    except ValueError as exc:
        return {'matched': True, 'state': state, 'event': deepcopy(event), 'error': str(exc)}
    if not matches:
        return None
    return {'matched': True, 'state': state, 'event': deepcopy(event),
            'ambiguous': len(matches) != 1}


def prepare_event_resume(intent: dict, incoming: ExecutionContext) -> tuple[dict, ExecutionContext, str]:
    """Restore server-owned identity, with fresh automatic-event expiry only."""
    state = intent['state']
    saved = dict(state['context'])
    if saved.get('origin_kind') == 'agent_autonomous':
        saved.update(actor='visitor', persist=False, expires_at=incoming.expires_at)
    context = ExecutionContext(**saved)
    prepared = deepcopy(state['prepared'])
    prepared.setdefault('steps', prepared['record']['definition'].get('steps', []))
    prepared['graph_resume_event'] = deepcopy(intent['event'])
    if prepared.get('transient'):
        context = replace(context, manual_behavior=prepared)
    return prepared, context, state['run_id']


def cancel_active_behavior(unit_id: str, *, space_id='main') -> None:
    index = FileRunIndex()
    pointer = index.active_behavior(unit_id, space_id)
    if pointer:
        index.clear_active_behavior(unit_id, space_id, pointer['graph_run_id'])


def active_observations(unit_id: str, snapshot: dict, *, space_id='main') -> list[dict]:
    """Demand-only projection for current internal visual waiting events."""
    pointer = FileRunIndex().active_behavior(unit_id, space_id)
    state = _head(pointer)
    if not state or state.get('done') or not _current(state, snapshot):
        return []
    graph = state['prepared']['record']['definition']['graph']
    return [{'teaching_id': state['reference'], 'revision': state['revision'],
             'definition': {'trigger': deepcopy(edge['trigger'])}}
        for edge in graph['transitions'] if edge['source'] == state['node'] and edge.get('trigger')]


async def run_behavior_graph(prepared, context, *, run_id, snapshot, ordered,
                              execute, before_step=None, after_step=None,
                              observe=None, refresh_observation=None):
    from cloud.agents.common.training.graph_definition import project_transition
    from cloud.agents.common.training.events import validate_trigger_event

    unit_id = prepared['unit_id']
    key = sha256('\0'.join((context.space_id, unit_id, context.session_id, run_id,
                            prepared['training_ref'], str(prepared['training_revision']))).encode()).hexdigest()
    thread_id = 'behavior-graph:' + key
    config = {**_config(thread_id), 'recursion_limit': 512}
    saver, index, ledger = FileCheckpointSaver(), FileRunIndex(), FileEffectLedger()

    async def current_snapshot():
        from cloud.agents.common.training.workflow import _call
        return await _call(snapshot)

    async def route(state):
        current = await current_snapshot()
        if not await invoke_blocking(_current, state, current):
            return {'done': True, 'waiting': False,
                    'result': {'result': 'cancelled', 'error': 'behavior_context_changed'}}
        graph = state['prepared']['record']['definition']['graph']
        node = next(row for row in graph['nodes'] if row['id'] == state['node'])
        error = _state_error(node, current)
        if error:
            return {'done': True, 'waiting': False, 'result': {'result': 'blocked', 'error': error}}
        if current.get(node['field']) != node['value']:
            return {'done': True, 'waiting': False, 'result': {'result': 'blocked',
                'error': 'state_unknown' if current.get(node['field']) is None else 'source_state_unavailable'}}
        if state['node'] in graph['terminals']:
            return {'done': True, 'waiting': False, 'result': {'result': 'ok'}}
        event = state.get('event')
        if event is not None and not _fresh(event):
            return {'event': None, 'waiting': True, 'wait_since': time.time(),
                    'result': {'result': 'waiting', 'error': 'behavior_event_expired'}}
        try:
            matches = _matching(state, None, current, automatic=True)
            if not matches and event is not None:
                matches = _matching(state, event, current)
        except ValueError as exc:
            return {'done': True, 'waiting': False,
                    'result': {'result': 'blocked', 'error': str(exc)}}
        if not matches:
            return {'waiting': True, 'event': None, 'wait_since': time.time(),
                    'started': True, 'result': {'result': 'waiting'}}
        if len(matches) != 1:
            return {'waiting': True, 'event': None, 'wait_since': time.time(),
                    'result': {'result': 'waiting', 'error': 'behavior_transition_ambiguous'}}
        edge = matches[0]
        if edge.get('trigger') is not None:
            try:
                validate_trigger_event(edge['trigger'], event, prepared['catalog'], now=time.time())
            except ValueError as exc:
                return {'waiting': True, 'event': None, 'wait_since': time.time(),
                        'result': {'result': 'waiting', 'error': str(exc)}}
        if event:
            identity = (unit_id, thread_id, run_id, 'event:' + event['event_id'])
            reserved = await invoke_blocking(ledger.reserve, *identity, 'behavior_event',
                                            {'event_id': event['event_id']})
            if reserved['reservation'] == 'existing':
                return {'waiting': True, 'event': None, 'wait_since': time.time(),
                        'result': {'result': 'waiting', 'replayed': True}}
            await invoke_blocking(ledger.mark_result, *identity,
                {'result': 'ok', 'transition_id': edge['id'], 'visit': state['visit']})
            ownership = _event_identity(unit_id, event['event_id'])
            owned = await invoke_blocking(ledger.reserve, *ownership, 'behavior_event',
                {'event_id': event['event_id']})
            if owned['reservation'] == 'existing':
                return {'waiting': True, 'event': None, 'wait_since': time.time(),
                        'result': {'result': 'waiting', 'replayed': True}}
            await invoke_blocking(ledger.mark_result, *ownership,
                {'result': 'ok', 'graph_run_id': run_id, 'thread_id': thread_id})
        return {'transition_id': edge['id'], 'waiting': False,
                'cause': event or state.get('cause'), 'result': {'result': 'executing'}}

    async def wait(state):
        resumed = interrupt({'kind': 'behavior_event', 'training_ref': state['reference'],
            'training_revision': state['revision'], 'node_id': state['node'],
            'training_graph_run_id': state['run_id']})
        return {'event': resumed, 'waiting': False}

    async def run_edge(state):
        record = project_transition(state['prepared']['record'], state['transition_id'])
        ctx = replace(context, training_transition_id=state['transition_id'],
            training_graph_run_id=run_id, training_graph_visit=state['visit'],
            training_graph_event=state.get('cause'), training_graph_started=state['started'],
            training_graph_start_event=context.training_graph_start_event or context.trigger_event)
        edge_prepared = {**prepared, 'record': record, 'steps': record['definition']['steps']}
        if prepared.get('transient'):
            ctx = replace(ctx, manual_behavior=prepared)
        edge_run = run_id + ':transition:' + str(state['visit']) + ':' + state['transition_id']
        return await ordered(edge_prepared, ctx, run_id=edge_run, snapshot=snapshot,
            execute=execute, before_step=before_step, after_step=after_step,
            observe=observe, refresh_observation=refresh_observation)

    async def transition(state):
        result = await run_edge(state)
        identity = {'training_graph_run_id': run_id,
                    'training_transition_id': state['transition_id'], 'training_graph_visit': state['visit']}
        receipts = [*state.get('receipts', []), {**identity, 'result': result}]
        if result.get('result') != 'ok':
            return {'done': True, 'waiting': False, 'result': {**result, **identity}, 'receipts': receipts}
        edge = next(row for row in prepared['record']['definition']['graph']['transitions']
                    if row['id'] == state['transition_id'])
        return {'node': edge['target'], 'visit': state['visit'] + 1, 'event': None,
                'started': True, 'receipts': receipts, 'result': {**result, **identity}}

    graph = StateGraph(BehaviorState)
    graph.add_node('route', route)
    graph.add_node('wait_event', wait)
    graph.add_node('transition', transition)
    graph.add_edge(START, 'route')
    graph.add_conditional_edges('route', lambda state: END if state.get('done') else
        'wait_event' if state.get('waiting') else 'transition',
        {END: END, 'wait_event': 'wait_event', 'transition': 'transition'})
    graph.add_edge('wait_event', 'route')
    graph.add_conditional_edges('transition', lambda state: END if state.get('done') else 'route',
                                {END: END, 'route': 'route'})
    compiled = graph.compile(checkpointer=saver)
    async with saver.async_run_lock(thread_id):
        head = await invoke_blocking(saver.get_tuple, config)
        prior = head.checkpoint.get('channel_values', {}) if head else {}
        if prior.get('done'):
            reconciliation = {}
            if prior['result'].get('result') in {'unknown', 'timeout', 'accepted', 'executing'}:
                observed = await run_edge(prior)
                if observed.get('last_step_result') is not None:
                    reconciliation['last_step_result'] = observed['last_step_result']
            return {**prior['result'], **reconciliation, 'replayed': True, 'behavior_graph_finished': True,
                    'training_graph_run_id': run_id}
        if prior and not prepared.get('graph_resume_event'):
            return {**prior.get('result', {}),
                    **({'result': 'ok', 'status': 'waiting'} if prior.get('waiting') else {}),
                    'replayed': True, 'behavior_graph_waiting': bool(prior.get('waiting')),
                    'behavior_graph_finished': False, 'training_graph_run_id': run_id}
        if prior:
            payload = Command(resume=prepared['graph_resume_event'])
        else:
            active = index.active_behavior(unit_id, context.space_id)
            active_state = await invoke_blocking(_head, active, saver)
            if active_state and not active_state.get('done') and await invoke_blocking(
                    _current, active_state, await current_snapshot()):
                return {'result': 'blocked', 'error': 'behavior_graph_busy'}
            graph_def = prepared['record']['definition']['graph']
            if context.response_policy_id:
                from cloud.agents.common.training import service, store
                def admit():
                    with store.partition_lock(unit_id, space_id=context.space_id) as data:
                        return service.validate_response_application(context, prepared['record'],
                            prepared['catalog'], data['response_policies'], data['records'], require_fresh=True)
                try:
                    await invoke_blocking(admit)
                except ValueError as exc:
                    return {'result': 'blocked', 'error': str(exc)}
            stored = {name: deepcopy(prepared[name]) for name in
                ('unit_id', 'record', 'catalog', 'steps', 'training_ref', 'training_revision',
                 'training_overrides', 'transient', 'response_policy_id', 'response_policy_revision')
                if name in prepared}
            ctx = asdict(context)
            ctx.update(manual_behavior=None, behavior_draft=None)
            occurrence = prepared.get('trigger_event') or context.trigger_event
            payload = {'run_id': run_id, 'thread_id': thread_id, 'unit_id': unit_id, 'reference': prepared['training_ref'],
                'revision': prepared['training_revision'], 'context': ctx, 'prepared': stored,
                'node': graph_def['entry'], 'visit': 0, 'started': False,
                'event': occurrence, 'cause': occurrence, 'waiting': False, 'done': False,
                'receipts': [], 'epoch': (await current_snapshot()).get('epoch')}
            claimed = await invoke_blocking(index.claim_active_behavior, unit_id, context.space_id,
                run_id, thread_id, expected_run_id=active.get('graph_run_id') if active else None)
            if not claimed:
                return {'result': 'blocked', 'error': 'behavior_graph_busy'}
        output = await compiled.ainvoke(payload, config, durability='sync')
        # A fresh automatic event may renew execution authority, never the
        # checkpoint's original goal, actor, policy, or device connection.
        if output.get('done'):
            await invoke_blocking(index.clear_active_behavior, unit_id, context.space_id, run_id)
        receipts = [dict(step, training_graph_run_id=run_id,
                         training_transition_id=item['training_transition_id'],
                         training_graph_visit=item['training_graph_visit'])
                    for item in output.get('receipts', []) for step in item['result'].get('steps', [])]
        return {**output.get('result', {}),
            **({'result': 'ok', 'status': 'waiting'} if output.get('waiting') else {}),
            'behavior_graph_waiting': bool(output.get('waiting')),
            'behavior_graph_finished': bool(output.get('done')),
            'training_graph_run_id': run_id, 'node_id': output.get('node'),
            'training_transition_id': output.get('transition_id'),
            'training_graph_visit': max(0, output.get('visit', 0) - 1),
            'transition_count': output.get('visit', 0), 'graph_receipts': output.get('receipts', []),
            'steps': receipts, 'step_count': len(receipts), 'total_steps': len(receipts)}
