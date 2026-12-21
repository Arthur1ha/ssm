"""cloud.esp32.router — ESP32 桌面智能体 HTTP 端点。"""

import json
import os
import re
import threading
import time
import uuid
from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from cloud.esp32 import service as _esp32_agent
from cloud.api.auth import require_admin, require_admin_csrf, require_session
from cloud.space.execution import ExecutionContext, require_service_context
from cloud.agents.common.training.models import ApplyTraining

router = APIRouter(prefix="/api/esp32", tags=["esp32"])
internal_router = APIRouter(prefix="/api/internal/esp32", tags=["esp32-internal"])
_LED_UNIT_ID = os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")
_activity_mode_owner: str | None = None
_activity_mode_lock = threading.RLock()


def get_activity_mode_owner() -> str | None:
    with _activity_mode_lock:
        return _activity_mode_owner


def set_activity_mode(mode: str, activity_id: str) -> dict:
    """Server-validated activity mode transition with ownership protection."""
    global _activity_mode_owner
    if not activity_id.startswith("act_") or mode not in {"manual", "reactive"}:
        raise ValueError("invalid activity mode request")
    with _activity_mode_lock:
        agent = _esp32_agent.get_agent()
        if agent is None:
            return {"ok": False, "mode": "unknown", "reason": "agent_unavailable"}
        current = agent.get_autonomy_mode()
        if mode == "manual" and _activity_mode_owner != activity_id:
            return {"ok": False, "mode": current, "reason": "not_activity_owned"}
        if mode == "reactive" and current != "manual" and _activity_mode_owner != activity_id:
            return {"ok": False, "mode": current, "reason": "mode_owned_elsewhere"}
        agent.set_autonomy_mode(mode)
        _activity_mode_owner = activity_id if mode == "reactive" else None
        actual = agent.get_autonomy_mode()
        return {"ok": actual == mode, "mode": actual, "owner": _activity_mode_owner}


def _require_led_unit(unit_id: str) -> None:
    if unit_id != _LED_UNIT_ID:
        raise HTTPException(status_code=404, detail="lamp agent is not available for this unit")


class AutonomyRequest(BaseModel):
    mode: str


class ChatRequest(BaseModel):
    text: str
    run_id: str | None = None
    resume: bool = False
    selection: dict | None = None


class SemanticTaskRequest(BaseModel):
    goal: str | None = None
    params: dict = Field(default_factory=dict)
    task_id: str
    deadline: float | None = None
    trace_id: str | None = None
    parent_run_id: str | None = None
    training: ApplyTraining | None = None


class SemanticResumeRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    clarification_id: str = Field(min_length=1, max_length=256)


@router.get("/autonomy")
async def esp32_autonomy_get(_session: dict = Depends(require_session)):
    """返回灯智能体当前自主模式（manual / reactive）。"""
    agent = _esp32_agent.get_agent()
    if agent is None:
        raise HTTPException(status_code=503, detail="ESP32 Agent 未初始化")
    return {"mode": agent.get_autonomy_mode()}


@router.put("/autonomy")
async def esp32_autonomy_set(req: AutonomyRequest, _session: dict = Depends(require_admin_csrf)):
    """Configure spontaneous lighting without taking over saved responses."""
    agent = _esp32_agent.get_agent()
    if agent is None:
        raise HTTPException(status_code=503, detail="ESP32 Agent 未初始化")
    global _activity_mode_owner
    try:
        with _activity_mode_lock:
            agent.set_autonomy_mode(req.mode)
            _activity_mode_owner = None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "mode": agent.get_autonomy_mode()}


@router.post("/{unit_id}/chat")
async def esp32_chat(unit_id: str, req: ChatRequest, _session: dict = Depends(require_admin_csrf)):
    """设备页对话直达灯智能体：控灯、调教或闲聊。"""
    _require_led_unit(unit_id)
    from cloud.api.intents import execute_lamp_chat, _require_online_unit
    from cloud.api.activity import user_intervention
    _require_online_unit(unit_id)
    await user_intervention()
    return await execute_lamp_chat(unit_id, req.text, _session,
                                   run_id=req.run_id, resume=req.resume, selection=req.selection)


@router.get("/{unit_id}/memory")
async def esp32_memory(unit_id: str, _session: dict = Depends(require_admin)):
    """返回灯智能体的成长资产：调教记录 + 历史规律摘要。"""
    _require_led_unit(unit_id)
    from cloud.agents.lamp.memory.episode import recent
    from cloud.agents.lamp.memory.daily_summary import summarize_day
    agent = _esp32_agent.get_agent()
    belief = getattr(agent, "_belief_summary", "") if agent else ""
    return {"belief_summary": belief,
            "episodes": recent(), "daily_summary": summarize_day()}


@internal_router.post("/{unit_id}/agent/tasks", include_in_schema=False)
def invoke_lamp_semantic_task(unit_id: str, req: SemanticTaskRequest,
                              context: ExecutionContext = Depends(require_service_context)):
    """Trusted orchestration entry; semantic planning stays in the lamp brain."""
    _require_led_unit(unit_id)
    if req.training is not None:
        if req.training.unit_id != unit_id:
            raise HTTPException(status_code=422, detail="training_target_mismatch")
        context = replace(context, training_ref=req.training.teaching_id,
                          training_revision=req.training.revision,
                          training_overrides=req.training.overrides)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", req.task_id):
        raise HTTPException(status_code=400, detail="invalid task_id")
    if req.trace_id is not None and not re.fullmatch(r"tr_[A-Fa-f0-9]{32}", req.trace_id):
        raise HTTPException(status_code=400, detail="invalid trace_id")
    if req.parent_run_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", req.parent_run_id):
        raise HTTPException(status_code=400, detail="invalid parent_run_id")
    from cloud.esp32.card import lighting_goal
    try:
        if req.goal is not None and req.params and req.params != {"goal": req.goal}:
            raise ValueError("conflicting lighting parameters")
        goal = lighting_goal({"goal": req.goal} if req.goal is not None else req.params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if context.origin_kind != "user_delegated" or context.expires_at <= time.time():
        raise HTTPException(status_code=403, detail="a live delegated session is required")
    from cloud.cards.registry import get_registry
    card = get_registry().get_card(unit_id)
    if not card or not card.get("online") or not any(
        skill.get("id") == "adjust_lighting" for skill in card.get("skills", [])
    ):
        raise HTTPException(status_code=503, detail="lamp semantic skill unavailable")
    agent = _esp32_agent.get_agent()
    if agent is None:
        raise HTTPException(status_code=503, detail="lamp brain unavailable")
    from cloud.esp32.tasks import run_once
    trace_id = req.trace_id or "tr_" + uuid.uuid4().hex
    def work():
        from cloud.api.intents import _dispatch_mqtt_task
        session = {"session_id": context.session_id, "actor": context.actor,
                   "expires_at": context.expires_at, "persist": False}
        def dispatch(uid, act, arguments, _context, source, *, task_id=None):
            from cloud.esp32.tasks import update_progress
            physical_id = task_id or "task_" + uuid.uuid4().hex
            update_progress(req.task_id, physical_id)
            _dispatch_mqtt_task(uid, act, arguments, session,
                                source=source, task_id=physical_id)
            return physical_id
        result = agent.run_user_loop(goal, unit_id, replace(context, persist=False),
                                     dispatch, lighting_only=True, run_id=req.task_id,
                                     trace_id=trace_id,
                                     parent_run_id=req.parent_run_id,
                                     deadline=req.deadline)
        return {**result, "physical_task_id": result.get("task_id"),
                **({'training_ref': context.training_ref,
                    'training_revision': context.training_revision} if context.training_ref else {})}
    # FastAPI runs synchronous route handlers in its worker pool. Waiting for
    # the result here therefore leaves the API event loop free for MQTT/SSE.
    fingerprint = (context.session_id, unit_id, goal)
    if req.training:
        fingerprint += (json.dumps(req.training.model_dump(), sort_keys=True,
                                   ensure_ascii=False, allow_nan=False),)
    return run_once(req.task_id, fingerprint, work,
                    trace_id=trace_id)


@internal_router.post("/{unit_id}/agent/tasks/{task_id}/resume", include_in_schema=False)
async def resume_lamp_semantic_task(unit_id: str, task_id: str, req: SemanticResumeRequest,
                                     context: ExecutionContext = Depends(require_service_context)):
    """Answer the original delegated lamp Graph without submitting another task."""
    _require_led_unit(unit_id)
    from cloud.agents.common.delegated_resume import resume_existing_run
    from cloud.agents.common.runner import invoke_blocking
    from cloud.agents.lamp.graph import _response
    from cloud.esp32.tasks import get, record_resumed_result, update_progress
    if context.origin_kind != "user_delegated" or context.expires_at <= time.time():
        raise HTTPException(status_code=403, detail="a live delegated session is required")
    if get(task_id, context.session_id) is None:
        raise HTTPException(status_code=404, detail="task not found")
    agent = _esp32_agent.get_agent()
    if agent is None:
        raise HTTPException(status_code=503, detail="lamp brain unavailable")

    async def resume(original):
        from cloud.api.intents import _dispatch_mqtt_task, _require_online_unit
        _require_online_unit(unit_id)
        session = {"session_id": context.session_id, "actor": context.actor,
                   "expires_at": context.expires_at, "persist": False,
                   "goal_revision": original.goal_revision}
        record_resumed_result(task_id, context.session_id,
                              {"result": "executing", "trace_id": original.trace_id})
        def dispatch(uid, action, params, _context, source, *, task_id=None):
            physical_id = task_id or "task_" + uuid.uuid4().hex
            update_progress(original.run_id, physical_id)
            _dispatch_mqtt_task(uid, action, params, session, source=source, task_id=physical_id)
            return physical_id
        result = await invoke_blocking(agent.run_user_loop, req.message, unit_id,
            replace(context, persist=False), dispatch, lighting_only=True,
            run_id=original.run_id, resume=True, trace_id=original.trace_id,
            parent_run_id=original.parent_run_id, deadline=original.deadline)
        return {**result, "physical_task_id": result.get("task_id")}

    result = await resume_existing_run(unit_id, task_id, context, req.message,
        req.clarification_id, resume=resume, snapshot=_response)
    if result.get("result") not in {"unknown", "rejected"}:
        result = record_resumed_result(task_id, context.session_id, result)
    return result


@internal_router.get("/{unit_id}/agent/tasks/{task_id}", include_in_schema=False)
async def get_lamp_semantic_task(unit_id: str, task_id: str,
                                 context: ExecutionContext = Depends(require_service_context)):
    _require_led_unit(unit_id)
    from cloud.esp32.tasks import get, update_late_result
    result = get(task_id, context.session_id)
    if result is None:
        raise HTTPException(status_code=404, detail="task not found")
    if (result.get("result") == "timeout" and result.get("physical_task_id")
            and result.get("resumed") is not True):
        agent = _esp32_agent.get_agent()
        if agent:
            physical = agent._state.get_task_result(result["physical_task_id"])
            if physical:
                if result.get('training_ref'):
                    # A late receipt confirms one step, not all remaining
                    # transitions in a paused teaching behavior.
                    result = {**result, 'last_step_result': physical}
                else:
                    result = update_late_result(task_id, context.session_id, physical) or result
    return result
