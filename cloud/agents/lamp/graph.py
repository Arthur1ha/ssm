"""LangGraph conversation entry for the desk lamp."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import replace

from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.conversation import is_dialogue_reply
from cloud.agents.common.emotions import normalize_emotion
from cloud.agents.common.models import async_model_clients
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.run_index import FileRunIndex
from cloud.agents.common.views import load_run, pin_completed_run
from cloud.agents.lamp.prompts import capture_lamp_baseline, decision_messages, persona_reply_prompt
from cloud.agents.lamp.state import READ_ONLY_TOOLS
from cloud.agents.lamp.tools.execute import execute_lamp_tool
from cloud.agents.lamp.tools.schemas import visible_schemas
from cloud.agents.common.progress_facts import progress_event_facts
from cloud.agents.common.replies import finalize_reply, valid_reply_format
from cloud.agents.common.messages import context_message, trigger_context_message
from cloud.peers.turns import peer_reply_sent
from cloud.agents.common.agent_context import build_agent_context
from cloud.agents.lamp.personality.profile import get_profile
from cloud.esp32.physical_tasks import get as get_physical_task, stable_task_id
from cloud.cards import registry as cards
from cloud.observability import bind_context, emit_agent_event
from cloud.space.execution import ExecutionContext

logger = logging.getLogger(__name__)


def _response(run, *, runtime_reply: bool = False) -> dict:
    status = _public_status(run)
    return {"run_id": run.run_id, "trace_id": run.trace_id or run.run_id,
            "result": status,
            "reply": "" if runtime_reply and run.reply_source == "runtime" else run.response,
            "emotion": normalize_emotion(run.emotion), "reply_source": run.reply_source,
            "event_id": run.reply_event_id or stable_reply_event_id(run, status),
            "question": run.question or None, "steps": run.steps,
            "clarification_id": (f"{run.run_id}:{run.model_turn}"
                                 if run.status == "needs_clarification" else None),
            "task_id": next((s.get("result", {}).get("task_id") for s in reversed(run.steps)
                             if s.get("result", {}).get("task_id")), None)}


def _public_status(run: GraphRun) -> str:
    if run.status != "partial":
        return run.status
    from cloud.agents.common.outcomes import completed_status, effective_steps

    if completed_status(run.steps) == "ok":
        return "ok"
    remaining = effective_steps(run.steps)
    if any((step.get("result") or {}).get("result") == "ok"
           and step.get("effectful") is not False for step in remaining):
        return "partial"
    return next(((step.get("result") or {}).get("result", "error")
                 for step in reversed(remaining)
                 if (step.get("result") or {}).get("result") != "ok"), "error")


def stable_reply_event_id(run: GraphRun, status: str) -> str | None:
    if not run.response or run.session_id.startswith("peer_"):
        return None
    scope = "space" if run.origin_kind == "agent_autonomous" else "session"
    session_id = "" if scope == "space" else run.session_id
    reply_kind = "clarification" if status == "needs_clarification" else "final"
    stable_key = ":".join(("agent_reply", scope, session_id or "main", run.run_id,
                           run.agent_id, "", reply_kind, "", ""))
    if reply_kind == "clarification":
        stable_key += f":turn:{run.model_turn}"
    return "evt_" + uuid.uuid5(uuid.NAMESPACE_URL, stable_key).hex


def run_lamp_loop(agent, text: str, unit_id: str, context: ExecutionContext,
                  dispatch, *, lighting_only: bool = False,
                  run_id: str | None = None, resume: bool = False,
                  trace_id: str | None = None,
                  parent_run_id: str | None = None,
                  deadline: float | None = None, selection: dict | None = None,
                  task_adapter=None) -> dict:
    """Run one lamp Graph thread against observed ESP32 and peer results."""
    if (context.space_id != "main"
            or context.origin_kind not in {"user_delegated", "agent_autonomous"}
            or context.actor not in {"admin", "visitor", "agent"}
            or (context.origin_kind == "agent_autonomous" and context.persist)
            or context.expires_at <= time.time()):
        return {"result": "rejected", "error": "invalid_context", "reply": ""}
    index = FileRunIndex()
    with index.session_lock(unit_id, context.session_id, goal_revision=context.goal_revision):
        return _run_lamp_loop_locked(
            agent, text, unit_id, context, dispatch, index=index,
            lighting_only=lighting_only, run_id=run_id, resume=resume,
            trace_id=trace_id, parent_run_id=parent_run_id, deadline=deadline, selection=selection,
            task_adapter=task_adapter)


def _run_lamp_loop_locked(agent, text: str, unit_id: str, context: ExecutionContext,
                          dispatch, *, index: FileRunIndex, lighting_only: bool,
                          run_id: str | None, resume: bool,
                          trace_id: str | None, parent_run_id: str | None,
                          deadline: float | None, selection: dict | None,
                          task_adapter=None) -> dict:
    if context.manual_behavior:
        context = replace(context, training_ref=context.manual_behavior['training_ref'],
                          training_revision=context.manual_behavior['training_revision'])
    saver = FileCheckpointSaver()
    thread_id = thread_id_for(unit_id, context.session_id)
    previous = (load_run(run_id, context.session_id, unit_id,
                         index=index, checkpointer=saver) if run_id else None)
    if previous and not resume:
        return _response(previous, runtime_reply=True)
    head = saver.get_tuple({"configurable": {"thread_id": thread_id}})
    head_values = head.checkpoint.get("channel_values", {}) if head else {}
    head_run = head_values.get("run") or {}
    if resume and (previous is None or previous.status != "needs_clarification"
                   or head_run.get("run_id") != run_id):
        return {"result": "rejected", "error": "run_not_resumable"}
    from cloud.space.user_goals import get_goal_registry
    head_current = get_goal_registry().is_current(head_run.get("goal_revision", 0))
    if not resume and head_current and head_run.get("run_id") != run_id and (
            head_run.get("status") == "executing" or
            (head_values.get("decision") or {}).get("kind") == "ask"):
        return {"result": "rejected", "error": "session_busy"}
    if run_id and not resume and index.get(run_id, context.session_id, agent_id=unit_id):
        return {"result": "unknown", "error": "run_state_unavailable"}
    if resume:
        run = previous
        run.attempt += 1
        run.reply_ready = False
        emit_agent_event("run.resumed", trace_id=run.trace_id or run.run_id,
                         run_id=run.run_id, agent_id=unit_id,
                         session_id=context.session_id, supplement=text)
    else:
        run = GraphRun(run_id or uuid.uuid4().hex, context.session_id,
                       text, min(float(context.expires_at), deadline or time.time() + 90))
        run.reply_ready = False
        run.trace_id = trace_id or "tr_" + uuid.uuid4().hex
        run.parent_run_id = parent_run_id or ""
        run.agent_id = unit_id
        run.origin_kind = context.origin_kind
        run.goal_revision = context.goal_revision
        try:
            index.put_if_absent(run.run_id, unit_id, context.session_id, thread_id)
        except ValueError:
            return {"result": "rejected", "error": "run_id_conflict"}
        emit_agent_event("task.received", trace_id=run.trace_id,
                         run_id=run.run_id, parent_run_id=run.parent_run_id or None,
                         agent_id=unit_id, session_id=context.session_id,
                         origin_kind=run.origin_kind, input=text,
                         entry="lamp_semantic" if lighting_only else "lamp_chat")
    capture_lamp_baseline(run, agent=agent, unit_id=unit_id)
    if context.origin_kind == "user_delegated":
        agent.mark_user_command(unit_id)

    from cloud.api.intents import publish_agent_event
    autonomous = context.origin_kind == "agent_autonomous"
    event_session = "" if autonomous else context.session_id
    event_source = ("autonomous" if autonomous else
                    "delegated_skill" if run.parent_run_id else "device_chat")
    run_model = None
    response_turn = None
    behavior_turn = None
    if (context.trigger_event and context.trigger_event.get('id') == 'peer.message'
            and task_adapter is None and not lighting_only and not context.manual_behavior):
        from cloud.agents.common.training import service as training_service, store as training_store
        from cloud.agents.common.training.catalog import catalog_for
        from cloud.agents.common.training.responses.service import list_policies
        from cloud.agents.common.training.responses.runtime import prepare_response
        from cloud.agents.common.training.graph_runtime import active_event_intent
        behavior_turn = active_event_intent(unit_id,
            {**context.trigger_event, 'goal_revision': context.goal_revision},
            lambda: agent._state.actuator_snapshot().get(unit_id, {}).get('state') or {},
            space_id=context.space_id)
        policies = [] if behavior_turn else list_policies(unit_id, space_id=context.space_id)
        if policies:
            card = cards.get_registry().get_card(unit_id)
            training_service.load_runtime(card, context)
            snapshot = agent._state.actuator_snapshot().get(unit_id, {}).get('state') or {}
            received = snapshot.get('_received_at')
            response_turn = prepare_response(
                {**context.trigger_event, 'goal_revision': context.goal_revision}, policies,
                training_store.list_records(unit_id, space_id=context.space_id), catalog_for(card),
                {'state': snapshot, 'state_fresh': type(received) in (int, float)
                 and 0 <= time.time() - received <= 30}, now=time.time())

    def progress(phase, step):
        # Typed stage submissions are internal decisions, not device actions.
        # The common runner retains their diagnostic/checkpoint events.
        if task_adapter is not None and task_adapter.decision_schema is not None:
            return
        publish_agent_event("agent_progress", session_id=event_session,
            scope="space" if autonomous else "session", space_id=context.space_id,
            source=event_source,
            trigger_message_id=run.run_id if context.session_id.startswith("peer_") else None,
            **{**progress_event_facts(run, phase, step),
               **(task_adapter.event_fields() if task_adapter is not None else {})})

    training_attempt_start = len(run.steps)

    async def execute(name, params, step_id):
        from cloud.space.user_goals import get_goal_registry
        get_goal_registry().check(context.goal_revision)
        if task_adapter is not None:
            blocked = task_adapter.guard(name, params)
            if blocked is not None:
                return blocked
            submitted = task_adapter.submit(name, params)
            if submitted is not None:
                return submitted
        if task_adapter is None and not lighting_only and context.origin_kind == 'user_delegated':
            from cloud.agents.common.memory_tools import execute_memory_tool
            memory_result = await execute_memory_tool(name, params, step_id,
                role='lamp', run=run, execution_context=context)
            if memory_result is not None:
                return memory_result
        if name == 'continue_behavior_event' and behavior_turn:
            if behavior_turn.get('replayed'):
                return {'result': 'ok', 'replayed': True, 'final': True}
            from cloud.agents.common.training.graph_runtime import prepare_event_resume
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            prepared, trusted, original_run_id = prepare_event_resume(behavior_turn, context)
            result = await run_training_behavior(prepared, trusted, run_id=original_run_id,
                                                 agent=agent, dispatch=dispatch)
            return {**result, 'final': True}
        if name == 'select_event_response' and response_turn and response_turn['matched']:
            from dataclasses import replace
            from cloud.agents.common.runner import invoke_blocking
            from cloud.agents.common.training.responses.runtime import (
                claim_choice, commit_choice, publish_decision, response_run_id, chosen_intent,
            )
            from cloud.agents.lamp.workflows.reactive import select_response
            from cloud.space.context import get_space_context
            from cloud.agents.common.training.tools import prepare_training_application
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            from cloud.peers.turns import peer_turn_available
            occurrence = {**context.trigger_event, 'goal_revision': context.goal_revision}
            policy = response_turn.get('policy')
            identity, decision = claim_choice(unit_id, occurrence, policy)
            if decision is None:
                decision = response_turn.get('decision') or await invoke_blocking(
                    select_response, policy, response_turn['candidates'], occurrence,
                    get_space_context(unit_id, state=agent._state),
                    agent._state.actuator_snapshot().get(unit_id, {}).get('state') or {},
                    model=run_model, execution_context=context, agent=agent)
                commit_choice(identity, decision)
            get_goal_registry().check(context.goal_revision)
            if not peer_turn_available():
                return {'result': 'cancelled', 'error': 'peer_context_superseded', 'final': True}
            publish_decision(unit_id, occurrence, policy, decision)
            intent = chosen_intent(response_turn['candidates'], decision)
            if decision['choice'] != 'select' or intent is None:
                return {'result': 'ok', 'response_decision': decision, 'final': True}
            trusted = replace(context, response_policy_id=policy['policy_id'],
                              response_policy_revision=policy['revision'], trigger_event=occurrence,
                              response_entry_node=intent.get('entry_node'))
            try:
                prepared = await prepare_training_application({'unit_id': unit_id,
                    'teaching_id': intent['teaching_id'], 'revision': intent['revision'],
                    'overrides': {}}, trusted)
            except ValueError as exc:
                return {'result': 'blocked', 'error': str(exc), 'final': True}
            result = await run_training_behavior(prepared, trusted,
                run_id=response_run_id(unit_id, occurrence['event_id']), agent=agent, dispatch=dispatch)
            return {**result, 'response_decision': decision, 'final': True}
        if name == "apply_training":
            from cloud.agents.common.training.tools import prepare_training_application
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            try:
                if context.manual_behavior:
                    prepared = context.manual_behavior
                    if (params['teaching_id'], params['revision']) != (
                            prepared['training_ref'], prepared['training_revision']):
                        raise ValueError('manual_behavior_mismatch')
                else:
                    prepared = await prepare_training_application(params, context)
            except ValueError as exc:
                return {"result": "rejected", "error": str(exc)}
            if prepared["unit_id"] != unit_id:
                return {"result": "rejected", "error": "training_target_mismatch"}
            result = await run_training_behavior(prepared, prepared.get('execution_context', context),
                run_id=prepared.get('graph_execution_run_id', run.run_id + ':' + step_id), agent=agent, dispatch=dispatch)
            return {**result, 'final': True} if context.manual_behavior else result
        if name in {"list_training", "propose_training"}:
            from dataclasses import asdict
            from cloud.agents.common.training.tools import execute_training
            if run.parent_run_id or context.session_id.startswith("peer_"):
                return {"result": "rejected", "error": "direct_user_request_required"}
            return await execute_training(name, params, {**asdict(context), "run_id": run.run_id,
                                                        "source_text": text, "selection": selection,
                                                        "proposal_attempts": run.steps[training_attempt_start:-1]})
        from contextlib import nullcontext
        with (task_adapter.execution_context(name, params, step_id)
              if task_adapter is not None else nullcontext()):
            receipt = execute_lamp_tool(name, params, step_id, agent=agent, unit_id=unit_id,
                                        context=context, dispatch=dispatch,
                                        lighting_only=lighting_only, run_id=run.run_id,
                                        decision_space=run.decision_space)
        return (task_adapter.transform(name, params, receipt)
                if task_adapter is not None else receipt)

    def reconcile(name, params, step_id):
        if name in READ_ONLY_TOOLS:
            return None
        return get_physical_task(stable_task_id(unit_id, run.run_id, step_id),
                                 unit_id=unit_id, session_id=context.session_id)

    async def finalize(current: GraphRun) -> GraphRun:
        if task_adapter is not None:
            if not task_adapter.available():
                current.status, current.response = "cancelled", ""
                current.reply_ready = True
                return current
            task_adapter.settle_status(current)
            if task_adapter.finish_decision(current):
                return current
        if peer_reply_sent(context.trigger_event):
            current.response, current.reply_source = '', 'runtime'
            current.reply_ready = True
            return current
        if current.parent_run_id and context.origin_kind == "user_delegated":
            current.response = current.decision_draft
            current.reply_source = "decision_model" if current.response else "runtime"
            current.reply_ready = True
            return current
        profile = get_profile()
        await finalize_reply(current, model=run_model,
                             instructions=lambda value: persona_reply_prompt(value, profile)
                                 + ("\n" + task_adapter.instructions if task_adapter is not None else ""),
                             context={"agent_context": build_agent_context("lamp", profile=profile,
                                 query=current.goal, execution_context=context,
                                 space=current.decision_space, lamp_agent=agent)},
                             validate=valid_reply_format)
        if current.parent_run_id and time.time() >= current.deadline:
            current.response = ""
            current.reply_source = "runtime"
        current.reply_ready = True
        if task_adapter is None and not context.session_id.startswith("peer_"):
            if current.response:
                current.reply_event_id = stable_reply_event_id(
                    current, _public_status(current)) or ""
                publish_agent_event(
                    "agent_reply" if current.reply_source != "runtime" else "reply_error", agent_id=unit_id, session_id=event_session,
                    scope="space" if autonomous else "session", space_id=context.space_id,
                    status=_public_status(current), run_id=current.run_id,
                    trace_id=current.trace_id or current.run_id,
                    parent_run_id=current.parent_run_id, source=event_source,
                    text=current.response, emotion=current.emotion, reply_kind="final",
                    goal_revision=current.goal_revision,
                        reply_source=current.reply_source,
                    event_id=current.reply_event_id)
            else:
                publish_agent_event(
                    "reply_error", agent_id=unit_id, session_id=event_session,
                    goal_revision=current.goal_revision,
                    scope="space" if autonomous else "session", space_id=context.space_id,
                    status=current.status, run_id=current.run_id,
                    trace_id=current.trace_id or current.run_id,
                    parent_run_id=current.parent_run_id, source=event_source)
        return current

    def messages_for(current: GraphRun):
        messages = decision_messages(current, agent=agent, unit_id=unit_id,
                                     supplement=text if resume else "", space_id=context.space_id,
                                     lighting_only=lighting_only, execution_context=context)
        if context.trigger_event:
            messages.insert(1, trigger_context_message(context.trigger_event,
                configured=bool(behavior_turn or (response_turn or {}).get('matched'))))
        if selection:
            messages.insert(1, context_message({"training_selection": selection}))
        if context.behavior_draft:
            from cloud.agents.common.training.board import draft_context
            messages.insert(1, context_message(draft_context(context.behavior_draft)))
        return task_adapter.messages(messages, current) if task_adapter is not None else messages


    @async_model_clients()
    async def invoke_graph():
        nonlocal run_model
        run_model = agent._llm_for_run() if hasattr(agent, "_llm_for_run") else agent._llm
        declarations = visible_schemas(lighting_only=lighting_only,
                                      card=cards.get_registry().get_card(unit_id),
                                      user_delegated=context.origin_kind == "user_delegated",
                                      game_setup=context.session_id.startswith("peer_game_color_"))
        if task_adapter is None and not lighting_only and context.origin_kind == 'user_delegated':
            from cloud.agents.common.memory_tools import SCHEMAS as memory_schemas
            declarations.update(memory_schemas)
        if task_adapter is not None:
            declarations = task_adapter.declarations(declarations)
        if behavior_turn:
            from cloud.agents.common.training.responses.runtime import ContinueBehaviorEvent
            declarations['continue_behavior_event'] = ContinueBehaviorEvent
        if response_turn and response_turn['matched']:
            from cloud.agents.common.training.responses.runtime import SelectEventResponse
            declarations['select_event_response'] = SelectEventResponse
        return await run_role_graph(
            run, model=run_model,
            tool_schemas=declarations,
            build_messages=messages_for,
            execute=execute, reconcile_effect=reconcile,
            finalize=finalize, checkpointer=saver, on_progress=progress,
            effectful=lambda name: name not in READ_ONLY_TOOLS and name not in {"list_training", "submit_game_decision"},
            resume=resume, resume_value=text if resume else None,
            initial_tool=(('continue_behavior_event', {}) if behavior_turn else
                ('select_event_response', {}) if response_turn and response_turn['matched'] else
                ('apply_training', {
                'unit_id': unit_id, 'teaching_id': context.training_ref,
                'revision': context.training_revision,
                'overrides': context.training_overrides or {}})
                if context.training_ref and context.training_step_index is None else
                task_adapter.initial_tool if task_adapter is not None else None),
            terminal_tools=frozenset({"submit_game_decision"}) if task_adapter is not None
                           and task_adapter.decision_schema is not None else frozenset(),
        )

    with bind_context(trace_id=run.trace_id or run.run_id, run_id=run.run_id,
                      parent_run_id=run.parent_run_id or None, agent_id=unit_id,
                      session_id=context.session_id, origin_kind=run.origin_kind):
        run = asyncio.run(invoke_graph())
    if run.status != "needs_clarification":
        pin_completed_run(run.run_id, context.session_id, unit_id,
                          index=index, checkpointer=saver)
    from cloud.space.user_goals import get_goal_registry
    if not get_goal_registry().is_current(run.goal_revision):
        run.status, run.response, run.question = "cancelled", "", ""
    if (is_dialogue_reply(run)
            and context.origin_kind == 'user_delegated'
            and not context.session_id.startswith('peer_')):
        from cloud.agents.lamp.memory.episode import add_dialogue
        dialogue = run.goal + ("\n用户补充：" + text if resume else "")
        try:
            add_dialogue(run.run_id, dialogue, run.response, context)
        except Exception:
            logger.exception("Lamp dialogue memory write failed run=%s", run.run_id)
    progress("finished", None)
    status = _public_status(run)
    reply = run.response
    if task_adapter is not None or context.session_id.startswith("peer_"):
        published = {}
    elif not run.parent_run_id and run.status == "needs_clarification" and reply:
        run.reply_event_id = stable_reply_event_id(run, status) or ""
        publish_agent_event(
            "agent_reply", agent_id=unit_id, session_id=event_session,
            scope="space" if autonomous else "session", space_id=context.space_id,
            status=status, run_id=run.run_id, trace_id=run.trace_id or run.run_id,
            parent_run_id=run.parent_run_id, source=event_source, text=reply, emotion=run.emotion,
            reply_kind="clarification", event_id=run.reply_event_id,
            goal_revision=run.goal_revision,
        )
    if reply and not run.parent_run_id:
        emit_agent_event("reply.emitted", trace_id=run.trace_id or run.run_id,
                         run_id=run.run_id, agent_id=unit_id, session_id=run.session_id,
                         reply_kind="final", channel="http", reply=reply)
    behavior = next(((step.get('result') or {}) for step in reversed(run.steps)
                     if 'behavior_graph_waiting' in (step.get('result') or {})), {})
    return {"run_id": run.run_id, "trace_id": run.trace_id or run.run_id,
            "result": status, "reply": reply,
            "emotion": normalize_emotion(run.emotion), "reply_source": run.reply_source,
            "event_id": run.reply_event_id or None,
            "question": run.question or None, "steps": run.steps,
            "task_id": next((s.get("result", {}).get("task_id") for s in reversed(run.steps)
                             if s.get("result", {}).get("task_id")), None),
            **{key: behavior[key] for key in ('behavior_graph_waiting', 'behavior_graph_finished',
                'training_graph_run_id', 'node_id') if key in behavior}}
