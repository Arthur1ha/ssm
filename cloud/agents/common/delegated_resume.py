"""Idempotent answers to an existing role Graph interrupt.

Only the original LangGraph is resumed. This adapter binds one answer to the
server-issued question identity; it never reconstructs or dispatches actions.
"""
from __future__ import annotations

from hashlib import sha256
import time

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.views import load_run
from cloud.space.user_goals import get_goal_registry


def question_id(run) -> str | None:
    return f"{run.run_id}:{run.model_turn}" if run.status == "needs_clarification" else None


async def resume_existing_run(agent_id, task_id, context, answer, expected_question,
                              *, resume, snapshot):
    """Reserve the answer before resuming; ambiguous retries only read state."""
    get_goal_registry().check(context.goal_revision)
    original = load_run(task_id, context.session_id, agent_id)
    if original is None:
        return {"result": "rejected", "error": "run_not_found", "task_id": task_id}
    if original.goal_revision != context.goal_revision:
        return {"result": "cancelled", "error": "user_goal_superseded", "task_id": task_id}
    if context.expires_at and context.expires_at <= time.time():
        return {"result": "timeout", "error": "session_expired", "task_id": task_id}
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
        return {"result": "rejected", "error": "invalid_clarification_answer", "task_id": task_id}
    token = expected_question or question_id(original)
    if not isinstance(token, str) or not token or len(token) > 256:
        return {"result": "rejected", "error": "clarification_required", "task_id": task_id}
    ledger = FileEffectLedger()
    identity = (agent_id, "resume:" + context.session_id, task_id, sha256(token.encode()).hexdigest())
    prior = ledger.read(*identity)
    if prior is None:
        if original.deadline <= time.time():
            return {"result": "timeout", "error": "run_expired", "task_id": task_id}
        head = FileCheckpointSaver().get_tuple({"configurable": {
            "thread_id": thread_id_for(agent_id, context.session_id)}})
        head_run = (head.checkpoint.get("channel_values", {}).get("run") or {}) if head else {}
        if (original.status != "needs_clarification" or question_id(original) != token
                or head_run.get("run_id") != task_id):
            return {"result": "rejected", "error": "run_not_resumable", "task_id": task_id}
    try:
        reserved = ledger.reserve(*identity, "answer_clarification", {"answer": answer, "question": token})
    except ValueError:
        return {"result": "rejected", "error": "clarification_answer_conflict", "task_id": task_id}
    if reserved.get("result") is not None:
        return reserved["result"]
    if reserved["reservation"] == "existing":
        result = snapshot(original)
        if original.status == "needs_clarification" and question_id(original) == token:
            return {"result": "unknown", "error": "resume_result_unconfirmed", "task_id": task_id}
    else:
        result = await resume(original)
    if result.get("result") not in {"unknown", "timeout", "executing"}:
        ledger.mark_result(*identity, result)
    return result
