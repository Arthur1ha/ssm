"""Card-backed steward tools and trusted domain execution."""

from __future__ import annotations

import json
import logging
import time
from copy import deepcopy
from typing import Any

from pydantic import BaseModel, Field, ConfigDict
from cloud.agents.common.runner import invoke_blocking
from cloud.agents.common.tool_results import prior_tool_step
from cloud.observability import current_event_context, emit_agent_event
from cloud.agents.steward.tools.coordination import allows_step
from cloud.agents.steward.tools.card import validate_public_skill
from cloud.peers.cancellation import peer_coordination_cancelled
from cloud.agents.steward.tools.policy import http_timeout_for, skill_requires_persistence
from cloud.agents.steward.tools.state import read_cached_state, steward_space_context
from cloud.space.registry import DEFAULT_SPACE_ID, get_space_registry, is_space_agent
from cloud.cards.registry import device_online
from cloud.personality.names import display_name
from cloud.space.context import get_space_context
from cloud.space.constraints import get_constraint_store
from cloud.orchestrator import tools as transport

logger = logging.getLogger("agents.steward.tools")

def _cards(context: dict) -> dict:
    cards = transport._registry.get_all_cards() if transport._registry else {}
    if not isinstance(cards, dict):
        return {}
    space_id = context.get("space_id") or DEFAULT_SPACE_ID
    if space_id != DEFAULT_SPACE_ID:
        return {}
    # Final membership check is repeated by validate_public_skill at dispatch.
    return {uid: card for uid, card in cards.items() if isinstance(card, dict)}

def _public_view(cards: dict, unit_id: str | None = None) -> list:
    """Disclose the skill contract only for the explicitly selected member."""
    now = time.time()
    devices = set(get_space_registry().get_space()["device_ids"])
    fields = ("id", "name", "description", "params_schema") if unit_id else ("id", "name")
    members = []
    for uid, card in cards.items():
        if unit_id is not None and uid != unit_id:
            continue
        kind = card.get("agent_type")
        if not is_space_agent(card, devices):
            continue
        member = {"unit_id": uid, "name": display_name(uid, card.get("name") or uid),
                  "online": device_online(card, now), "agent_type": kind,
                  "skills": [{key: skill[key] for key in fields if key in skill}
                             for skill in card.get("skills", [])]}
        if unit_id:
            member["observations"] = card.get("observations", [])
        members.append(member)
    return members


def _wait_mqtt_result(task_id: str, session_id: str, deadline: float,
                      *, unit_id: str) -> dict:
    from cloud.esp32.physical_tasks import get as get_physical_result
    while time.time() < deadline:
        result = get_physical_result(task_id, unit_id=unit_id, session_id=session_id)
        if isinstance(result, dict):
            status = result.get("result")
            if status in {"ok", "accepted", "blocked", "rejected", "error", "cancelled", "timeout"}:
                return result
        time.sleep(0.1)
    return {"result": "timeout", "task_id": task_id, "error": "edge_result_unconfirmed"}

def _invoke_skill(context: dict, arguments: dict, step_id: str, deadline: float) -> dict:
    unit_id, skill_id, params = (arguments.get("unit_id"), arguments.get("skill_id"),
                                 arguments.get("params"))
    if not isinstance(unit_id, str) or not isinstance(skill_id, str) or not isinstance(params, dict):
        return {"result": "rejected", "error": "invalid_skill_arguments"}
    card = _cards(context).get(unit_id)
    skill = next((s for s in card.get("skills", []) if s.get("id") == skill_id), None) if card else None
    if not skill:
        return {"result": "blocked", "error": "target_or_skill_unavailable"}
    if skill_requires_persistence(skill) and not context.get("persist"):
        return {"result": "rejected", "error": "persistence_permission_denied"}
    task = {"unit_id": unit_id, "skill_id": skill_id, "params": params, "task_id": step_id}
    try:
        selected = validate_public_skill(card, skill, params, context)
        kind = selected.get("kind")
        if context.get("origin_kind") and not allows_step(task, skill, kind, context["origin_kind"]):
            return {"result": "blocked", "error": "coordination_skill_denied"}
    except (ValueError, PermissionError) as exc:
        return {"result": "rejected", "error": str(exc)[:120]}
    if kind == "mqtt":
        from cloud.esp32.tool_executor import execute_physical
        from cloud.esp32.tool_registry import PHYSICAL_ACTIONS
        from cloud.esp32.physical_tasks import record_result
        from cloud.space.execution import ExecutionContext
        execution = ExecutionContext(
            context["session_id"], context.get("actor", "visitor"), bool(context.get("persist")),
            context.get("space_id", "main"), context.get("origin_kind", "user_delegated"),
            context.get("expires_at") or 0,
            requester=context.get("requester"),
            goal_revision=context.get("goal_revision", 0),
            training_ref=context.get("training_ref"),
            training_revision=context.get("training_revision"),
            training_overrides=context.get("training_overrides"))

        def dispatch(uid, action, physical_params, trusted, source, *, task_id):
            transport.do_publish_task(uid, task_id, action, physical_params,
                                      trusted.session_id, context={
                                          "actor": trusted.actor, "persist": trusted.persist,
                                          "space_id": trusted.space_id, "source": source,
                                          "goal_revision": trusted.goal_revision})
            return task_id

        result = execute_physical(
            state=transport._state, unit_id=unit_id,
            action=(skill.get("invoke") or {}).get("action", ""), params=params,
            context=execution, dispatch=dispatch, task_id=step_id,
            card=card, source="orchestrator", wait=False)
        if result.get("result") in {"executing", "unknown"}:
            action = (skill.get("invoke") or {}).get("action", "")
            result = _wait_mqtt_result(step_id, context["session_id"],
                                       min(deadline, time.time() + PHYSICAL_ACTIONS[action]["timeout"]),
                                       unit_id=unit_id)
            if result.get("result") != "timeout":
                record_result(step_id, unit_id, result)
        emit_agent_event("device.result", task_id=step_id, target_unit_id=unit_id,
                         status=result.get("result"), result=result,
                         completion_basis="edge_result" if result.get("result") != "timeout" else "unconfirmed")
    elif kind == "http":
        from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
        correlation = current_event_context()
        body = {"session_id": context["session_id"], "actor": context.get("actor"),
                "persist": context.get("persist"), "space_id": context.get("space_id"),
                "origin_kind": context.get("origin_kind") or "user_delegated",
                "expires_at": context.get("expires_at"),
                "goal_revision": context.get("goal_revision", 0),
                "message": arguments.get("message") or params.get("message") or params.get("goal")
                           or f"请执行 {skill_id}：{json.dumps(params, ensure_ascii=False)}",
                "goal": params.get("goal"), "skill_id": skill_id, "params": params,
                "task_id": step_id,
                "deadline": min(deadline, time.time() + (SEARCH_SERVER_TIMEOUT_S if skill_id in {
                    "go2_chat", "go2_navigate"} else 90)),
                "trace_id": correlation.get("trace_id"),
                "parent_run_id": correlation.get("run_id")}
        if context.get("training_ref"):
            body["training"] = {
                "unit_id": unit_id, "teaching_id": context["training_ref"],
                "revision": context["training_revision"],
                "overrides": context.get("training_overrides") or {},
            }
        timeout = (max(1, deadline - time.time()) if unit_id == "go2" or skill_id == "adjust_lighting"
                   else min(http_timeout_for(card, skill_id), max(1, deadline - time.time())))
        try:
            result = transport.do_http_dispatch(selected.get("endpoint", ""), body, timeout)
        except Exception as exc:
            logger.warning("run step=%s http failed: %s", step_id, type(exc).__name__)
            result = {"result": "timeout", "error": "http_result_unknown", "task_id": step_id}
    else:
        result = {"result": "rejected", "error": "unsupported_transport"}
    # The snapshot is evidence with its original device/receipt timestamps,
    # not another success receipt. Never refresh it when an action returns.
    if kind == "mqtt":
        snapshot = _cards(context).get(unit_id, {})
        if isinstance(snapshot.get("state"), dict):
            result = {**result, "physical_state": deepcopy(snapshot["state"])}
    return {**result, "task_id": result.get("task_id") or step_id,
            "query_endpoint": selected.get("endpoint") if kind == "http" else None,
            "unit_id": unit_id, "skill_id": skill_id}

class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")

class ListAgents(_Args):
    """列出当前空间成员与技能索引。指定 unit_id 读取该成员的公开技能说明、参数格式和观测声明。"""
    unit_id: str | None = Field(default=None, min_length=1)

class GetSpaceContext(_Args):
    """读取可信空间现状。"""

class ReadState(_Args):
    """读取当前空间传感器与执行器的 MQTT 缓存快照，不向硬件发起实时查询。

    观察含来源、时间和 current/stale/unknown 新鲜度；过期或未知数据不表示当前事实。
    result=ok 仅表示读取成功，不确认动作完成；任务未确认时用 await_result 按原 task_id 查询。
    """

class InvokeSkill(_Args):
    """按 list_agents 返回的当前 Card 调用公开技能并等待结果。

    params 遵守该技能声明，不构造传输地址；成功含义以技能契约为准。
    未确认或受阻时不能以盲走等方式替代。自主活动启动后由设备自主决策。
    """
    unit_id: str
    skill_id: str
    params: dict[str, Any]
    message: str | None = None

class AwaitResult(_Args):
    """用原 task_id 查询既有任务结果；超时后不换新 ID 重发物理动作。"""
    task_id: str

class SendMessage(_Args):
    """向同空间智能体转达消息；accepted 只表示投递，不表示答应或完成。

    用户指定设备邀请同伴游戏时，先 start_activity，再把原意转达给发起设备，
    由它自主发出邀请、受邀方自主决定；不要替设备出题或派发物理动作冒充邀请。
    """
    target: str
    content: str
    reply_to: str | None = None

class StartActivity(_Args):
    """仅在经验证的直接用户请求明确要求设备自主活动时调用，无需参数。

    服务端按用户原话启动在线设备的自主模式，不要求逐个指定设备或结束时间。
    活动不自动过期，下次用户介入由 API 结束；仅报告实际加入情况，包括部分失败。
    joined 表示加入自主活动，后续玩法由设备自行商量；对外简短确认安排已交给设备即可。
    单次命令、情境表达、假设、回忆、询问及同伴消息不构成启动授权。
    启动后具体动作由设备决定；若用户还指定设备互邀游戏，再用 send_message 转达。
    活动原话已传给参与设备；未指定邀请发起方等额外转达需求时，启动后直接收尾，
    不再发消息重复通知设备活动已经开始。
    """

class SetSpaceConstraint(_Args):
    """仅分享经验证的直接用户请求中明确要求多个智能体共同遵守的空间要求。

    text 为用户原话连续片段，targets 用成员 ID 或 ['*']；私人对话和同伴消息不可共享。
    仅记录后续决策约束，不触发设备动作；用户另有明确即时动作时才继续调用公开技能。
    """
    text: str
    targets: list[str]
    ttl_s: int = Field(default=300, ge=1, le=3600)

class ClearSpaceConstraints(_Args):
    """用户明确撤销当前空间要求时，移除本会话的共享要求。"""

STEWARD_TOOL_SCHEMAS = {
    "list_agents": ListAgents, "get_space_context": GetSpaceContext,
    "read_state": ReadState, "invoke_skill": InvokeSkill,
    "await_result": AwaitResult,
    "send_message": SendMessage, "start_activity": StartActivity,
    "set_space_constraint": SetSpaceConstraint,
    "clear_space_constraints": ClearSpaceConstraints,
}

# One lifecycle operation per trusted user goal; other tools remain repeatable.
ONCE_PER_RUN_TOOLS = frozenset({"start_activity"})


def make_delegated_resumer(context: dict):
    """Bind resume routing to the original observed step, never model arguments."""
    async def resume(current, step, answer, reconcile):
        from cloud.space.user_goals import get_goal_registry
        get_goal_registry().check(current.goal_revision)
        receipt = step.get("result") or {}
        endpoint, task_id = receipt.get("query_endpoint"), receipt.get("task_id")
        token = receipt.get("clarification_id")
        if (step.get("tool") not in {"invoke_skill", "apply_training"}
                or not endpoint or not task_id or not token):
            return {"result": "rejected", "error": "delegated_resume_binding_unavailable"}
        if current.deadline <= time.time() or context.get("expires_at", 0) <= time.time():
            return {"result": "timeout", "error": "delegated_run_expired"}
        if reconcile:
            result = await invoke_blocking(transport.do_http_task_status, endpoint, task_id,
                                           context, min(5, max(.1, current.deadline - time.time())))
            if result.get("result") == "needs_clarification" and result.get("clarification_id") == token:
                result = {"result": "unknown", "error": "resume_result_unconfirmed"}
        else:
            result = await invoke_blocking(transport.do_http_resume_task, endpoint, task_id,
                context, answer, token, min(25, max(.1, current.deadline - time.time())))
        return {**result, "task_id": task_id, "query_endpoint": endpoint,
                "unit_id": receipt.get("unit_id"), "skill_id": receipt.get("skill_id")}
    return resume


def make_executor(run, context: dict, resume: bool = False):
    """Bind the trusted context and domain services to one Graph tool call."""
    run_id, session_id = run.run_id, run.session_id
    training_attempt_start = len(run.steps)
    async def execute(name: str, args: dict, step_id: str) -> dict:
        from cloud.space.user_goals import get_goal_registry
        get_goal_registry().check(context.get("goal_revision", 0))
        if context.get("peer_request_id") and peer_coordination_cancelled(context["peer_request_id"]):
            return {"result": "cancelled", "error": "higher_priority_user_request"}
        if context.get("expires_at") and context["expires_at"] <= time.time():
            return {"result": "timeout", "error": "session_expired"}
        from cloud.agents.common.memory_tools import execute_memory_tool
        memory_result = await execute_memory_tool(name, args, step_id, role="steward",
            run=run, execution_context=context)
        if memory_result is not None:
            return memory_result
        if name in {"invoke_skill", "apply_training", "set_space_constraint",
                    "clear_space_constraints"} and any(
                        step.get("tool") == "start_activity" and
                        (step.get("result") or {}).get("result") == "ok"
                        for step in run.steps):
            return {"result": "rejected", "error": "activity_started_for_this_intent"}
        if name == "apply_training":
            from cloud.agents.common.training.tools import prepare_training_application
            try:
                prepared = await prepare_training_application(args, context)
            except ValueError as exc:
                return {"result": "rejected", "error": str(exc)}
            unit_id = prepared["unit_id"]
            card = _cards(context).get(unit_id) or {}
            # Delegate a single versioned behavior, not individual steps over
            # HTTP. The device service owns its Graph, state and control lease.
            skill_id = 'go2_chat' if card.get('agent_type') == 'robot' else 'adjust_lighting'
            params = ({'message': run.goal} if skill_id == 'go2_chat' else {'goal': run.goal})
            skill = next((item for item in card.get("skills", [])
                          if item.get('id') == skill_id), None)
            if skill is None:
                return {"result": "rejected", "error": "training_action_unavailable"}
            trusted = {**context, **{key: prepared[key] for key in
                       ("training_ref", "training_revision", "training_overrides")}}
            return await invoke_blocking(_invoke_skill, trusted, {
                "unit_id": unit_id, "skill_id": skill["id"], "params": params,
                "message": run.goal,
            }, step_id, run.deadline)
        if name in {"list_training", "propose_training"}:
            from cloud.agents.common.training.tools import execute_training
            if run.parent_run_id or context.get("peer_request_id"):
                return {"result": "rejected", "error": "direct_user_request_required"}
            return await execute_training(name, args, {**context, "run_id": run_id,
                                                      "proposal_attempts": run.steps[training_attempt_start:-1]})
        if name == "list_agents":
            return {"result": "ok", "agents": _public_view(_cards(context), args.get("unit_id"))}
        if name == "get_space_context":
            if args:
                return {"result": "rejected", "error": "invalid_arguments"}
            return {"result": "ok", "space": steward_space_context(
                state=transport._state, registry=transport._registry)}
        if name == "start_activity":
            if (args or resume or context.get("origin_kind", "user_delegated") != "user_delegated"
                    or context.get("peer_request_id") or not context.get("event_id")
                    or type(context.get("user_revision")) is not int):
                return {"result": "rejected", "error": "verified_current_user_intent_required"}
            previous = prior_tool_step(
                (step for step in run.steps if step.get("step_id") != step_id), name)
            if previous is not None:
                return deepcopy(previous.get("result") or {"result": "unknown"})
            try:
                started = await invoke_blocking(
                    transport.do_start_activity, context, run.goal,
                    context["event_id"], context["user_revision"],
                    min(12.0, max(1.0, run.deadline - time.time())))
            except Exception as exc:
                logger.warning("activity start failed run=%s error=%s", run_id, type(exc).__name__)
                # A lost HTTP receipt does not prove the lifecycle operation
                # failed; a new model call must not start it again.
                return {"result": "unknown", "error": "activity_start_unavailable_or_stale"}
            return {"result": "ok", "activity": started["activity"]}
        if name == "send_message":
            started = next((step.get("result") or {} for step in run.steps
                            if step.get("tool") == "start_activity"
                            and (step.get("result") or {}).get("result") == "ok"), None)
            if started is not None:
                activity = started.get("activity") or {}
                target = args.get("target")
                if (context.get("origin_kind") != "user_delegated"
                        or target not in (activity.get("devices") or {})
                        or (activity["devices"][target]).get("status") != "joined"
                        or any(step.get("tool") == "send_message"
                               and step.get("step_id") != step_id
                               and (step.get("result") or {}).get("result") not in {
                                   "blocked", "rejected", "error", "cancelled"}
                               for step in run.steps)):
                    return {"result": "rejected", "error": "activity_message_denied"}
            messenger = getattr(transport, "_messenger", None)
            if messenger is None:
                return {"result": "error", "error": "message_bus_unavailable"}
            return messenger.send_message(
                "cloud_orchestrator", args.get("target"), args.get("content"),
                args.get("reply_to"),
                activity_id=(started.get("activity") or {}).get("activity_id")
                if started is not None else None)
        if name == "set_space_constraint":
            if context.get("origin_kind", "user_delegated") != "user_delegated":
                return {"result": "rejected", "error": "verified_user_required"}
            text = args.get("text")
            targets = args.get("targets")
            ttl = args.get("ttl_s", 300)
            if (not isinstance(text, str) or text not in run.goal or len(text) > 400
                    or not isinstance(targets, list) or not targets
                    or type(ttl) is not int or not 1 <= ttl <= 3600):
                return {"result": "rejected", "error": "invalid_shared_constraint"}
            allowed = {peer["unit_id"] for peer in get_space_context(
                "cloud_orchestrator", state=transport._state,
                registry=transport._registry)["peers"]} | {"*"}
            if any(not isinstance(target, str) or target not in allowed for target in targets):
                return {"result": "rejected", "error": "invalid_constraint_targets"}
            now = time.time()
            item = {"constraint_id": f"{run_id}_current", "text": text,
                    "source_session_id": session_id, "space_id": DEFAULT_SPACE_ID,
                    "targets": targets, "issued_at": now,
                    "expires_at": min(now + ttl, float(context.get("expires_at") or now + ttl))}
            store = get_constraint_store()
            if not store.upsert(item):
                return {"result": "rejected", "error": "invalid_shared_constraint"}
            if not store.publish_current(transport._mqtt):
                store.remove(item["constraint_id"])
                return {"result": "error", "error": "constraint_publish_failed"}
            return {"result": "ok", "constraint_id": item["constraint_id"],
                    "expires_at": item["expires_at"]}
        if name == "clear_space_constraints":
            if context.get("origin_kind", "user_delegated") != "user_delegated" or args:
                return {"result": "rejected", "error": "verified_user_required"}
            store = get_constraint_store()
            store.remove_session(session_id)
            if not store.publish_current(transport._mqtt):
                return {"result": "error", "error": "constraint_publish_failed"}
            return {"result": "ok"}
        if name == "read_state":
            return read_cached_state(transport._state, registry=transport._registry)
        if name == "invoke_skill":
            if args.get("unit_id") == "go2" and args.get("skill_id") == "go2_move" and any(
                step.get("tool") == "invoke_skill"
                and (step.get("params") or {}).get("unit_id") == "go2"
                and (step.get("params") or {}).get("skill_id") == "go2_navigate"
                and ((step.get("params") or {}).get("params") or {}).get("target_type") == "visual"
                and (step.get("result") or {}).get("result") != "ok"
                for step in run.steps[:-1]
            ):
                return {"result": "blocked", "error": "visual_navigation_fallback_denied"}
            return await invoke_blocking(_invoke_skill, context, args, step_id, run.deadline)
        if name == "await_result":
            task_id = args.get("task_id")
            original_step = next((s for s in run.steps
                             if s.get("tool") == "invoke_skill"
                             and (s.get("result") or {}).get("task_id") == task_id), None)
            if not isinstance(task_id, str) or original_step is None:
                return {"result": "rejected", "error": "unknown_task_id"}
            original = original_step["result"]
            endpoint = original.get("query_endpoint")
            if endpoint:
                return await invoke_blocking(
                    transport.do_http_task_status, endpoint, task_id, context,
                    min(5, max(0.1, run.deadline - time.time())))
            unit_id = original.get("unit_id") or (original_step.get("params") or {}).get("unit_id")
            if not isinstance(unit_id, str) or not unit_id:
                return {"result": "rejected", "error": "task_target_unavailable"}
            return await invoke_blocking(
                _wait_mqtt_result, task_id, session_id, min(run.deadline, time.time() + 20),
                unit_id=unit_id)
        return {"result": "rejected", "error": "unknown_tool"}
    return execute

from cloud.agents.common.training.tools import SCHEMAS as TRAINING_SCHEMAS
STEWARD_TOOL_SCHEMAS.update(TRAINING_SCHEMAS)
from cloud.agents.common.memory_tools import SCHEMAS as MEMORY_SCHEMAS
STEWARD_TOOL_SCHEMAS.update(MEMORY_SCHEMAS)
