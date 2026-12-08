"""Facts for a persona reply after the tool loop stops without a safe final."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable

from cloud.agents.common.runner import GraphRun as Run
from cloud.agents.common.emotions import REPLY_INSTRUCTIONS, normalize_emotion, parse_emotional_reply
from cloud.agents.common.messages import reply_messages
from cloud.agents.common.outcomes import effective_steps, outcome_summary
from cloud.agents.common.tool_results import SUCCESS, UNCERTAIN
from cloud.observability import emit_agent_event

logger = logging.getLogger(__name__)

_PUBLIC_REASONS = {
    "localization_unavailable": "暂时未取得可用的位置数据",
    "map_unavailable": "暂时未取得可用的导航地图",
    "posture_not_confirmed": "暂时还不能确认站立姿态",
    "motion_not_observed": "本次没有确认到实际移动",
    "stop_unconfirmed": "暂时还不能确认已经停稳",
    "run_deadline_exceeded": "本次处理时间已用尽",
    "activity_already_started_for_intent": "活动已经启动，无需重复启动",
    "target_unavailable": "目标设备暂时不可用",
    "disconnected": "设备连接已断开",
    "InvalidParameterValue.NoFaceInPhoto": "这张照片中暂未识别到人脸",
}
_DIAGNOSTIC = re.compile(
    r"\b(?:HTTP(?:/\d(?:\.\d)?)?\s+|Error\s+code:\s*)[1-5]\d\d\b"
    r"(?:\s+(?:Bad Request|Unauthorized|Forbidden|Not Found|Internal Server Error|Service Unavailable))?"
    r"|\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b"
    r"|\b[A-Z][A-Za-z0-9]*(?:\.[A-Z][A-Za-z0-9]*)+\b"
    r"|\b[A-Za-z][A-Za-z0-9]*(?:Error|Exception)\b", re.ASCII
)


def public_reply_text(value: object, *, diagnostic: bool = False) -> str:
    """Translate diagnostic fragments without changing receipts or retry policy."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text in _PUBLIC_REASONS:
        return _PUBLIC_REASONS[text]
    if diagnostic and not re.search(r"[\u3400-\u9fff]", text) and not _DIAGNOSTIC.fullmatch(text):
        # Failure messages can be provider prose rather than structured codes.
        # Ordinary English conversation does not take this diagnostic path.
        return "这一步暂时未完成" if text else ""
    cursor = 0
    decoder = json.JSONDecoder()
    while (start := text.find("{", cursor)) >= 0:
        try:
            payload, length = decoder.raw_decode(text[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(payload, dict) and {"error", "error_code", "status_code"}.intersection(payload):
            replacement = "这一步暂时未完成"
            text = text[:start] + replacement + text[start + length:]
            cursor = start + len(replacement)
        else:
            cursor = start + length
    # Hierarchical executor codes describe one feedback, not several failures.
    text = re.sub(r"\b(?:cargo_search_unconfirmed|cargo_push_unconfirmed):", "", text, flags=re.ASCII)
    text = _DIAGNOSTIC.sub(
        lambda match: _PUBLIC_REASONS.get(match.group(), "这一步暂时未完成"), text)
    return text


def step_kind(step: dict) -> str:
    """Persistence and delivery are effects, but are not physical completion."""
    tool = step.get("tool")
    if tool == "list_training":
        return "query"
    result = step.get("result") or {}
    if result.get("result_kind"):
        return result["result_kind"]
    if tool == "apply_training":
        return "training"
    if tool == "propose_training":
        return "training_proposal"
    if step.get("effectful") is False:
        return "query"
    if tool == "send_message":
        return "message"
    if tool == "start_activity":
        return "activity"
    if tool in {"set_space_constraint", "clear_space_constraints", "remember_fact", "forget_fact"}:
        return "configuration"
    return "action"


async def finalize_reply(run: Run, *, model, instructions,
                         validate: Callable | None = None, fallback: Callable | None = None,
                         context: dict | None = None) -> Run:
    """Reuse the decision reply; compose once for a direct tool ending."""
    validator = validate or valid_reply_format
    fallback = fallback or (lambda current: factual_fallback(current.agent_id, current.status, current))
    fields = dict(agent_id=run.agent_id, run_id=run.run_id,
                  trace_id=run.trace_id or run.run_id, session_id=run.session_id)
    expression_emotion = normalize_emotion(run.emotion) if run.emotion_step_id else None
    try:
        outcomes = [(step, step.get("result") or {}) for step in effective_steps(run.steps)]
        receipt_only = (run.status in UNCERTAIN
            or any(result.get("result") not in SUCCESS for _, result in outcomes)
            or any(step_kind(step) == "training_proposal" for step, _ in outcomes)
            or (run.status not in SUCCESS and outcomes and all(
                step_kind(step) in {"query", "validation"} for step, _ in outcomes)))
        if receipt_only:
            # A format-valid sentence cannot establish success or confirmation.
            # These outcomes have authoritative receipt wording; neither a
            # decision draft nor a closing model may upgrade their status.
            run.response, run.reply_source = public_reply_text(fallback(run)), "runtime"
            if run.status in SUCCESS and all(result.get("result") in SUCCESS for _, result in outcomes):
                run.reply_source = "tool_receipt"
            run.emotion = "neutral"
            emit_agent_event("reply.validated", **fields, reply=run.response, validation="receipt",
                             reason="authoritative_outcome", reply_kind="final")
            return run
        if run.decision_draft:
            answer, source = run.decision_draft, "decision_model"
            run.emotion = normalize_emotion(run.emotion)
        elif run.steps and time.time() < run.deadline:
            prompt = instructions(run) if callable(instructions) else instructions
            messages = reply_messages(prompt + "\n" + REPLY_INSTRUCTIONS, run,
                                      context=context)
            emit_agent_event("model.request", **fields, input=messages, goal=run.goal,
                             template_version="factual-reply-v2")
            client = model if hasattr(model, "ainvoke") else model()
            response = await asyncio.wait_for(client.ainvoke(messages),
                                              timeout=max(0.1, run.deadline - time.time()))
            answer, source = getattr(response, "content", ""), "persona_model"
            emit_agent_event("model.response", **fields, output=answer)
            answer, run.emotion = parse_emotional_reply(answer)
        else:
            run.response, run.reply_source = public_reply_text(fallback(run)), "runtime"
            run.emotion = "neutral"
            return run
        if not validator(answer, run):
            raise ValueError("invalid_reply_format")
        run.response, run.reply_source = public_reply_text(answer), source
        emit_agent_event("reply.validated", **fields, reply=run.response, validation="format",
                         reason="decision_final" if source == "decision_model" else "factual_reply",
                         reply_kind="final")
    except Exception as exc:
        logger.warning("agent reply unavailable agent=%s run=%s error=%s",
                       run.agent_id, run.run_id, type(exc).__name__)
        run.response, run.reply_source = public_reply_text(fallback(run)), "runtime"
        run.emotion = "neutral"
    finally:
        if expression_emotion is not None:
            # Execution can fail while the original expressive intent remains;
            # the receipt controls factual wording, not this presentation field.
            run.emotion = expression_emotion
    return run


def valid_reply_format(value: object, run: Run | None = None) -> bool:
    """Check the text envelope only; wording cannot prove device completion."""
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= 4000
            and not value.lstrip().startswith(("{", "[", "```")))


def factual_fallback(agent_id: str, status: str, run: Run | None = None) -> str:
    """Report observed results when a role's reply model is unavailable."""
    if run is not None:
        effective = effective_steps(run.steps)
        if (any(step_kind(step) == "validation" for step in effective)
                and all(step_kind(step) in {"query", "validation"} for step in effective)
                and any(step.get("tool") in {"list_training", "propose_training"} for step in effective)):
            return "这次教导还没有设置成功，没有生成可确认的新草案，也没有新增或修改教导。"
    if status in UNCERTAIN:
        if run is not None and any((step.get("result") or {}).get("configuration_type") == "memory"
                and (step.get("result") or {}).get("result") in UNCERTAIN for step in effective_steps(run.steps)):
            return "长期记忆保存结果尚未确认。"
        return "请求已提交，实际完成尚未确认。"
    if run is None or not run.steps:
        return "对话回复暂时不可用，请稍后再试。"
    results = [(step, step.get("result") or {}) for step in effective_steps(run.steps)]
    failed = [result for _, result in results if result.get("result") not in SUCCESS]
    completed = [step for step, result in results
                 if step_kind(step) == "action" and result.get("result") in SUCCESS]
    if failed:
        reason = failed[-1].get("message") or failed[-1].get("error") or failed[-1].get("reason")
        prefix = "部分操作已有成功回执，其余未完成。" if completed else "本次请求未完成。"
        return prefix + (f"执行反馈：{public_reply_text(reason[:160], diagnostic=True)}" if isinstance(reason, str) and reason else "")
    if status == "error" and results and all(step_kind(step) == "query" for step, _ in results):
        # These are fixed runtime diagnoses, never provider prose or model
        # claims. Keep the actual failure when summarizing a successful query.
        diagnosis = run.response if run.response in {
            "工具调用格式无效，未执行新动作。", "模型返回空内容，未执行新动作。",
            "模型回复格式无效，未执行新动作。", "模型回复未完整生成，未执行新动作。",
            "暂时无法可靠理解下一步；已执行的动作不会重发。",
            "模型服务响应超时，本轮未生成新的操作。",
        } else "后续处理未完成。"
        if any(step.get("tool") == "list_training" for step, _ in results):
            return "已读取教导配置，但" + diagnosis + "本次没有生成新草案，也没有保存修改。"
        return "查询已返回，但" + diagnosis + "本次未执行新的操作。"
    kinds = {step_kind(step) for step, result in results if result.get("result") in SUCCESS}
    if "training_proposal" in kinds:
        proposals = [result for step, result in results if step_kind(step) == "training_proposal"]
        latest = proposals[-1]
        if latest.get("confirmed") or latest.get("status") == "confirmed":
            return "教导已确认保存；加载和实际执行以各自回执为准。"
        if latest.get("status") in {"blocked", "expired", "cancelled", "superseded"}:
            return "教导草案当前不可确认，本次未确认保存；动作结果以各自回执为准。"
        return "教导草案已生成，请核对后确认；本次尚未确认保存，草案不代表动作已完成。"
    if "activity" in kinds:
        return "活动状态已更新。"
    if "message" in kinds:
        return "消息已发出；对方的处理结果以实际反馈为准。"
    memory_steps = [(step, result) for step, result in results
                    if result.get("configuration_type") == "memory" and result.get("result") in SUCCESS]
    if kinds == {"configuration"} and memory_steps and len(memory_steps) == len(results):
        return ("已撤回这条长期记忆。" if memory_steps[-1][0].get("tool") == "forget_fact"
                else "已保存长期记忆。")
    if "configuration" in kinds:
        return "配置已保存。"
    if completed:
        return "操作已有成功回执；角色回复暂时不可用。"
    return "查询已有回执；角色回复暂时不可用。"


def reply_facts(run: Run) -> dict:
    """Give each role the same observations without prescribing its voice."""
    return {"goal": run.goal, "status": run.status,
             "outcomes": outcome_summary(run.steps),
             **({"initial_context": run.initial_context} if getattr(run, "initial_context", {}) else {}),
             "steps": [{"tool": step.get("tool"), "params": step.get("params"),
                        "kind": step_kind(step), "effectful": step.get("effectful"),
                        "result": step.get("result") or {"result": "unknown"}}
                       for step in run.steps],
             "decision_draft": run.decision_draft, "question": run.question,
             "runtime_note": run.response}
