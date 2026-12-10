"""Durable event-driven behaviors on the existing LangGraph/step executor.

Only a routing pointer lives in the run index. Waiting Graphs hold no task or
device lease; each fresh event resumes their original checkpoint.
"""
from __future__ import annotations

import asyncio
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
from cloud.space.execution import ExecutionContext, use_context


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
    decision: dict
    observation_guard: dict | None
    frames: list[dict]
    root_reference: str
    root_revision: int
    entry_node: str
    entry_event_id: str | None
    returning: bool
    finishing: bool
    composite_exit: str | None
    execution_binding: dict | None
    execution_receipt_offset: int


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
        and deadline > now and now - ts <= (300 if event.get('id') == 'user.request' else 5))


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
    for frame in state.get('frames', []):
        if frame['prepared'].get('transient'):
            continue
        parent = next((row for row in store.list_records(state['unit_id'], space_id=ctx['space_id'])
                       if row['teaching_id'] == frame['reference']), None)
        if (parent is None or parent['desired_status'] != 'enabled'
                or parent['revision'] != frame['revision']):
            return False
    if ctx.get('response_policy_id'):
        from cloud.agents.common.training.responses.service import list_policies
        policy = next((row for row in list_policies(state['unit_id'], ctx['space_id'])
            if row['policy_id'] == ctx['response_policy_id']), None)
        if (policy is None or policy['desired_status'] != 'enabled'
                or policy['revision'] != ctx['response_policy_revision']):
            return False
    return True


def _lineage(state):
    return [{'teaching_id': frame['reference'], 'revision': frame['revision'],
             'transition_id': frame['transition_id']} for frame in state.get('frames', [])]


def _manual_root(state):
    root = state['frames'][0]['prepared'] if state.get('frames') else state['prepared']
    return root if root.get('transient') else None


def _public_position(state):
    return {'node_id': state.get('node'), 'teaching_id': state.get('reference'),
        'entry_node': state.get('entry_node'),
        'revision': state.get('revision'),
        'root_teaching_id': state.get('root_reference', state.get('reference')),
        'root_revision': state.get('root_revision', state.get('revision')),
        'behavior_path': [{'teaching_id': frame['reference'], 'revision': frame['revision'],
                           'node_id': frame['node'], 'transition_id': frame.get('transition_id')}
                          for frame in [*state.get('frames', []), state]]}


def _resume_position(state):
    return {key: deepcopy(state.get(key)) for key in ('reference', 'revision', 'node', 'visit')} | {
        'ancestors': _lineage(state)}


def _chain_graph(record, catalog, source, target):
    """A finite chain occupies one child frame and keeps its saved step IDs."""
    prepared = deepcopy(record)
    prepared['definition']['graph'] = {
        'entry': '__chain_start', 'terminals': ['__chain_end'],
        'nodes': [{**source, 'id': '__chain_start'}, {**target, 'id': '__chain_end'}],
        'decisions': [], 'transitions': [{'id': '__chain_steps', 'source': '__chain_start',
            'target': '__chain_end', 'trigger': None, 'conditions': [],
            'steps': deepcopy(record['definition']['steps']), 'situation': '', 'behavior': None}]}
    prepared['definition']['steps'] = []
    return prepared


def _matching(state, event, snapshot, *, automatic=False, check_conditions=True):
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
        if trigger and trigger.get('event_id') == 'user.request' and event and event.get('id') == 'user.request':
            from cloud.agents.common.training.events import validate_user_request_context
            validate_user_request_context(event, ExecutionContext(**state['context']), state['unit_id'])
            if event.get('requested_transition_id') not in (None, edge['id']):
                continue
        if automatic and trigger is not None:
            continue
        if not automatic and (trigger is None or not event or not event_matches(trigger, event)):
            continue
        conditions = evaluate_conditions(edge.get('conditions', []),
                {'state': snapshot, 'state_fresh': True,
                 'requester': state['context'].get('requester')}, now=time.time()) if check_conditions else []
        if any(reason['code'] == 'condition_unknown' for reason in conditions):
            raise ValueError('behavior_condition_unknown')
        if conditions:
            continue
        matches.append(edge)
    return matches


def _matching_decision(graph, edges):
    from cloud.agents.common.training.graph_definition import graph_decision
    decision = graph_decision(graph, edges)
    if decision is None and any(graph_decision(graph, [edge]) is not None for edge in edges):
        raise ValueError('behavior_decision_ambiguous')
    return decision


async def _select_branch(unit_id, policy, candidates, event, snapshot, space):
    """Reuse the original role Graph's bounded choice phase."""
    if unit_id == 'go2' or policy.get('agent_type') == 'robot':
        from cloud.agents.go2.workflows.free_explore import select_response
        return await select_response(policy, candidates, event or {}, space, snapshot)
    from cloud.agents.lamp.workflows.reactive import select_response
    return await invoke_blocking(select_response, policy, candidates, event or {}, space, snapshot)


async def _branch_choices(state, candidates):
    """Describe configured execution using current, same-partition resources."""
    catalog = state['prepared']['catalog']
    references = {}
    if any(edge.get('behavior') is not None for edge in candidates):
        from cloud.agents.common.training import store
        records = await invoke_blocking(store.list_records, state['unit_id'],
                                       space_id=state['context']['space_id'])
        references = {row['teaching_id']: row for row in records}
    transitions = {row['id']: row for row in catalog['transitions']}
    labels = catalog.get('presentation', {}).get('actions', {})
    choices = []
    for edge in candidates:
        choice = {'teaching_id': edge['id'], 'name': edge['id'],
                  'situation': edge.get('situation', ''), 'steps': deepcopy(edge['steps'])}
        definition = {'steps': edge['steps']}
        if edge.get('behavior') is not None:
            child = references.get(edge['behavior']['teaching_id'])
            if (child is None or child['desired_status'] != 'enabled'
                    or (child['unit_id'], child['space_id']) != (state['unit_id'], state['context']['space_id'])
                    or child['capability_hash'] != catalog['hash']
                    or state['context']['origin_kind'] not in child['definition']['origins']
                    or state['context']['origin_kind'] == 'agent_autonomous'
                       and child['loaded_revision'] != child['revision']):
                continue
            definition = child['definition']
            choice.update(name=child['name'], behavior_ref={
                'teaching_id': child['teaching_id'], 'revision': child['revision']},
                steps=deepcopy(definition.get('steps', [])))
        graph = definition.get('graph')
        if graph:
            from cloud.agents.common.training.graph_definition import reachable_nodes
            reachable = reachable_nodes(graph, [graph['entry']])
            steps = [step for transition in graph['transitions'] if transition['source'] in reachable
                     for step in transition['steps']]
        else:
            steps = definition['steps']
        action_names = list(dict.fromkeys(labels.get(transitions[key]['action'], transitions[key]['action'])
            for step in steps for key in step['transition_ids'] if key in transitions))
        choice['summary'] = ('完整状态图；动作：' + '、'.join(action_names) if graph
                             else '动作链：' + ' → '.join(action_names))
        choices.append(choice)
    return choices


async def _choose_branch(state, configuration, candidates, event, snapshot, ledger, space):
    from cloud.agents.common.training.graph_definition import decision_key
    from cloud.agents.common.training.responses.runtime import ResponseDecision, insufficient
    key = decision_key(configuration['source'], configuration.get('trigger'))
    frame_key = repr([(frame['reference'], frame['visit'], frame['transition_id'])
                      for frame in state.get('frames', [])])
    request_id = 'decision:' + str(state['visit']) + ':' + sha256(
        (state['reference'] + '\0' + frame_key + '\0' + key).encode()).hexdigest()[:24]
    identity = (state['unit_id'], state['thread_id'], state['run_id'], request_id)
    binding = {'source': configuration['source'], 'visit': state['visit'],
               'event_id': (event or {}).get('event_id'), 'revision': state['revision']}
    reserved = await invoke_blocking(ledger.reserve, *identity, 'behavior_decision', binding)
    if reserved['reservation'] == 'existing':
        return deepcopy((reserved.get('result') or {}).get('decision')
                        or insufficient('response_prior_decision_unknown'))
    if not candidates:
        decision = {'choice': 'skip', 'teaching_id': None,
                    'reason': 'response_no_condition_matched', 'evidence_refs': []}
    elif configuration['mode'] != 'agent':
        decision = ({'choice': 'select', 'teaching_id': candidates[0]['id'],
                     'reason': 'response_fixed' if configuration['mode'] == 'fixed'
                               else 'response_condition_matched', 'evidence_refs': []}
                    if len(candidates) == 1 else insufficient('response_conditions_ambiguous'))
    else:
        record = state['prepared']['record']
        policy = {'unit_id': state['unit_id'], 'name': record['name'],
                  'agent_type': state['prepared']['catalog'].get('agent_type'),
                  'definition': {'mode': 'agent', 'instructions': configuration['instructions']}}
        # These identities are branch choices, never newly saved teachings or
        # model-authored actions. Execution still resolves the original edge.
        choices = await _branch_choices(state, candidates)
        try:
            # Observation tools inherit the original actor, goal and run. The
            # module default SYSTEM_CONTEXT must never authorize perception.
            trusted = _decision_context(state, event)
            with use_context(trusted):
                if choices:
                    deadlines = [value for value in ((event or {}).get('deadline'), trusted.expires_at)
                                 if type(value) in (int, float) and math.isfinite(value) and value > 0]
                    if deadlines and min(deadlines) <= time.time():
                        answer = insufficient('response_context_expired')
                    else:
                        inference = _select_branch(state['unit_id'], policy, choices, event, snapshot, space)
                        answer = (await asyncio.wait_for(inference, min(deadlines) - time.time())
                                  if deadlines else await inference)
                else:
                    answer = insufficient('response_no_available_behavior')
            decision = ResponseDecision.model_validate({key: answer[key] for key in
                ResponseDecision.model_fields if key in answer}).model_dump()
            if answer.get('decision_basis') is not None:
                decision['decision_basis'] = deepcopy(answer['decision_basis'])
            # This sidecar is supplied by the role's observation adapter only;
            # ResponseDecision has no field through which the model can set it.
            if isinstance(answer.get('observation_receipt'), dict):
                decision['observation_receipt'] = deepcopy(answer['observation_receipt'])
            if decision['choice'] == 'select':
                selected = next((choice for choice in choices
                                 if choice['teaching_id'] == decision['teaching_id']), None)
                if selected is None:
                    decision = insufficient('response_selection_not_a_candidate')
                elif selected.get('behavior_ref'):
                    decision['behavior_ref'] = deepcopy(selected['behavior_ref'])
        except Exception:
            decision = insufficient('response_judgment_unavailable')
    await invoke_blocking(ledger.mark_result, *identity, {'result': 'ok', 'decision': decision})
    return decision


def _decision_context(state, event):
    return replace(ExecutionContext(**state['context']),
        training_graph_run_id=state['run_id'], training_ref=state['reference'],
        training_revision=state['revision'], training_graph_event=event)


def _decision_observation_current(state, decision, event, snapshot):
    """Validate role-owned observation provenance against this exact choice.

    An admitted event keeps its original age and ID. Only the original Go2
    observation adapter may confirm that its source is still current; generic
    decisions and receipts from another run cannot extend the admission.
    """
    receipt = (decision or {}).get('observation_receipt')
    if not isinstance(receipt, dict) or not isinstance(event, dict):
        return False
    deadline = event.get('deadline')
    expires = state['context'].get('expires_at', 0)
    if (type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= time.time()
            or expires and expires <= time.time()):
        return False
    expected = {'event_id': event.get('event_id'), 'deadline': deadline,
        'training_graph_run_id': state['run_id'], 'training_ref': state['reference'],
        'training_revision': state['revision'], 'session_id': state['context']['session_id'],
        'goal_revision': state['context'].get('goal_revision', 0), 'device_epoch': state.get('epoch')}
    if any(receipt.get(key) != value for key, value in expected.items()):
        return False
    try:
        from cloud.agents.go2.workflows.response_observation import response_observation_current
        with use_context(_decision_context(state, event)):
            return response_observation_current(receipt, event, snapshot) is True
    except Exception:
        return False


def _observation_guard(state, decision, event):
    if not isinstance((decision or {}).get('observation_receipt'), dict):
        return None
    return {'receipt': deepcopy(decision['observation_receipt']), 'event': deepcopy(event),
            'scope': {key: deepcopy(state[key]) for key in
                      ('run_id', 'reference', 'revision', 'context', 'epoch')}}


def _observation_guard_current(state, snapshot):
    guard = state.get('observation_guard')
    return (isinstance(guard, dict) and _decision_observation_current(
        guard['scope'], {'observation_receipt': guard['receipt']}, guard['event'], snapshot))


def _inherited_observation_current(state, event, snapshot):
    guard = state.get('observation_guard')
    return (isinstance(event, dict) and bool(state.get('frames'))
        and state.get('entry_event_id') == event.get('event_id')
        and isinstance(guard, dict) and guard['event'].get('event_id') == event.get('event_id')
        and _observation_guard_current(state, snapshot))


def _publish_branch(state, decision, event):
    try:
        from cloud.api.intents import publish_agent_event
        frame_key = sha256(repr(_lineage(state)).encode()).hexdigest()[:16]
        step_id = state['run_id'] + ':decision:' + state['reference'] + ':' + frame_key + ':' + str(state['visit'])
        automatic = state['context'].get('origin_kind') == 'agent_autonomous'
        publish_agent_event('agent_progress', agent_id=state['unit_id'],
            scope='space' if automatic else 'session',
            session_id='' if automatic else state['context']['session_id'],
            space_id=state['context']['space_id'], context_scope='process',
            run_id=state['run_id'], step_id=step_id,
            event_id=step_id + ':result', source_event_id=step_id + ':result',
            teaching_id=state['reference'], revision=state['revision'],
            training_graph_run_id=state['run_id'], training_graph_visit=state['visit'],
            root_teaching_id=state.get('root_reference', state['reference']),
            root_revision=state.get('root_revision', state['revision']),
            training_transition_id=decision.get('teaching_id'),
            response_policy_id=state['context'].get('response_policy_id'),
            response_policy_revision=state['context'].get('response_policy_revision'),
            observation_event_id=(event or {}).get('event_id'),
            goal_revision=state['context'].get('goal_revision'),
            stage='observed', fact_kind='decision', result_kind='decision',
            status='ok', tool='select_response', decision_basis=decision.get('decision_basis'),
            public_result={'result': 'ok', 'choice': decision['choice'],
                           'reason': decision.get('reason', '')})
    except Exception:
        pass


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


def _finite_lamp_completion(state, node, snapshot):
    """A finite blink ends at a declared restoration state, not BLINKING.

    Only a real final edge receipt and fresh observed restoration can finish
    the Graph. This exception never selects a later transition's source state.
    """
    if node['field'] != 'ism' or node['value'] != 'BLINKING':
        return False
    graph = state['prepared']['record']['definition']['graph']
    if not state.get('finishing') and state['node'] not in graph['terminals']:
        return False
    receipts = state.get('receipts') or []
    steps = (receipts[-1].get('result') or {}).get('steps') if receipts else []
    last = steps[-1] if steps else {}
    count = (last.get('params') or {}).get('count', 0)
    if last.get('action') != 'BLINK' or type(count) is not int or count <= 0:
        return False
    from cloud.agents.common.training.execution_events import terminal_phase
    if terminal_phase(last.get('result') or {}) != 'ended':
        return False
    transitions = state['prepared']['catalog']['transitions']
    restoration = {edge['dst'] for edge in transitions
                   if edge['state_field'] == node['field'] and edge['src'] == node['value']
                   and edge['trigger'] == 'BLINK_DONE' and not edge['action']}
    invoked = next((edge for edge in transitions if edge['id'] == last.get('transition_id')), None)
    if invoked is None or snapshot.get(node['field']) not in restoration:
        return False
    return invoked['src'] not in restoration or snapshot[node['field']] == invoked['src']


def _event_owner(state, event, snapshot):
    """Find an explicitly configured handler, deepest frame first."""
    frames = state.get('frames', [])
    candidates = [(len(frames), state)]
    candidates.extend((depth, {**state, **frames[depth], 'frames': frames[:depth]})
                      for depth in reversed(range(len(frames))))
    for depth, owner in candidates:
        try:
            triggered = _matching(owner, event, snapshot, check_conditions=False)
            decision = _matching_decision(owner['prepared']['record']['definition']['graph'], triggered)
            matches = _matching(owner, event, snapshot)
        except ValueError as exc:
            # An ancestor entry pose is not an implicit handler for another
            # physical pose. Actual composite exits are validated separately.
            if depth != len(frames) and str(exc) == 'source_state_unavailable':
                continue
            return {'depth': depth, 'error': str(exc), 'matches': [], 'decision': None}
        if matches or decision is not None:
            return {'depth': depth, 'matches': matches, 'decision': decision}
    return None


def active_event_intent(unit_id: str, event: dict, snapshot: dict,
                        *, space_id: str = 'main') -> dict | None:
    """Resolve internal ownership before global event rules, without executing."""
    if not isinstance(event, dict) or not isinstance(event.get('event_id'), str):
        return None
    if event.get('id') == 'user.request':
        return None  # Only the authenticated explicit-request adapter can resume these.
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
    owner = _event_owner(state, event, snapshot)
    if owner is None:
        return None
    return {'matched': True, 'state': state, 'event': deepcopy(event),
            'resume_depth': owner['depth'],
            **({'error': owner['error']} if owner.get('error') else {}),
            'ambiguous': len(owner['matches']) != 1 and owner['decision'] is None}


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
    if intent.get('resume_depth') is not None:
        prepared['graph_resume_depth'] = intent['resume_depth']
        prepared['graph_resume_position'] = _resume_position(state)
    prepared['graph_root_ref'] = state.get('root_reference', state['reference'])
    prepared['graph_root_revision'] = state.get('root_revision', state['revision'])
    manual = _manual_root(state)
    if manual:
        context = replace(context, manual_behavior=manual)
    return prepared, context, state['run_id']


def cancel_active_behavior(unit_id: str, *, space_id='main') -> None:
    index = FileRunIndex()
    pointer = index.active_behavior(unit_id, space_id)
    if pointer:
        # Revoke dispatch first. A waiter may already be resuming while its
        # last durable checkpoint still says waiting=True.
        index.clear_active_behavior(unit_id, space_id, pointer['graph_run_id'])
        try:
            saver = FileCheckpointSaver()
            with saver.try_run_lock(pointer['thread_id']) as acquired:
                if not acquired:
                    return  # The live invocation owns its real terminal receipt.
                state = _head(pointer, saver)
                # Idle waits own no physical work; inspect only while holding
                # the same run lock as resume, after revocation is visible.
                if state and state.get('waiting') and not state.get('done'):
                    from cloud.agents.common.training.execution_events import finish_graph_executions
                    finish_graph_executions(state, {'result': 'cancelled', 'error': 'behavior_cancelled'})
        except (OSError, ValueError):
            pass  # Optional event attribution cannot prevent cancellation.


def active_observations(unit_id: str, snapshot: dict, *, space_id='main') -> list[dict]:
    """Demand-only projection for current internal visual waiting events."""
    pointer = FileRunIndex().active_behavior(unit_id, space_id)
    state = _head(pointer)
    if not state or state.get('done') or not _current(state, snapshot):
        return []
    return [{'teaching_id': frame['reference'], 'revision': frame['revision'],
             'definition': {'trigger': deepcopy(edge['trigger'])}}
        for frame in [state, *reversed(state.get('frames', []))]
        for edge in frame['prepared']['record']['definition']['graph']['transitions']
        if edge['source'] == frame['node'] and edge.get('trigger')]


async def run_behavior_graph(prepared, context, *, run_id, snapshot, ordered,
                              execute, before_step=None, after_step=None,
                              observe=None, refresh_observation=None, decision_space=None):
    from cloud.agents.common.training.graph_definition import project_transition
    from cloud.agents.common.training.events import validate_trigger_event
    from cloud.agents.common.training.execution_events import (
        bind_execution, start_execution, finish_execution, finish_graph_executions,
        graph_steps, invocation_id,
    )

    unit_id = prepared['unit_id']
    key = sha256('\0'.join((context.space_id, unit_id, context.session_id, run_id,
                            prepared.get('graph_root_ref', prepared['training_ref']),
                            str(prepared.get('graph_root_revision', prepared['training_revision'])))).encode()).hexdigest()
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
        if current.get(node['field']) != node['value'] and not _finite_lamp_completion(state, node, current):
            return {'done': True, 'waiting': False, 'result': {'result': 'blocked',
                'error': 'state_unknown' if current.get(node['field']) is None else 'source_state_unavailable'}}
        try:
            await invoke_blocking(start_execution, state.get('execution_binding'))
        except ValueError as exc:
            return {'done': True, 'waiting': False, 'result': {'result': 'blocked', 'error': str(exc)}}
        if state.get('finishing') or state['node'] in graph['terminals']:
            await invoke_blocking(finish_execution, state.get('execution_binding'), {'result': 'ok'},
                                 steps=graph_steps(state, state), cause=state.get('cause'))
            return {'done': not bool(state.get('frames')), 'returning': bool(state.get('frames')),
                    'finishing': False, 'waiting': False, 'result': {'result': 'ok'}}
        event = state.get('event')
        if (event is not None and not _fresh(event)
                and not await invoke_blocking(_inherited_observation_current, state, event, current)):
            return {'event': None, 'waiting': True, 'wait_since': time.time(),
                    'result': {'result': 'waiting', 'error': 'behavior_event_expired'}}
        try:
            parent_event = bool(event is not None and (state.get('composite_exit')
                or event.get('id') == 'user.request' and event.get('requested_transition_id')))
            available = _matching(state, event if parent_event else None, current,
                                  automatic=not parent_event, check_conditions=False)
            matches = _matching(state, event if parent_event else None, current, automatic=not parent_event)
            decision_config = _matching_decision(graph, available)
            if not matches and decision_config is None and event is not None:
                available = _matching(state, event, current, check_conditions=False)
                matches = _matching(state, event, current)
                decision_config = _matching_decision(graph, available)
        except ValueError as exc:
            return {'done': True, 'waiting': False,
                    'result': {'result': 'blocked', 'error': str(exc)}}
        if not matches and decision_config is None:
            return {'waiting': True, 'event': None, 'wait_since': time.time(),
                    'started': True, 'result': {'result': 'waiting'}}
        if len(matches) != 1 and decision_config is None:
            return {'waiting': True, 'event': None, 'wait_since': time.time(),
                    'result': {'result': 'waiting', 'error': 'behavior_transition_ambiguous'}}
        admitted = available[0] if decision_config else matches[0]
        if admitted.get('trigger') is not None:
            try:
                validate_trigger_event(admitted['trigger'], event, state['prepared']['catalog'], now=time.time())
            except ValueError as exc:
                return {'waiting': True, 'event': None, 'wait_since': time.time(),
                        'result': {'result': 'waiting', 'error': str(exc)}}
        if event:
            inherited = (state.get('entry_event_id') == event['event_id']
                and state.get('frames') and state['visit'] == 0 and state['node'] == graph['entry'])
            ownership = _event_identity(unit_id, event['event_id'])
            if inherited:
                prior_owner = await invoke_blocking(ledger.read, *ownership)
                owner = (prior_owner or {}).get('result') or {}
                if (owner.get('graph_run_id'), owner.get('thread_id')) != (run_id, thread_id):
                    return {'done': True, 'waiting': False,
                            'result': {'result': 'blocked', 'error': 'behavior_event_ownership_changed'}}
                frame_key = repr([(frame['reference'], frame['visit'], frame['transition_id'])
                                  for frame in state['frames']])
                stage = 'entry-event:' + sha256(frame_key.encode()).hexdigest()[:24] + ':'
            else:
                stage = 'event:'
            identity = (unit_id, thread_id, run_id, stage + event['event_id'])
            reserved = await invoke_blocking(ledger.reserve, *identity, 'behavior_event',
                                            {'event_id': event['event_id']})
            if reserved['reservation'] == 'existing':
                return {'waiting': True, 'event': None, 'wait_since': time.time(),
                        'result': {'result': 'waiting', 'replayed': True}}
            await invoke_blocking(ledger.mark_result, *identity,
                {'result': 'ok', 'transition_id': matches[0]['id'] if len(matches) == 1 else None,
                 'visit': state['visit']})
            if not inherited:
                owned = await invoke_blocking(ledger.reserve, *ownership, 'behavior_event',
                    {'event_id': event['event_id']})
                if owned['reservation'] == 'existing':
                    return {'waiting': True, 'event': None, 'wait_since': time.time(),
                            'result': {'result': 'waiting', 'replayed': True}}
                await invoke_blocking(ledger.mark_result, *ownership,
                    {'result': 'ok', 'graph_run_id': run_id, 'thread_id': thread_id})
        decision = None
        if decision_config is not None:
            from cloud.agents.common.training.workflow import _call
            space = (await _call(decision_space) if decision_space is not None
                     and decision_config['mode'] == 'agent' else {})
            decision = await _choose_branch(state, decision_config, matches, event, current, ledger, space)
            # Inference may await a model. Recheck the original goal, device
            # connection, and record version before exposing or executing it.
            fresh_state = await current_snapshot()
            if not await invoke_blocking(_current, state, fresh_state):
                return {'done': True, 'waiting': False,
                        'result': {'result': 'cancelled', 'error': 'behavior_context_changed'}}
            # A choice to do nothing is a completed decision, not an action
            # awaiting fresh dispatch evidence. Preserve it even when model
            # latency has aged the trigger; ownership was rechecked above.
            if decision['choice'] != 'select':
                _publish_branch(state, decision, event)
                return {'done': True, 'waiting': False, 'decision': decision,
                        'result': {'result': 'ok', 'choice': decision['choice'],
                                   'skipped': True, 'reason': decision.get('reason', '')}}
            observed = decision.get('observation_receipt') is not None
            observation_current = (await invoke_blocking(
                _decision_observation_current, state, decision, event, fresh_state) if observed else
                await invoke_blocking(_inherited_observation_current, state, event, fresh_state))
            if (observed and not observation_current or
                    admitted.get('trigger') is not None and not _fresh(event) and not observation_current):
                _publish_branch(state, decision, event)
                return {'done': True, 'waiting': False, 'decision': decision,
                        'result': {'result': 'blocked', 'error':
                            'behavior_observation_expired' if observed else 'behavior_event_expired'}}
            try:
                still_available = _matching(state, event, fresh_state,
                    automatic=admitted.get('trigger') is None)
                if decision['choice'] == 'select' and decision['teaching_id'] not in {
                        row['id'] for row in still_available}:
                    raise ValueError('behavior_condition_changed')
            except ValueError as exc:
                return {'done': True, 'waiting': False,
                        'result': {'result': 'blocked', 'error': str(exc)}}
            _publish_branch(state, decision, event)
            edge = next(row for row in matches if row['id'] == decision['teaching_id'])
        else:
            edge = matches[0]
        guard = _observation_guard(state, decision, event) if (
            decision or {}).get('observation_receipt') is not None else state.get('observation_guard')
        return {'transition_id': edge['id'], 'waiting': False,
                'cause': event or state.get('cause'), 'decision': decision, 'observation_guard': guard,
                'returning': False, 'entry_event_id': None, 'result': {'result': 'executing'}}

    async def wait(state):
        resumed = interrupt({'kind': 'behavior_event', 'training_ref': state['reference'],
            'training_revision': state['revision'], 'node_id': state['node'],
            'training_graph_run_id': state['run_id']})
        if isinstance(resumed, dict) and 'behavior_resume_event' in resumed:
            event, depth = resumed['behavior_resume_event'], resumed['depth']
            if (resumed.get('position') != _resume_position(state) or not _fresh(event)
                    or event['ts'] < state.get('wait_since', 0)):
                return {'done': True, 'waiting': False,
                        'result': {'result': 'blocked', 'error': 'behavior_event_context_changed'}}
            frames = state.get('frames', [])
            if type(depth) is not int or not 0 <= depth <= len(frames):
                return {'done': True, 'waiting': False,
                        'result': {'result': 'blocked', 'error': 'behavior_ancestry_invalid'}}
            if depth < len(frames):
                parent = frames[depth]
                for abandoned in [state, *reversed(frames[depth + 1:])]:
                    await invoke_blocking(finish_execution, abandoned.get('execution_binding'),
                        {'result': 'cancelled', 'error': 'behavior_parent_event'},
                        steps=graph_steps(state, abandoned))
                return {**parent, 'frames': frames[:depth], 'event': event,
                        'waiting': False, 'returning': False, 'decision': None,
                        'entry_event_id': None,
                        'composite_exit': parent['transition_id']}
            return {'event': event, 'entry_event_id': None, 'waiting': False, 'observation_guard': None}
        return {'event': resumed, 'entry_event_id': None, 'waiting': False, 'observation_guard': None}

    async def run_edge(state):
        record = project_transition(state['prepared']['record'], state['transition_id'])
        chain = state['prepared'].get('chain') is True
        ctx = replace(context, training_transition_id=None if chain else state['transition_id'],
            training_graph_run_id=run_id, training_graph_visit=state['visit'],
            training_graph_event=state.get('cause'), training_graph_started=state['started'],
            training_graph_start_event=context.training_graph_start_event or context.trigger_event,
            training_ancestors=_lineage(state) or None, manual_behavior=_manual_root(state))
        edge_prepared = {**state['prepared'], 'record': record, 'steps': record['definition']['steps']}
        frame_key = sha256(repr([(frame['reference'], frame['visit'], frame['transition_id'])
                                for frame in state.get('frames', [])]).encode()).hexdigest()[:16]
        edge_run = run_id + (':frame:' + frame_key if state.get('frames') else '')
        edge_run += ':transition:' + str(state['visit']) + ':' + state['transition_id']
        async def before_observed_step(resolved, trusted):
            # Only admission of the selected action is bound to the observation;
            # completed steps and uncertain physical receipts retain their IDs.
            if (not trusted.response_action_started and not resolved.get('skip')
                    and state.get('observation_guard') is not None):
                current = await current_snapshot()
                if (not await invoke_blocking(_current, state, current) or
                        not await invoke_blocking(_observation_guard_current, state, current)):
                    return {'result': 'blocked', 'error': 'behavior_observation_expired'}
            if before_step is not None:
                from cloud.agents.common.training.workflow import _call
                return await _call(before_step, resolved, trusted)
            return None

        if state.get('observation_guard') is not None:
            from cloud.go2.dispatch_guard import semantic_observation_scope
            with semantic_observation_scope(run_id,
                    lambda trusted, current: _observation_guard_current(state, current)):
                return await ordered(edge_prepared, ctx, run_id=edge_run, snapshot=snapshot,
                    execute=execute, before_step=before_observed_step, after_step=after_step,
                    observe=observe, refresh_observation=refresh_observation, decision_space=decision_space)
        return await ordered(edge_prepared, ctx, run_id=edge_run, snapshot=snapshot,
            execute=execute, before_step=before_observed_step, after_step=after_step,
            observe=observe, refresh_observation=refresh_observation, decision_space=decision_space)

    async def transition(state):
        result = await run_edge(state)
        identity = {'training_graph_run_id': run_id,
                    'training_transition_id': state['transition_id'], 'training_graph_visit': state['visit']}
        receipts = [*state.get('receipts', []), {**identity, 'result': result}]
        if result.get('result') != 'ok':
            return {'done': True, 'waiting': False, 'result': {**result, **identity}, 'receipts': receipts}
        edge = next(row for row in state['prepared']['record']['definition']['graph']['transitions']
                    if row['id'] == state['transition_id'])
        finished = edge.get('completion') == 'finish'
        dispatched = any((step.get('result') or {}).get('result') == 'ok'
                         and not (step.get('result') or {}).get('skipped')
                         for step in result.get('steps', []))
        return {'node': edge['target'], 'visit': state['visit'] + 1, 'event': None,
                'observation_guard': None if dispatched else state.get('observation_guard'),
                'finishing': finished,
                'started': True, 'receipts': receipts, 'composite_exit': None, 'entry_event_id': None,
                'result': {**result, **identity}}

    async def enter_child(state):
        from cloud.agents.common.training import store
        from cloud.agents.common.training.graph_definition import graph_transition, validate_behavior_references
        from cloud.agents.common.training.policy import validate_definition
        edge = graph_transition(state['prepared']['record'], state['transition_id'])
        def bind():
            with store.partition_lock(unit_id, space_id=context.space_id) as data:
                parent = state['prepared']['record']
                validate_behavior_references(parent, data['records'], state['prepared']['catalog'])
                child = deepcopy(data['records'][edge['behavior']['teaching_id']])
                selected = (state.get('decision') or {}).get('behavior_ref')
                if selected and selected != {'teaching_id': child['teaching_id'], 'revision': child['revision']}:
                    raise ValueError('behavior_reference_changed')
                if context.origin_kind not in child['definition']['origins']:
                    raise ValueError('behavior_reference_origin_unavailable')
                if context.origin_kind == 'agent_autonomous' and child['loaded_revision'] != child['revision']:
                    raise ValueError('awaiting_load')
                child['definition'] = validate_definition(child['definition'], state['prepared']['catalog'])
                return child
        try:
            current = await current_snapshot()
            if not await invoke_blocking(_current, state, current):
                raise ValueError('behavior_context_changed')
            if (state.get('observation_guard') is not None
                    and not await invoke_blocking(_observation_guard_current, state, current)):
                raise ValueError('behavior_observation_expired')
            child = await invoke_blocking(bind)
            frames = list(state.get('frames', []))
            if len(frames) >= 16 or child['teaching_id'] in [state['reference'], *[f['reference'] for f in frames]]:
                raise ValueError('behavior_reference_cycle')
            parent_frame = {key: deepcopy(state.get(key)) for key in
                ('prepared', 'reference', 'revision', 'node', 'visit', 'transition_id', 'cause', 'started', 'epoch',
                 'execution_binding', 'execution_receipt_offset')}
            frames.append(parent_frame)
            chain = child['definition'].get('graph') is None
            if chain:
                graph = state['prepared']['record']['definition']['graph']
                source = next(node for node in graph['nodes'] if node['id'] == edge['source'])
                target = next(node for node in graph['nodes'] if node['id'] == edge['target'])
                child = _chain_graph(child, state['prepared']['catalog'], source, target)
            child_prepared = {**state['prepared'], 'record': child,
                'training_ref': child['teaching_id'], 'training_revision': child['revision'],
                'steps': [], 'transient': False, 'chain': chain}
            binding = await invoke_blocking(bind_execution, child, context, invocation_id(run_id, frames),
                cause=state.get('cause'), root_run_id=run_id,
                parent_run_id=(state.get('execution_binding') or {}).get('run_id') or run_id)
            return {'frames': frames, 'prepared': child_prepared, 'reference': child['teaching_id'],
                'revision': child['revision'], 'node': child['definition']['graph']['entry'],
                'visit': 0, 'transition_id': None, 'event': deepcopy(state.get('event')),
                'entry_event_id': (state.get('event') or {}).get('event_id'), 'returning': False,
                'execution_binding': binding, 'execution_receipt_offset': len(state.get('receipts') or []),
                'waiting': False, 'decision': None, 'result': {'result': 'executing'}}
        except ValueError as exc:
            return {'done': True, 'waiting': False,
                    'result': {'result': 'blocked', 'error': str(exc)}}

    async def return_child(state):
        from cloud.agents.common.training.graph_definition import graph_transition
        frames = list(state['frames'])
        parent = frames.pop()
        edge = graph_transition(parent['prepared']['record'], parent['transition_id'])
        if edge['behavior']['completion'] == 'finish':
            return {'done': True, 'waiting': False, 'returning': False,
                    'result': {'result': 'ok'}}
        return {**parent, 'frames': frames, 'node': edge['target'], 'visit': parent['visit'] + 1,
            'event': None, 'entry_event_id': None, 'started': True, 'returning': False, 'waiting': False,
            'decision': None, 'result': {'result': 'ok'}}

    async def route_next(state):
        if state.get('done'):
            return END
        if state.get('returning'):
            return 'return_child'
        if state.get('waiting'):
            return 'wait_event'
        edge = next(row for row in state['prepared']['record']['definition']['graph']['transitions']
                    if row['id'] == state['transition_id'])
        return 'enter_child' if edge.get('behavior') is not None else 'transition'

    async def after_stage(state):
        return END if state.get('done') else 'route'

    graph = StateGraph(BehaviorState)
    graph.add_node('route', route)
    graph.add_node('wait_event', wait)
    graph.add_node('transition', transition)
    graph.add_node('enter_child', enter_child)
    graph.add_node('return_child', return_child)
    graph.add_edge(START, 'route')
    graph.add_conditional_edges('route', route_next,
        {END: END, 'wait_event': 'wait_event', 'transition': 'transition',
         'enter_child': 'enter_child', 'return_child': 'return_child'})
    graph.add_conditional_edges('enter_child', after_stage,
                                {END: END, 'route': 'route'})
    graph.add_conditional_edges('return_child', after_stage,
                                {END: END, 'route': 'route'})
    graph.add_conditional_edges('wait_event', after_stage,
                                {END: END, 'route': 'route'})
    graph.add_conditional_edges('transition', after_stage,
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
            return {**prior['result'], **reconciliation, **_public_position(prior),
                    'replayed': True, 'behavior_graph_finished': True,
                    'training_graph_run_id': run_id}
        if prior and not prepared.get('graph_resume_event'):
            return {**prior.get('result', {}), **_public_position(prior),
                    **({'result': 'ok', 'status': 'waiting'} if prior.get('waiting') else {}),
                    'replayed': True, 'behavior_graph_waiting': bool(prior.get('waiting')),
                    'behavior_graph_finished': False, 'training_graph_run_id': run_id}
        if prior:
            occurrence = prepared['graph_resume_event']
            if prepared.get('graph_resume_depth') is not None:
                occurrence = {'behavior_resume_event': occurrence, 'depth': prepared['graph_resume_depth'],
                              'position': prepared.get('graph_resume_position')}
            payload = Command(resume=occurrence)
        else:
            active = index.active_behavior(unit_id, context.space_id)
            active_state = await invoke_blocking(_head, active, saver)
            if active_state and not active_state.get('done') and await invoke_blocking(
                    _current, active_state, await current_snapshot()):
                return {'result': 'blocked', 'error': 'behavior_graph_busy'}
            graph_def = prepared['record']['definition']['graph']
            entry_node = prepared.get('manual_entry_node', graph_def['entry']) if prepared.get('transient') else graph_def['entry']
            if prepared.get('saved_user_transition_id'):
                # Explicit entry selection is resolved against the exact saved graph.
                selected = next((edge for edge in graph_def['transitions']
                    if edge['id'] == prepared['saved_user_transition_id']), None)
                if (context.origin_kind != 'user_delegated' or context.manual_behavior is not prepared
                        or not selected or (selected.get('trigger') or {}).get('event_id') != 'user.request'):
                    return {'result': 'blocked', 'error': 'user_transition_requires_user_request'}
                entry_node = selected['source']
            if context.response_policy_id:
                from cloud.agents.common.training import service, store
                def admit():
                    with store.partition_lock(unit_id, space_id=context.space_id) as data:
                        return service.validate_response_application(context, prepared['record'],
                            prepared['catalog'], data['response_policies'], data['records'], require_fresh=True)
                try:
                    policy = await invoke_blocking(admit)
                    from cloud.agents.common.training.responses.validation import selected_candidate
                    candidate = selected_candidate(policy, prepared['training_ref'], context.response_entry_node)
                    entry_node = candidate.get('entry_node') or graph_def['entry']
                except ValueError as exc:
                    return {'result': 'blocked', 'error': str(exc)}
            stored = {name: deepcopy(prepared[name]) for name in
                ('unit_id', 'record', 'catalog', 'steps', 'training_ref', 'training_revision',
                 'training_overrides', 'transient', 'response_policy_id', 'response_policy_revision',
                 'response_entry_node')
                if name in prepared}
            ctx = asdict(context)
            ctx.update(manual_behavior=None, behavior_draft=None)
            occurrence = prepared.get('trigger_event') or context.trigger_event
            binding = (await invoke_blocking(bind_execution, prepared['record'], context, run_id,
                cause=occurrence) if not prepared.get('transient') else None)
            payload = {'run_id': run_id, 'thread_id': thread_id, 'unit_id': unit_id, 'reference': prepared['training_ref'],
                'revision': prepared['training_revision'], 'context': ctx, 'prepared': stored,
                'root_reference': prepared['training_ref'], 'root_revision': prepared['training_revision'],
                'entry_node': entry_node,
                'frames': [], 'returning': False,
                'execution_binding': binding, 'execution_receipt_offset': 0,
                'node': entry_node, 'visit': 0, 'started': False,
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
            await invoke_blocking(finish_graph_executions, output)
            await invoke_blocking(index.clear_active_behavior, unit_id, context.space_id, run_id)
        receipts = [dict(step, training_graph_run_id=run_id,
                         training_transition_id=item['training_transition_id'],
                         training_graph_visit=item['training_graph_visit'])
                    for item in output.get('receipts', []) for step in item['result'].get('steps', [])]
        return {**output.get('result', {}),
            **({'result': 'ok', 'status': 'waiting'} if output.get('waiting') else {}),
            'behavior_graph_waiting': bool(output.get('waiting')),
            'behavior_graph_finished': bool(output.get('done')),
            'training_graph_run_id': run_id, **_public_position(output),
            **({'decision': output['decision']} if output.get('decision') else {}),
            'training_transition_id': output.get('transition_id'),
            'training_graph_visit': max(0, output.get('visit', 0) - 1),
            'transition_count': output.get('visit', 0), 'graph_receipts': output.get('receipts', []),
            'steps': receipts, 'step_count': len(receipts), 'total_steps': len(receipts)}
