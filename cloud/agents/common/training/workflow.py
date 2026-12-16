"""Checkpointed execution of confirmed state-machine teachings.

LangGraph owns ordered progression. Device adapters retain their existing
state, permission, reservation and real-completion boundaries.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import sha256
import inspect
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger, use_effect
from cloud.agents.common.runner import invoke_blocking
from cloud.agents.common.tool_results import task_result
from cloud.space.execution import ExecutionContext, use_context


class TeachingState(TypedDict, total=False):
    index: int
    receipts: list[dict]
    result: dict
    stopped: bool
    pending: dict
    execution_binding: dict | None


async def _call(callback, *args):
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    value = await invoke_blocking(callback, *args)
    return await value if inspect.isawaitable(value) else value


def checkpoint_thread_id(unit_id, reference, revision, context, run_id):
    key = sha256('\0'.join((context.space_id, unit_id, context.session_id,
                            run_id, reference, str(revision))).encode()).hexdigest()
    return 'teaching:' + key


def _send_message(card, catalog, resolved, context, snapshot):
    """Recheck the selected teaching at the cloud boundary, just as devices do."""
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.graph_runtime import _state_error
    from cloud.api.main import get_agent_messenger
    from cloud.peers.turns import current_peer_turn
    from cloud.space.user_goals import get_goal_registry

    unit_id = card['unit_id']
    params = resolved['params']
    edge = next(edge for edge in catalog['transitions'] if edge['id'] == resolved['transition_id'])
    if not edge.get('cloud_action'):
        raise ValueError('training_action_unavailable')
    if snapshot.get('connected') is not True or _state_error({'field': edge['state_field']}, snapshot):
        raise ValueError('state_unknown')
    messenger = get_agent_messenger()
    if messenger is None:
        raise ValueError('peer_messenger_unavailable')
    turn = current_peer_turn(messenger, unit_id, params['target'])
    event = context.training_graph_event or context.trigger_event or {}
    if (event.get('id') == 'peer.message' and event.get('source_unit_id') == params['target']
            and (turn is None or turn.message['message_id'] != event['event_id'])):
        raise ValueError('peer_context_superseded')
    with store.partition_lock(unit_id, space_id=context.space_id) as data:
        checked = service.evaluate_execution(
            card, snapshot, 'send_message', params, context, data['records'].values(),
            lambda *_: (False, None), response_policies=data['response_policies'])
    if not checked['allowed']:
        raise ValueError(checked['reasons'][0]['code'])
    if context.expires_at and context.expires_at <= time.time():
        raise ValueError('execution_context_expired')
    if not get_goal_registry().is_current(context.goal_revision):
        raise ValueError('newer_user_goal')
    result = messenger.send_message(unit_id, params['target'], params['content'], expect_reply=turn is None)
    if result.get('result') == 'accepted':
        # This step ends at publication, independent of the recipient's actions.
        return {**result, 'result': 'ok', 'delivery_status': 'sent'}
    return result


async def run_training_workflow(prepared: dict, context: ExecutionContext, *,
                                run_id: str, snapshot, execute,
                                before_step=None, after_step=None, observe=None,
                                refresh_observation=None, decision_space=None) -> dict:
    """Run one confirmed behavior, including a one-step behavior, identically.

    ``execute`` receives an already-resolved action, parameters, trusted step
    context and stable request ID. It must enter the original device boundary.
    Reinvocation reads the same checkpoint and never replays completed steps.
    """
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.graph_definition import is_graph
    definition = prepared['record']['definition']
    if any(definition.get(field) is not None for field in ('trigger', 'situation', 'emotion', 'cooldown_s')):
        return {'result': 'blocked', 'error': 'pure_behavior_required'}
    if context.trigger_ref is not None or context.trigger_revision is not None:
        return {'result': 'blocked', 'error': 'trigger_authorization_invalid'}
    if context.origin_kind == 'agent_autonomous' and (
            context.response_policy_id is None or context.response_policy_revision is None):
        return {'result': 'blocked', 'error': 'response_policy_required'}
    if (prepared.get('response_policy_id') != context.response_policy_id
            or prepared.get('response_policy_revision') != context.response_policy_revision
            or prepared.get('response_entry_node') != context.response_entry_node):
        return {'result': 'blocked', 'error': 'response_authorization_invalid'}
    if any(isinstance(occurrence, dict) and occurrence.get('simulation') is True
           for occurrence in (prepared.get('trigger_event'), context.trigger_event)):
        return {'result': 'blocked', 'error': 'simulation_cannot_execute'}
    if is_graph(prepared['record']['definition']) and context.training_transition_id is None:
        from cloud.agents.common.training.graph_runtime import run_behavior_graph
        return await run_behavior_graph(prepared, context, run_id=run_id, snapshot=snapshot,
            ordered=run_training_workflow, execute=execute, before_step=before_step,
            after_step=after_step, observe=observe, refresh_observation=refresh_observation,
            decision_space=decision_space)
    from cloud.agents.common.training.catalog import catalog_for, capability_matches
    from cloud.agents.common.training.events import (
        effective_action_params, event_cause, repeated_event_effect, training_event_scope,
    )
    from cloud.agents.common.training.execution_events import bind_execution, start_execution, finish_execution

    unit_id = prepared['unit_id']
    reference = prepared['training_ref']
    revision = prepared['training_revision']
    response_trigger = bool(context.response_policy_id)
    event_triggered = response_trigger
    occurrence = context.training_graph_event or ((prepared.get('trigger_event') or context.trigger_event)
                  if event_triggered else context.trigger_event)
    thread_id = checkpoint_thread_id(unit_id, reference, revision, context, run_id)
    key = thread_id.removeprefix('teaching:')
    config = {'configurable': {'thread_id': thread_id},
              'recursion_limit': len(definition['steps']) + 4}
    saver, ledger = FileCheckpointSaver(), FileEffectLedger()
    execution = replace(context, training_ref=reference, training_revision=revision,
                        training_overrides=prepared.get('training_overrides') or {},
                        training_run_id=run_id,
                        response_action_started=False,
                        trigger_event=event_cause(occurrence),
                        manual_behavior=(context.manual_behavior if context.training_transition_id else prepared)
                            if prepared.get('transient') else context.manual_behavior)

    async def step(state: TeachingState) -> TeachingState:
        index = state.get('index', 0)
        receipts = list(state.get('receipts') or [])
        resolved = None
        effect_params = None
        action_started = any((item.get('result') or {}).get('result') == 'ok'
                             and not (item.get('result') or {}).get('skipped')
                             for item in receipts)
        trusted = replace(execution, training_step_index=index,
                          response_action_started=action_started)

        def preceding_cause():
            cause = execution.trigger_event
            for receipt in receipts:
                params, result = receipt.get('effect_params'), receipt.get('result') or {}
                if isinstance(params, dict) and result.get('result') == 'ok' and not result.get('skipped'):
                    cause = event_cause(cause, unit_id=unit_id, action=receipt['action'], params=params)
            return cause

        async def stop(result):
            result = {**result, 'step_index': index, 'step_count': len(receipts)}
            if resolved is not None and after_step is not None:
                with training_event_scope(execution.trigger_event), use_context(trusted):
                    await _call(after_step, resolved, trusted, result)
            return {'index': index, 'receipts': receipts, 'stopped': True,
                    'result': result}

        try:
            from cloud.space.user_goals import get_goal_registry
            if not get_goal_registry().is_current(execution.goal_revision):
                return await stop({'result': 'cancelled', 'error': 'newer_user_goal'})
            if execution.expires_at and execution.expires_at <= time.time():
                raise ValueError('execution_context_expired')
            if refresh_observation is not None:
                block = await _call(refresh_observation, replace(
                    execution, training_step_index=index,
                    response_action_started=action_started))
                if block:
                    return await stop(block)
                # Refresh may wait on the camera. Read all record, capability
                # and physical facts below only after it finishes.
                if not get_goal_registry().is_current(execution.goal_revision):
                    raise ValueError('newer_user_goal')
                if execution.expires_at and execution.expires_at <= time.time():
                    raise ValueError('execution_context_expired')
            if prepared.get('transient'):
                record = (execution.manual_behavior['record']
                          if execution.training_transition_id and execution.manual_behavior
                          else prepared['record'])
            else:
                records = await invoke_blocking(store.list_records, unit_id, space_id=execution.space_id)
                record = next((row for row in records if row['teaching_id'] == reference), None)
            if record is None or record['desired_status'] != 'enabled':
                raise ValueError('training_not_enabled')
            if record['revision'] != revision:
                raise ValueError('training_revision_changed')
            card = await invoke_blocking(service._target, unit_id, execution.space_id)
            catalog = catalog_for(card)
            if not capability_matches(record, catalog):
                raise ValueError('capability_changed')
            if execution.training_ancestors:
                lineage_records = await invoke_blocking(store.list_records, unit_id, space_id=execution.space_id)
                service.validate_training_ancestors(execution, record, catalog, lineage_records)
            if response_trigger:
                def recheck_response():
                    with store.partition_lock(unit_id, space_id=execution.space_id) as data:
                        return service.validate_response_application(
                            trusted, record, catalog, data['response_policies'], data['records'],
                            require_fresh=not (action_started or execution.training_graph_started))
                policy = await invoke_blocking(recheck_response)
            current = await _call(snapshot)
            if response_trigger and not action_started and not execution.training_graph_started:
                from cloud.agents.common.training.policy import evaluate_conditions
                root = service.validate_training_ancestors(execution, record, catalog, records)
                from cloud.agents.common.training.responses.validation import selected_candidate
                candidate = selected_candidate(policy, root['teaching_id'], execution.response_entry_node)
                reasons = evaluate_conditions(candidate['conditions'],
                    {'state': current, 'state_fresh': True, 'requester': execution.requester},
                    now=time.time())
                if reasons:
                    raise ValueError(reasons[0]['code'])
            from cloud.agents.common.training.completion import execution_projection
            record, _ = await invoke_blocking(execution_projection, record, catalog, trusted, current, index)
            resolved = service.resolve_training_step(
                record, catalog, index, current, execution.training_overrides or {})
            if execution.training_graph_run_id:
                resolved.update(training_graph_run_id=execution.training_graph_run_id,
                    training_transition_id=execution.training_transition_id,
                    training_graph_visit=execution.training_graph_visit)
            trusted = replace(execution, training_step_index=index,
                              response_action_started=action_started)
            if before_step is not None:
                block = await _call(before_step, resolved, trusted)
                if block:
                    return await stop(block)
            if not execution.training_graph_run_id:
                await invoke_blocking(start_execution, state.get('execution_binding'))
            request_id = 'teaching_' + key + '_' + str(index)
            if resolved.get('skip'):
                result = {'result': 'ok', 'skipped': True,
                          'reason': 'goal_observed', 'goal_state': resolved.get('goal_state')}
            else:
                if not get_goal_registry().is_current(execution.goal_revision):
                    return await stop({'result': 'cancelled', 'error': 'newer_user_goal'})
                identity = (unit_id, thread_id, run_id, request_id)
                reserved = await invoke_blocking(
                    ledger.reserve, *identity, resolved['action'], resolved['params'])
                previous = reserved.get('result')
                if reserved['reservation'] == 'existing':
                    # Reservations without receipts are uncertain, even if the
                    # transport may never have run. Never send again to guess.
                    result = previous or {'result': 'unknown', 'error': 'prior_dispatch_unconfirmed'}
                    effect_params = reserved.get('effect_params')
                    if isinstance(effect_params, dict) and result.get('result') == 'ok':
                        trusted = replace(trusted, trigger_event_admitted=event_triggered,
                            trigger_event=event_cause(preceding_cause(), unit_id=unit_id,
                                                     action=resolved['action'], params=effect_params))
                else:
                    try:
                        if response_trigger:
                            await invoke_blocking(recheck_response)
                        effective = (effective_action_params(card, resolved['action'], resolved['params'], current)
                                     if execution.trigger_event else resolved['params'])
                        if event_triggered and repeated_event_effect(execution.trigger_event, unit_id,
                                                                  resolved['action'], effective):
                            raise ValueError('event_effect_cycle')
                        trusted = replace(trusted, trigger_event_admitted=event_triggered)
                        with use_effect(ledger, identity), training_event_scope(
                                preceding_cause(), unit_id=unit_id,
                                action=resolved['action'], params=effective) as dispatched_cause:
                            trusted = replace(trusted, trigger_event=dispatched_cause)
                            with use_context(trusted):
                                if resolved['action'] == 'send_message':
                                    result = await invoke_blocking(_send_message, card, catalog, resolved, trusted,
                                                                   await _call(snapshot))
                                else:
                                    result = await _call(execute, resolved['action'], resolved['params'],
                                                         trusted, request_id)
                        if execution.trigger_event:
                            effect_params = effective
                    except ValueError as exc:
                        result = {'result': 'blocked', 'error': str(exc)}
                    if not isinstance(result, dict) or not result.get('result'):
                        result = {'result': 'unknown', 'error': 'invalid_device_result'}
                    await invoke_blocking(ledger.mark_result, *identity, result, effect_params=effect_params)
            result = task_result(result, final=index + 1 >= len(definition['steps']))
            from cloud.agents.common.training.completion import finite_blink, finite_step_confirmed
            if finite_blink(resolved) and result.get('result') == 'ok' and not await invoke_blocking(
                    finite_step_confirmed, resolved, result, catalog, await _call(snapshot)):
                result = {**result, 'result': 'unknown', 'error': 'finite_blink_completion_unconfirmed'}
            if after_step is not None:
                with training_event_scope(trusted.trigger_event), use_context(trusted):
                    await _call(after_step, resolved, trusted, result)
            receipt = {'step_index': index, 'action': resolved['action'],
                       'params': resolved['params'],
                       'transition_id': resolved['transition_id'], 'result': result,
                       'request_id': request_id,
                       **({'effect_params': effect_params} if effect_params is not None else {})}
            if result.get('result') != 'ok':
                return {'index': index, 'receipts': receipts, 'stopped': True,
                        'pending': receipt,
                        'result': {**result, 'step_index': index, 'step_count': len(receipts)}}
            receipts.append(receipt)
            done = index + 1 >= len(definition['steps'])
            return {'index': index + 1, 'receipts': receipts, 'stopped': done,
                    'pending': {},
                    'result': {'result': 'ok', 'step_count': index + 1}}
        except asyncio.CancelledError:
            raise
        except (ValueError, KeyError) as exc:
            return await stop({'result': 'blocked', 'error': str(exc)})

    graph = StateGraph(TeachingState)
    graph.add_node('transition', step)
    graph.add_edge(START, 'transition')
    async def transition_route(state: TeachingState) -> str:
        return END if state.get('stopped') else 'transition'

    graph.add_conditional_edges('transition', transition_route,
                                {END: END, 'transition': 'transition'})
    compiled = graph.compile(checkpointer=saver)
    async with saver.async_run_lock(thread_id):
        head = await invoke_blocking(saver.get_tuple, config)
        prior = head.checkpoint.get('channel_values', {}) if head else {}
        if prior.get('stopped') and prior.get('result'):
            # A completed/paused invocation is replayed as an observation. A
            # new behavior requires a new user/event request, not a fresh ID
            # for an uncertain physical step.
            observed = None
            if prior.get('pending') and prior['pending']['action'] != 'send_message' and observe is not None:
                observed = await _call(observe, prior['pending'])
            return {**prior['result'], 'steps': prior.get('receipts') or [],
                    'step_count': len(prior.get('receipts') or []),
                    'total_steps': len(definition['steps']),
                    'training_ref': reference, 'training_revision': revision,
                    'training_run_id': run_id, 'replayed': True,
                    **({'last_step_result': observed} if observed is not None else {})}
        binding = (await invoke_blocking(bind_execution, prepared['record'], context, run_id,
                    cause=occurrence) if not prior and not execution.training_graph_run_id
                   and not prepared.get('transient') else None)
        output = await compiled.ainvoke(None if prior else
                                        {'index': 0, 'receipts': [], 'stopped': False,
                                         'execution_binding': binding},
                                        config, durability='sync')
    if not execution.training_graph_run_id:
        await invoke_blocking(finish_execution, output.get('execution_binding'), output['result'],
                             steps=output.get('receipts') or [])
    return {**output['result'], 'steps': output.get('receipts') or [],
            'step_count': len(output.get('receipts') or []),
            'total_steps': len(definition['steps']),
            **({'last_step_result': output['pending']['result']} if output.get('pending') else {}),
            'training_ref': reference, 'training_revision': revision,
            'training_run_id': run_id}
