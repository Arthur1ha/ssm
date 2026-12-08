"""Adapt shared device events to Go2's existing teaching Graph.

No autonomous loop is started here. Confirmed teachings keep the same body,
lease, user-goal and real-completion gates as camera-triggered teachings.
Ordinary peer messages remain owned by their original peer invocation.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import sha256
import math
import time

from cloud.space.execution import ExecutionContext


async def handle_shared_event(event: dict, *, context: ExecutionContext | None = None) -> dict:
    """Handle one trusted shared occurrence using the original event Graph.

    API ingress schedules this coroutine after accepting the source fact. A
    stable event/run identity makes duplicate delivery reuse the teaching's
    checkpoint and effects rather than dispatching a new physical action.
    """
    from cloud.agents.common.checkpoint import FileCheckpointSaver
    from cloud.agents.common.runner import invoke_blocking
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.agents.go2.personality.profile import get_profile
    from cloud.agents.go2.workflows.free_explore import build_motivation_graph
    from cloud.go2.card import _build_go2_card
    from cloud.go2.connection import go2
    from cloud.go2.control import control_lease
    from cloud.go2.models import get_text_llm
    from cloud.go2.service import drive, run_training_behavior, training_behavior_busy
    from cloud.go2.space_context import prompt_space_context
    from cloud.go2.state import STABLE_BODY_STATES
    from cloud.space.user_goals import get_goal_registry

    now = time.time()
    if (not isinstance(event, dict) or event.get('id') not in {
            'device.state_changed', 'device.parameter_changed',
            'device.action_started', 'device.action_completed', 'system.timer'}
            or event.get('source_unit_id') == 'go2'
            or event.get('id') == 'system.timer' and event.get('target_unit_id') != 'go2'
            or not isinstance(event.get('event_id'), str)
            or type(event.get('deadline')) not in (int, float)
            or not math.isfinite(event['deadline']) or event['deadline'] <= now):
        return {'result': 'blocked', 'error': 'shared_event_unavailable'}
    event = dict(event)
    revision = event.get('goal_revision')
    if revision is None:
        revision = get_goal_registry().current()['revision']
    elif type(revision) is not int or revision <= 0:
        return {'result': 'blocked', 'error': 'shared_event_goal_unbound'}
    if not get_goal_registry().is_current(revision):
        return {'result': 'cancelled', 'error': 'newer_user_goal'}
    key = sha256(('go2\0' + event['event_id']).encode()).hexdigest()
    run_id = 'shared_' + key
    snapshot = go2.state_snapshot()
    epoch = snapshot.get('epoch')
    execution = replace(context, actor='visitor', persist=False,
                        origin_kind='agent_autonomous', expires_at=math.ceil(now + 180),
                        goal_revision=revision, trigger_event=event) if context is not None else ExecutionContext(
        'go2-shared-events', 'visitor', False, 'main', 'agent_autonomous',
        math.ceil(now + 180), goal_revision=revision, trigger_event=event)
    execution = replace(execution, training_run_id=run_id)

    def available(trusted):
        current = go2.state_snapshot()
        runtime = getattr(go2, 'runtime', None)
        if (not go2.is_connected or current.get('epoch') != epoch
                or not get_goal_registry().is_current(revision)
                or trusted.expires_at <= time.time()
                or current.get('control_mode') == 'remote'
                or current.get('pending_action') or current.get('navigation_active')
                or current.get('velocity_requested')
                or current.get('life_state') in {None, 'rest'}
                or getattr(drive, '_user_handoff_in_progress', False)
                or getattr(drive, '_pending_question_id', None)
                or training_behavior_busy(trusted)
                or runtime is not None and runtime.active_reason()):
            return False
        if (current.get('life_state') == 'play' and
                (current.get('life_task_id') != run_id
                 or current.get('life_owner') != trusted.session_id)):
            return False
        lease = control_lease.snapshot()
        return lease is None or lease.owner_session_id == trusted.session_id

    if (not available(execution) or snapshot.get('body_state') not in STABLE_BODY_STATES
            or snapshot.get('body_telemetry_fresh') is not True):
        return {'result': 'blocked', 'error': 'shared_teaching_device_unavailable'}
    card = _build_go2_card()
    await invoke_blocking(service.load_runtime, card, execution)
    if not available(execution) or event['deadline'] <= time.time():
        return {'result': 'blocked', 'error': 'shared_event_unavailable'}
    catalog = catalog_for(card)
    from cloud.agents.common.training.graph_runtime import active_event_intent, prepare_event_resume
    internal = await invoke_blocking(active_event_intent, 'go2', event,
                                    go2.state_snapshot(), space_id=execution.space_id)
    if internal is not None:
        if internal.get('replayed'):
            return {'result': 'ok', 'matched': True, 'replayed': True}
        prepared, execution, run_id = prepare_event_resume(internal, execution)
        result = await run_training_behavior(prepared, execution, run_id=run_id,
                                             availability=available)
        return {**result, 'matched': True}
    from cloud.agents.common.training.responses.service import list_policies
    from cloud.agents.common.training.responses.runtime import prepare_response, response_run_id
    records = await invoke_blocking(store.list_records, 'go2', space_id=execution.space_id)
    response = prepare_response(event,
        await invoke_blocking(list_policies, 'go2', space_id=execution.space_id), records,
        catalog, {'state': go2.state_snapshot(), 'state_fresh': True}, now=time.time())
    if not response['matched']:
        return {'result': 'ok', 'matched': False}
    candidates = response['candidates']
    run_id = response_run_id('go2', event['event_id'])
    execution = replace(execution, training_run_id=run_id)
    try:
        needs_model = bool(response.get('policy') and response['policy']['definition']['mode'] == 'agent')
        model = get_text_llm() if needs_model else None
    except Exception:
        model = None
    saver = FileCheckpointSaver()
    graph = build_motivation_graph(profile_loader=get_profile, checkpointer=saver, model=model)
    config = {'configurable': {'thread_id': 'go2:shared-teaching:' + key}}
    async with saver.async_run_lock(config['configurable']['thread_id']):
        try:
            state = await asyncio.wait_for(graph.ainvoke({'pending_event': {
                **event, 'kind': 'response_policy_event',
                'candidates': candidates, 'response': response,
                'observation': event}, 'connected': go2.is_connected,
                'interrupted': not available(execution), 'pending_question': False,
                'space_summary': prompt_space_context(), 'device_state': go2.state_snapshot()},
                config, durability='sync'), timeout=max(.01, event['deadline'] - time.time()))
        except asyncio.TimeoutError:
            return {'result': 'blocked', 'error': 'shared_event_expired'}
        if response['matched'] and state.get('event_decision') != 'accept':
            return {'result': 'ok', 'matched': True, 'response_decision':
                    state.get('response_decision') or response.get('decision') or {
                        'choice': 'insufficient_information', 'reason': state.get('decision_reason')}}
        from cloud.agents.common.training.responses.runtime import chosen_intent
        intent = chosen_intent(candidates, state.get('response_decision') or {})
        if (state.get('event_decision') != 'accept' or intent is None
                or not available(execution) or event['deadline'] <= time.time()):
            return {'result': 'blocked', 'error': state.get('decision_reason') or 'shared_event_expired'}
        record = next((item for item in await invoke_blocking(
            store.list_records, 'go2', space_id=execution.space_id)
            if item['teaching_id'] == intent['teaching_id'] and item['revision'] == intent['revision']), None)
        if record is None:
            return {'result': 'blocked', 'error': 'training_revision_changed'}
        if response['matched']:
            current_response = prepare_response(event,
                await invoke_blocking(list_policies, 'go2', space_id=execution.space_id),
                await invoke_blocking(store.list_records, 'go2', space_id=execution.space_id),
                catalog, {'state': go2.state_snapshot(), 'state_fresh': True}, now=time.time())
            policy = response['policy']
            if (not current_response.get('policy') or current_response.get('decision')
                    or (current_response['policy']['policy_id'], current_response['policy']['revision'])
                    != (policy['policy_id'], policy['revision'])
                    or not any(item['teaching_id'] == intent['teaching_id']
                               and item['revision'] == intent['revision']
                               and item.get('entry_node') == intent.get('entry_node')
                               for item in current_response['candidates'])):
                return {'result': 'blocked', 'error': 'response_selection_changed'}
            execution = replace(execution, response_policy_id=policy['policy_id'],
                                response_policy_revision=policy['revision'],
                                trigger_observation_id=event['id'], response_entry_node=intent.get('entry_node'))
        prepared = {'unit_id': 'go2', 'record': record, 'catalog': catalog,
                    'steps': record['definition']['steps'], 'training_ref': record['teaching_id'],
                    'training_revision': record['revision'], 'training_overrides': {},
                    'trigger_event': event, 'observation': event}
        if response['matched']:
            prepared.update(response_policy_id=execution.response_policy_id,
                            response_policy_revision=execution.response_policy_revision,
                            response_entry_node=execution.response_entry_node)
        return await run_training_behavior(prepared, execution, run_id=run_id,
                                           availability=available)
