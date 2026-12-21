"""Card-driven coordinator loop for ordinary user intents and peer requests."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from pathlib import Path

from cloud.agents.common.runner import GraphRun as Run, run_role_graph, invoke_blocking
from cloud.agents.steward.state import build_intent_run_context
from cloud.agents.steward.prompts import build_messages, reply_prompt
from cloud.agents.steward.tools import (ONCE_PER_RUN_TOOLS, STEWARD_TOOL_SCHEMAS,
                                      make_executor, make_delegated_resumer)
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.run_index import FileRunIndex
from cloud.agents.common.views import load_run, pin_completed_run
from cloud.agents.common.models import get_text_model, async_model_clients
from cloud.agents.steward.replies import finalize_steward_reply
from cloud.agents.common.messages import context_message
from cloud.agents.common.progress_facts import progress_event_facts
from cloud.observability import bind_context, emit_agent_event
from cloud.agents.steward.personality.profile import get_profile
from cloud.agents.common.agent_context import build_agent_context

from cloud.orchestrator import tools as transport

logger = logging.getLogger("agents.steward.graph")


def _checkpoint_run(saver: FileCheckpointSaver, thread_id: str, run_id: str) -> Run | None:
    """Find the latest checkpoint of this run in its session thread."""
    for item in saver.list({"configurable": {"thread_id": thread_id}}):
        values = item.checkpoint.get("channel_values", {})
        data = values.get("run")
        if not isinstance(data, dict) or data.get("run_id") != run_id:
            continue
        run = Run(**data)
        decision = values.get("decision") or {}
        if decision.get("kind") == "ask" and run.status == "executing":
            run.status = "needs_clarification"
            run.question = decision.get("question") or ""
            run.response = run.question
        return run
    return None














def stable_reply_event_id(run: Run) -> str:
    kind = "clarification" if run.status == "needs_clarification" else "final"
    identity = f"{run.run_id}:reply:{run.model_turn}:{kind}"
    return "evt_" + uuid.uuid5(uuid.NAMESPACE_URL, identity).hex


def run_intent_loop(context: dict, *, llm=None, resume: bool = False,
                    supplemental: str = "") -> dict:
    """Synchronous peer/test adapter for the same native async Graph."""
    return asyncio.run(run_intent_loop_async(context, llm=llm, resume=resume,
                                             supplemental=supplemental))


async def run_intent_loop_async(context: dict, *, llm=None, resume: bool = False,
                                supplemental: str = "") -> dict:
    index = FileRunIndex()
    async with index.async_session_lock("cloud_orchestrator", context["session_id"],
                                        goal_revision=context.get("goal_revision", 0)):
        from cloud.space.user_goals import get_goal_registry
        get_goal_registry().check(context.get("goal_revision", 0))
        if not resume:
            return await _run_intent_loop(context, llm=llm, resume=False,
                                          supplemental=supplemental, index=index)
        # API retries get a fresh MQTT signing nonce, but retain event_id. Bind
        # the answer to that trusted submission before consuming an interrupt.
        event_id, run_id = context.get("event_id"), context.get("resume_run_id")
        if not event_id or not run_id:
            return {"result": "rejected", "error": "resume_submission_required", "run_id": run_id}
        if context.get("expires_at") and context["expires_at"] <= time.time():
            return {"result": "timeout", "error": "session_expired", "run_id": run_id}
        ledger = FileEffectLedger()
        identity = ("cloud_orchestrator", thread_id_for("cloud_orchestrator", context["session_id"]),
                    run_id, "resume-intent:" + event_id)
        try:
            submission = ledger.reserve(*identity, "resume_intent", {
                "answer": supplemental, "goal_revision": context.get("goal_revision", 0),
                "actor": context.get("actor"), "persist": context.get("persist"),
                "space_id": context.get("space_id", "main")})
        except ValueError:
            return {"result": "rejected", "error": "resume_submission_conflict", "run_id": run_id}
        saved = submission.get("result")
        if saved is not None:
            get_goal_registry().check(context.get("goal_revision", 0))
            if not saved.get("checkpoint_id"):
                return saved
            snapshot = FileCheckpointSaver().get_tuple({"configurable": {
                "thread_id": identity[1], "checkpoint_id": saved["checkpoint_id"]}})
            values = snapshot.checkpoint.get("channel_values", {}) if snapshot else {}
            data = values.get("run") or {}
            if (data.get("run_id") != run_id or data.get("session_id") != context["session_id"]):
                return {"result": "unknown", "error": "resume_receipt_unavailable", "run_id": run_id}
            current = Run(**data)
            pending = values.get("decision") or {}
            if current.status == "executing" and pending.get("kind") == "ask":
                current.status, current.response = "needs_clarification", pending.get("question", "")
                current.question = current.response
            if current.deadline <= time.time() and current.status == "needs_clarification":
                return {"result": "timeout", "error": "run_expired", "run_id": run_id}
            return {"run_id": run_id, "trace_id": current.trace_id or run_id,
                    "result": current.status, "response": current.response,
                    "emotion": current.emotion, "reply_source": current.reply_source,
                    "steps": current.steps, "question": current.question or None}
        if submission["reservation"] == "existing":
            # A crash can occur on either side of Command(resume). Reading the
            # original run is safe; applying the answer to its next ask is not.
            current = load_run(run_id, context["session_id"], "cloud_orchestrator", index=index)
            return {"run_id": run_id, "result": "unknown", "error": "resume_submission_unconfirmed",
                    "steps": current.steps if current else []}
        outcome = await _run_intent_loop(context, llm=llm, resume=True,
                                        supplemental=supplemental, index=index)
        head = FileCheckpointSaver().get_tuple({"configurable": {"thread_id": identity[1]}})
        head_run = (head.checkpoint.get("channel_values", {}).get("run") or {}) if head else {}
        if head and head_run.get("run_id") == run_id and outcome.get("result") != "rejected":
            receipt = {"result": outcome["result"], "run_id": run_id,
                       "checkpoint_id": head.config["configurable"]["checkpoint_id"]}
        else:
            receipt = outcome
        ledger.mark_result(*identity, receipt)
        return outcome


async def _run_intent_loop(context: dict, *, llm, resume: bool,
                     supplemental: str, index: FileRunIndex) -> dict:
    session_id = context["session_id"]
    run_id = context.get("resume_run_id") or context.get("event_id") or uuid.uuid4().hex
    agent_id = "cloud_orchestrator"
    thread_id = thread_id_for(agent_id, session_id)
    saver = FileCheckpointSaver()
    route = index.get(run_id, session_id, agent_id=agent_id)
    previous = load_run(run_id, session_id, agent_id, index=index, checkpointer=saver) if route else None
    if previous and previous.status == "executing":
        previous = _checkpoint_run(saver, route["thread_id"], run_id)
    if previous and not resume:
        return {"run_id": run_id, "result": previous.status,
                "response": previous.response if previous.reply_source != "runtime" else "",
                "emotion": previous.emotion,
                "steps": previous.steps}
    if resume and (not previous or previous.status != "needs_clarification"):
        return {"run_id": run_id, "result": "rejected", "error": "run_not_resumable"}
    if route and not resume:
        return {"run_id": run_id, "result": "unknown", "response": "", "steps": []}
    # Reserve the child search budget plus planning/reply time before selecting
    # tools. An explicit user/session deadline remains the hard upper bound.
    from cloud.agents.steward.state import intent_deadline
    deadline = intent_deadline(context.get("expires_at"))
    if context.get("deadline"):
        deadline = min(deadline, context["deadline"])
    if resume:
        run = previous
        run.attempt += 1
        emit_agent_event("run.resumed", trace_id=run.trace_id or run.run_id,
                         run_id=run.run_id, agent_id="cloud_orchestrator",
                         session_id=session_id, supplement=supplemental)
    else:
        latest = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        if latest:
            values = latest.checkpoint.get("channel_values", {})
            other_run = values.get("run") or {}
            awaiting_answer = (values.get("decision") or {}).get("kind") == "ask"
            from cloud.space.user_goals import get_goal_registry
            still_current = get_goal_registry().is_current(other_run.get("goal_revision", 0))
            still_running = (still_current and other_run.get("status") == "executing" and
                             (awaiting_answer or float(other_run.get("deadline") or 0) > time.time()))
            if other_run.get("run_id") != run_id and still_running:
                return {"run_id": run_id, "result": "rejected", "error": "session_busy"}
        run = Run(run_id, session_id, context["user_msg"], deadline)
        run.trace_id = context.get("trace_id") or "tr_" + uuid.uuid4().hex
        run.parent_run_id = context.get("parent_run_id") or ""
        run.agent_id = "cloud_orchestrator"
        run.origin_kind = context.get("origin_kind") or "user_delegated"
        run.goal_revision = context.get("goal_revision", 0)
        try:
            index.put_if_absent(run_id, agent_id, session_id, thread_id)
        except ValueError:
            return {"run_id": run_id, "result": "rejected", "error": "run_id_conflict"}
    context = {**context, "source_text": supplemental if resume else context["user_msg"]}
    if resume:
        context = {**context, "user_msg": run.goal}
    model = None
    execute = make_executor(run, context, resume)
    def on_progress(phase: str, step: dict | None) -> None:
        transport.do_publish_ui_event(session_id, "agent_progress",
                                      **progress_event_facts(run, phase, step))

    async def finalize(current: Run) -> Run:
        from cloud.agents.steward.device_replies import publish_device_replies
        await publish_device_replies(current, context=context, transport=transport,
                                     model_factory=get_text_model)
        profile = await invoke_blocking(get_profile)
        reply_context = await invoke_blocking(build_agent_context, "steward", profile=profile,
            query=current.goal, execution_context=context, space=current.decision_space)
        return await finalize_steward_reply(
            current, model=model, instructions=lambda value: reply_prompt(value, profile),
            context={"agent_context": reply_context})

    async def messages_for(current: Run):
        messages = await invoke_blocking(build_messages, current, supplemental, execution_context=context)
        if context.get("selection"):
            messages.insert(1, context_message({"training_selection": context["selection"]}))
        return messages

    @async_model_clients()
    async def invoke_graph():
        nonlocal model
        model = llm or get_text_model("steward")
        return await run_role_graph(
            run, model=model, tool_schemas=STEWARD_TOOL_SCHEMAS,
            build_messages=messages_for, execute=execute,
            resume_tool=make_delegated_resumer(context),
            on_progress=on_progress, checkpointer=saver,
            finalize=finalize,
            once_per_run_tools=ONCE_PER_RUN_TOOLS,
            effectful=lambda name: name in {"invoke_skill", "apply_training", "propose_training", "send_message", "start_activity",
                                              "set_space_constraint", "clear_space_constraints", "remember_fact", "forget_fact"},
            resume=resume, resume_value=supplemental)

    with bind_context(trace_id=run.trace_id or run.run_id, run_id=run.run_id,
                      parent_run_id=run.parent_run_id or None, agent_id="cloud_orchestrator",
                      session_id=session_id, origin_kind=run.origin_kind):
        await invoke_graph()
    if run.status != "needs_clarification":
        pin_completed_run(run_id, session_id, agent_id, index=index, checkpointer=saver)
    from cloud.space.user_goals import get_goal_registry
    if not get_goal_registry().is_current(run.goal_revision):
        transport.do_publish_ui_event(session_id, "run_stage", run_id=run_id,
            trace_id=run.trace_id or run_id, status="cancelled", stage="done",
            goal_revision=run.goal_revision, reason="newer_user_goal")
        return {"run_id": run_id, "result": "cancelled", "response": "",
                "steps": run.steps, "goal_revision": run.goal_revision}
    stage = ("question" if run.status == "needs_clarification" else
             "done" if run.status == "ok" else
             "partial" if run.status == "partial" else "failed")
    transport.do_publish_ui_event(session_id, "agent_reply" if run.response and run.reply_source != "runtime" else "reply_error",
        run_id=run_id, trace_id=run.trace_id or run_id, status=run.status,
        text=run.response, emotion=run.emotion, reply_source=run.reply_source,
        goal_revision=run.goal_revision,
        event_id=stable_reply_event_id(run), submission_id=context.get("event_id"),
        reply_kind="clarification" if run.status == "needs_clarification" else "final")
    transport.do_publish_ui_event(session_id, "run_stage", run_id=run_id,
        trace_id=run.trace_id or run_id, status=run.status, stage=stage,
        question=run.question or None, sequence=run.model_turn * 1000 + len(run.steps) * 10 + 10,
        event_id=f"{run_id}:control:{run.model_turn}:{stage}")
    on_progress("finished", None)
    if run.response:
        emit_agent_event("reply.emitted", trace_id=run.trace_id or run.run_id,
                         run_id=run.run_id, agent_id="cloud_orchestrator", session_id=session_id,
                         reply_kind="final", channel="mqtt_feedback", reply=run.response)
    return {"run_id": run_id, "trace_id": run.trace_id or run_id,
            "result": run.status, "response": run.response,
            "emotion": run.emotion, "reply_source": run.reply_source,
            "steps": run.steps, "question": run.question or None}
