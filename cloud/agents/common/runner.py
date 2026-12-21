"""One sequential LangGraph tool cycle shared by steward, lamp, and Go2.

The graph validates and executes tool calls in response order, checkpointing
each receipt before continuing. Physical tools never run concurrently.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import threading
import time
import uuid
from copy import deepcopy
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field
from typing import Annotated, Any, Callable, Literal, TypedDict

from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, SystemMessage, messages_to_dict
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import REMOVE_ALL_MESSAGES, add_messages
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.effects import FileEffectLedger, use_effect
from cloud.agents.common.emotions import EmotionModel, EMOTION_INSTRUCTIONS
from cloud.agents.common.conversation import completed_dialogue, new_run_messages, trim_dialogue, with_dialogue
from cloud.agents.common.messages import progressive_tool_messages, context_message
from cloud.agents.common.context_disclosure import (
    READ_CONTEXT_TOOL, ReadRunContext, read_run_context,
)
from cloud.agents.common.outcomes import completed_status, outcome_summary
from cloud.agents.common.tool_results import SUCCESS, UNCERTAIN, prior_tool_step, task_result
from cloud.observability import emit_agent_event

@dataclass
class GraphRun:
    run_id: str
    session_id: str
    goal: str
    deadline: float
    steps: list[dict] = field(default_factory=list)
    status: str = "executing"
    response: str = ""
    question: str = ""
    trace_id: str = ""
    parent_run_id: str = ""
    agent_id: str = ""
    origin_kind: str = ""
    goal_revision: int = 0
    reply_source: str = "runtime"
    reply_ready: bool = True
    decision_draft: str = ""
    reply_event_id: str = ""
    attempt: int = 0
    supplement: str = ""
    initial_context: dict = field(default_factory=dict)
    decision_space: dict = field(default_factory=dict)
    emotion: str = "neutral"
    emotion_step_id: str = ""
    model_turn: int = 0
    dialogue_history: list[dict] = field(default_factory=list)


class _State(TypedDict):
    run: dict
    decision: dict
    turns: int
    effects: int
    pending_calls: list[dict]
    tool_format_repairs: int
    messages: Annotated[list[AnyMessage], add_messages]


class DialogueResponse(EmotionModel):
    """A conversational decision; human input is handled by the Graph itself."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["final", "question"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AskUser(BaseModel):
    """缺少完成任务所必需的信息时，单独提出一个具体问题，暂停等待用户回答。"""

    model_config = ConfigDict(extra="forbid", title="ask_user")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _schema(name: str, declaration: Any) -> dict:
    schema = deepcopy(convert_to_openai_tool(declaration))
    schema["function"]["name"] = name
    properties = schema["function"]["parameters"].setdefault("properties", {})
    properties.setdefault("decision_reason", {"type": "string", "maxLength": 400,
        "description": "可选的简短公开选择说明，依据本次实际事实；不写私有推理。"})
    properties.setdefault("evidence_refs", {"type": "array", "maxItems": 8, "items": {"type": "string"},
        "description": "可选引用本轮 decision_evidence 的 ref；不能自行编造观察。"})
    properties["final"] = {
        "type": "boolean",
        "description": "成功后是否结束本次任务。单个动作或整批最后一步默认 true；"
                       "明确还需观察结果并继续其他步骤时填写 false。此字段不传给设备。",
    }
    return schema


async def _await(value):
    return await value if inspect.isawaitable(value) else value


def _model_response_details(response) -> dict:
    """Keep completion diagnostics, never provider reasoning or extra fields."""
    metadata = getattr(response, "response_metadata", None) or {}
    usage = getattr(response, "usage_metadata", None) or {}
    counts = {key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")
              if type(usage.get(key)) is int}
    reasoning = (usage.get("output_token_details") or {}).get("reasoning")
    if type(reasoning) is int:
        counts["reasoning_tokens"] = reasoning
    return {"finish_reason": metadata.get("finish_reason"), "usage": counts or None}


def _invalid_tool_details(response, tool_names) -> list[dict]:
    """Diagnose LangChain's rejected calls without logging their raw payloads.

    Parser errors can quote the complete arguments, and provider metadata can
    include private reasoning. Keep only declared names and JSON error offsets;
    LangChain remains the only parser whose output may reach execution.
    """
    diagnostics = []
    for call in (getattr(response, "invalid_tool_calls", None) or [])[:16]:
        item = {"tool": call.get("name") if call.get("name") in tool_names else "undeclared"}
        arguments = call.get("args")
        item["arguments_type"] = type(arguments).__name__
        if isinstance(arguments, str):
            item["arguments_chars"] = len(arguments)
            try:
                json.loads(arguments)
            except json.JSONDecodeError as exc:
                item.update(parser_error=exc.msg, line=exc.lineno,
                            column=exc.colno, position=exc.pos)
            except (ValueError, RecursionError) as exc:
                item["parser_error"] = type(exc).__name__
        diagnostics.append(item)
    return diagnostics


async def invoke_blocking(callback, *args, **kwargs):
    """Run a synchronous adapter without blocking the graph or losing trace context."""
    outcome: Future = Future()
    context = contextvars.copy_context()

    def run():
        try:
            outcome.set_result(context.run(callback, *args, **kwargs))
        except BaseException as exc:
            outcome.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    while not outcome.done():
        await asyncio.sleep(0.05)
    return outcome.result()


async def _invoke(callback, *args):
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    return await _await(await invoke_blocking(callback, *args))


async def run_role_graph(
    run: GraphRun,
    *,
    model: Any,
    tool_schemas: dict[str, Any],
    build_messages: Callable[[GraphRun], Any],
    execute: Callable[[str, dict, str], Any],
    record: Callable[[GraphRun, dict | None], None] | None = None,
    on_step: Callable[[dict], None] | None = None,
    on_progress: Callable[[str, dict | None], None] | None = None,
    effectful: Callable[[str], bool] = lambda _name: True,
    max_turns: int | None = 12,
    max_effects: int | None = 6,
    recursion_limit: int = 25,
    checkpointer: FileCheckpointSaver | None = None,
    effect_ledger: FileEffectLedger | None = None,
    reconcile_effect: Callable[[str, dict, str], Any] | None = None,
    resume_tool: Callable[[GraphRun, dict, str, bool], Any] | None = None,
    finalize: Callable[[GraphRun], Any] | None = None,
    prepare_emotion: Callable[[GraphRun], Any] | None = None,
    resume: bool = False,
    resume_value: str | None = None,
    initial_tool: tuple[str, dict] | None = None,
    terminal_tools: frozenset[str] = frozenset(),
    once_per_run_tools: frozenset[str] = frozenset(),
) -> GraphRun:
    """Run a role's model and domain executor through a durable StateGraph.

    `build_messages` reads current personality and device state each turn.
    `execute` alone owns authorization and actual device receipts. The native
    AIMessage tool call ID is the stable task/step ID for resume reconciliation.
    `once_per_run_tools` declares effects with one business identity per run.
    Their committed steps are reused across new model call IDs; queries and
    repeatable actions must not be declared here.
    """
    if not run.agent_id:
        raise ValueError("GraphRun.agent_id is required")
    if READ_CONTEXT_TOOL in tool_schemas:
        raise ValueError("read_run_context is reserved for the shared Graph")
    # The existing catalog query is also the discovery step for the full
    # authoring schema. Disclosure affects model input only, never permissions.
    defer_proposal = {"list_training", "propose_training"} <= tool_schemas.keys()
    tools = [_schema(name, value) for name, value in tool_schemas.items()
             if not (defer_proposal and name == "propose_training")]
    tool_schemas = {**tool_schemas, READ_CONTEXT_TOOL: ReadRunContext}
    context_schema = _schema(READ_CONTEXT_TOOL, ReadRunContext)

    def is_effectful(name):
        return name != READ_CONTEXT_TOOL and effectful(name)

    if not once_per_run_tools <= tool_schemas.keys() or any(
            not is_effectful(name) for name in once_per_run_tools):
        raise ValueError("once_per_run_tools must name declared effectful tools")
    # Forced JSON can replace ordinary text with spaces on compatible APIs.
    # Clarification is a Graph control signal, never a business action.
    if "ask_user" in tool_schemas:
        raise ValueError("ask_user is reserved for the shared Graph")
    question_tool = convert_to_openai_tool(AskUser) if run.origin_kind == "user_delegated" else None

    def bind_model(available_tools):
        if question_tool:
            available_tools = [*available_tools, question_tool]
        return model.bind_tools(available_tools, parallel_tool_calls=False) if available_tools else model

    response_policy = SystemMessage(content=(
        "通过原生 tool calling 调用业务工具；调用时不输出面向用户的文字。"
        "可在同次调用的 decision_reason 给出简短公开说明，并以 evidence_refs 引用本轮真实证据。"
        "没有必要说明时省略；不输出私有推理，不为闲聊解释思考过程。"
        "同轮返回的多个调用会严格按返回顺序串行执行，每步确认成功后才执行下一步。"
        "仅在各步参数都已明确时一次返回多个调用；若后续参数或是否执行取决于前一步结果，"
        "先只调用前一步，观察真实结果后再决定下一步。不重复成功的动作。"
        "工具参数 final 声明成功后是否结束本次任务；单个动作或整批最后一个动作默认结束。"
        "还需根据结果继续原目标时，当前调用必须明确 final=false；查询默认继续。"
        "工具结果 final=true 后运行直接结束，不再规划或执行后续调用。"
        "accepted 与 ok 都按动作成功处理，不为等待另一种成功回执重复执行。"
        + ("缺少必要信息时只调用 ask_user，运行图会暂停等待回答。已有信息足够时不要反复确认。"
           if question_tool else "")
        + '无需工具或目标完成时直接用自然语言回答；若要附带情绪可返回 {"kind":"final","text":"回答","emotion":"happy"}。'
        "闲聊、反问或可选建议不属于必须等待回答的追问。" + EMOTION_INSTRUCTIONS
    ))
    saver = checkpointer or FileCheckpointSaver()
    ledger = effect_ledger or FileEffectLedger()
    # Root graphs persist in LangGraph's default namespace. The run ID stays in
    # Graph state and in the API route index; it is not a checkpoint namespace.
    config = {"configurable": {"thread_id": thread_id_for(run.agent_id, run.session_id)},
              "recursion_limit": recursion_limit}
    thread_id = config["configurable"]["thread_id"]
    from cloud.space.user_goals import get_goal_registry, run_for_goal
    def check_goal():
        get_goal_registry().check(run.goal_revision)

    def emit(event: str, **fields: object) -> None:
        emit_agent_event(event, trace_id=run.trace_id or run.run_id,
                         run_id=run.run_id, parent_run_id=run.parent_run_id or None,
                         agent_id=run.agent_id, session_id=run.session_id, **fields)

    def sync_outer(current: GraphRun) -> None:
        """Keep legacy event and journal callbacks in sync with graph state."""
        run.__dict__.update(asdict(current))

    def delegated_question(current, step, remaining):
        receipt = step.get("result") or {}
        question = receipt.get("question")
        if (resume_tool is None or receipt.get("result") != "needs_clarification"
                or not isinstance(question, str) or not question.strip()):
            return None
        index = len(step.get("clarification_receipts", []))
        current.initial_context["delegated_clarification"] = {"step_id": step["step_id"]}
        current.status, current.response, current.question = "executing", "", ""
        current.reply_source = "tool_receipt"
        key = f"{current.run_id}:clarification:question:tool:{step['step_id']}:{index}"
        return {"run": asdict(current), "pending_calls": remaining,
                "decision": {"kind": "ask", "question": question,
                             "delegated_step_id": step["step_id"], "question_key": key},
                "messages": [HumanMessage(content=current.goal, id=f"{current.run_id}:user"),
                             AIMessage(content=question, id=key)]}

    async def model_node(state: _State) -> dict:
        check_goal()
        current = GraphRun(**state["run"])
        turns = state["turns"] + 1
        current.model_turn = turns
        sync_outer(current)
        emit("graph.node", node="model", phase="entered", turn=turns)
        if time.time() >= current.deadline:
            current.status, current.response = "timeout", "任务已到期；未确认的动作不会自动重发。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        if max_turns is not None and turns > max_turns:
            current.status, current.response = "blocked", "模型轮次已达上限；其余步骤未执行。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        if on_progress:
            on_progress("considering" if current.steps else "planning", None)
        messages = await _await(build_messages(current))
        history = trim_dialogue(state.get("messages", []), include_pending=True)
        active = [message for message in history
                  if (message.id or "").startswith(current.run_id + ":")]
        messages = with_dialogue(messages, history, current.run_id)
        outcomes = outcome_summary(current.steps)
        if outcomes["recovered_attempts"]:
            messages.append(context_message({"outcomes": outcomes}))
        used = {name for name in once_per_run_tools if prior_tool_step(current.steps, name)}
        # A malformed batch ran no tools. Its correction still needs the
        # previous execution's receipts, including complete catalog details.
        repairing = state.get("decision", {}).get("tool_format_error")
        replay, disclosed = progressive_tool_messages(
            (step for step in current.steps if step.get("dispatch_status") == "observed"),
            execution_turn=None if repairing else turns - 1)
        messages.extend(replay)
        available_tools = [tool for tool in tools if tool["function"]["name"] not in used]
        if disclosed:
            available_tools.append(context_schema)
        if defer_proposal and "propose_training" not in used and (repairing or any(
                step.get("tool") == "list_training" and step.get("dispatch_status") == "observed"
                and (step.get("result") or {}).get("result") == "ok"
                for step in current.steps)):
            from cloud.agents.common.training.context import DECISION_GUIDANCE
            available_tools.append(_schema("propose_training", tool_schemas["propose_training"]))
            messages.insert(0, SystemMessage(content=DECISION_GUIDANCE))
        planner = bind_model(available_tools)
        if used:
            messages.append(context_message({"unavailable_tools": sorted(used),
                "reason": "本次运行已执行过这些一次性操作；沿用原回执，不重复执行。"}))
        if repairing:
            messages.append(SystemMessage(content=(
                "上一轮 propose_training 的原生工具参数不是合法 JSON，整批调用均未执行。"
                "请根据原始用户目标、已查询的完整定义和工具 schema 重新生成一次完整草案调用。"
                "保留全部事件、条件、智能偏好、动作与确切版本，不重复已成功的操作。"
                "只修正格式，不把草案改成发言，不声称已保存或执行。错误位置："
                + json.dumps(repairing, ensure_ascii=False))))
        messages.insert(0, response_policy)
        emit("model.request", turn=turns, input=messages)
        started = time.monotonic()
        try:
            response = await asyncio.wait_for(planner.ainvoke(messages),
                                              timeout=max(0.1, current.deadline - time.time()))
        except Exception as exc:
            emit("model.error", turn=turns, error=type(exc).__name__, message=str(exc),
                 cause=type(exc.__cause__).__name__ if exc.__cause__ else None,
                 cause_message=str(exc.__cause__) if exc.__cause__ else None)
            from openai import APITimeoutError
            current.status = "error"
            current.response = ("模型服务响应超时，本轮未生成新的操作。"
                if isinstance(exc, (TimeoutError, APITimeoutError)) else
                "暂时无法可靠理解下一步；已执行的动作不会重发。")
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        check_goal()
        calls = getattr(response, "tool_calls", None) or []
        content = getattr(response, "content", "")
        details = _model_response_details(response)
        emit("model.response", turn=turns, output={"content": content, "tool_calls": calls},
             **details,
             duration_ms=round((time.monotonic() - started) * 1000))
        if (not calls and not getattr(response, 'invalid_tool_calls', None)
                and (not isinstance(content, str) or not content.strip())
                and details["finish_reason"] != "length"
                and time.time() < current.deadline - 1):
            emit("model.empty_retry", turn=turns)
            started = time.monotonic()
            try:
                retry_messages = messages + [SystemMessage(
                    content="上一轮没有返回内容或工具调用。请依据已有结果回答；"
                            "目标尚未完成时才调用必要工具，不重复已成功的动作。"
                )]
                response = await asyncio.wait_for(planner.ainvoke(retry_messages),
                    timeout=max(0.1, current.deadline - time.time()))
            except Exception as exc:
                emit("model.error", turn=turns, error=type(exc).__name__, message=str(exc))
            else:
                check_goal()
                calls = getattr(response, "tool_calls", None) or []
                content = getattr(response, "content", "")
                details = _model_response_details(response)
                emit("model.response", turn=turns, retry=True,
                     output={"content": content, "tool_calls": calls},
                     **details,
                     duration_ms=round((time.monotonic() - started) * 1000))
        if details["finish_reason"] == "length":
            # Even a parseable first call can be part of an incomplete batch.
            # Do not execute it or retry with the same exhausted budget.
            emit("model.error", turn=turns, error="ModelOutputTruncated", **details,
                 message="模型输出额度已用尽，未执行本轮工具调用。")
            current.status, current.response = "error", "模型回复未完整生成，未执行新动作。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        if getattr(response, "invalid_tool_calls", None):
            diagnostics = _invalid_tool_details(response, tool_schemas)
            emit("model.error", turn=turns, error="ModelInvalidToolCalls", **details,
                 invalid_tool_calls=diagnostics,
                 message="模型返回的工具调用参数无法解析，未执行本轮工具调用。")
            # A proposal has no physical effect and this entire batch was never
            # dispatched. Let the original Graph request one fresh native call;
            # never repair JSON ourselves or retry a physical/mixed batch.
            if ("propose_training" in tool_schemas and "propose_training" not in used
                    and all(call.get("name") == "propose_training" for call in
                            [*calls, *response.invalid_tool_calls])
                    and state.get("tool_format_repairs", 0) == 0
                    and time.time() < current.deadline - 1):
                emit("model.tool_format_retry", turn=turns, tool="propose_training")
                return {"run": asdict(current), "turns": turns, "pending_calls": [],
                        "tool_format_repairs": 1,
                        "decision": {"kind": "model", "tool_format_error": diagnostics}}
            current.status, current.response = "error", "工具调用格式无效，未执行新动作。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        asking = any(call["name"] == "ask_user" for call in calls)
        if asking and (not question_tool or len(calls) != 1):
            current.status, current.response = "error", "追问无法与动作一起执行，未执行新动作。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        if asking or not calls:
            if not asking and (not isinstance(content, str) or not content.strip()):
                current.status, current.response = "error", "模型返回空内容，未执行新动作。"
            else:
                try:
                    if asking:
                        question = AskUser.model_validate(calls[0]["args"])
                        dialogue = DialogueResponse(kind="question", text=question.text)
                    elif content.lstrip().startswith(("{", "[", "```")):
                        # Validate the complete envelope. Partial JSON must never pause a run.
                        dialogue = DialogueResponse.model_validate_json(content)
                    else:
                        dialogue = DialogueResponse(kind="final", text=content)
                except ValidationError:
                    emit("model.error", turn=turns, error="InvalidDialogueResponse")
                    current.status, current.response = "error", "模型回复格式无效，未执行新动作。"
                    return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
                current.emotion = dialogue.emotion
                if dialogue.kind == "question":
                    current.reply_source = "decision_model"
                    transcript = list(state.get("messages", []))
                    if not active:
                        transcript.append(HumanMessage(content=current.goal,
                                                       id=f"{current.run_id}:user"))
                        # Compatibility for a run paused before clarification
                        # exchanges were added to the messages channel.
                        if current.supplement:
                            transcript.append(HumanMessage(content=current.supplement,
                                id=f"{current.run_id}:clarification:legacy"))
                    transcript.append(AIMessage(content=dialogue.text,
                        id=f"{current.run_id}:clarification:question:{turns}"))
                    return {"run": asdict(current),
                            "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES),
                                         *trim_dialogue(transcript)],
                            "decision": {"kind": "ask", "question": dialogue.text[:500]}, "turns": turns}
                current.status = completed_status(current.steps)
                current.decision_draft = dialogue.text
                current.response = dialogue.text
                current.reply_source = "decision_model"
                emit("reply.draft", turn=turns, reply=current.decision_draft)
                # Only a current conversational decision may select a saved
                # expression. Closing replies and replayed events never act.
                if (prepare_emotion is not None and "apply_training" in tool_schemas
                        and current.status == "ok" and current.emotion != "neutral"
                        and not current.emotion_step_id):
                    try:
                        expression = await asyncio.wait_for(
                            _invoke(prepare_emotion, current),
                            timeout=max(0.1, current.deadline - time.time()))
                    except Exception as exc:
                        emit("emotion.skipped", reason="training_unavailable",
                             error=type(exc).__name__)
                    else:
                        if expression is not None:
                            current.emotion_step_id = current.run_id + ":emotion"
                            current.status = "executing"
                            return {"run": asdict(current), "turns": turns,
                                    "decision": {"kind": "tool"}, "pending_calls": [{
                                        "name": "apply_training", "args": expression,
                                        "id": current.emotion_step_id}]}
            return {"run": asdict(current), "decision": {"kind": "finish"}, "turns": turns}
        # Persist native call IDs before dispatch, including IDs omitted by a
        # compatible provider. Each tool node consumes exactly one queued call.
        pending = [{**call, "id": call.get("id") or uuid.uuid4().hex}
                   if isinstance(call, dict) else call for call in calls]
        return {"run": asdict(current), "decision": {"kind": "tool"},
                "pending_calls": pending, "turns": turns}

    async def model_route(state: _State) -> str:
        return state["decision"]["kind"]

    async def tool_node(state: _State) -> dict:
        check_goal()
        current = GraphRun(**state["run"])
        pending = state.get("pending_calls") or []
        # Existing checkpoints may still contain a single prepared decision.
        if not pending:
            decision = state["decision"]
            pending = [{"name": decision["name"], "args": decision["params"],
                        "id": decision["step_id"]}]
        call, remaining = pending[0], pending[1:]
        expression = (bool(current.emotion_step_id) and isinstance(call, dict)
                      and call.get("id") == current.emotion_step_id)

        def stop(status: str, text: str) -> dict:
            current.status, current.response = status, text
            if expression:
                current.decision_draft = ""
            return {"run": asdict(current), "decision": {"kind": "finish"},
                    "pending_calls": []}

        if time.time() >= current.deadline:
            return stop("timeout", "任务已到期；其余步骤未执行，未确认的动作不会自动重发。")
        if not isinstance(call, dict) or not isinstance(call.get("name"), str) or not isinstance(call.get("args"), dict):
            return stop("error", "工具调用格式无效，未执行新动作。")
        name = call["name"]
        if name not in tool_schemas:
            return stop("rejected", "模型请求了未授权工具，未执行新动作。")
        declaration = tool_schemas[name]
        args = dict(call["args"])
        final = args.pop("final", not remaining and is_effectful(name))
        if type(final) is not bool:
            return stop("rejected", "任务终结标记必须为布尔值，未执行新动作。")
        # Display metadata never changes the business effect fingerprint. Existing
        # schema-owned evidence remains available to mandatory game validation.
        reason, refs = args.get("decision_reason"), args.get("evidence_refs")
        own_fields = (declaration.model_fields if inspect.isclass(declaration)
                      and issubclass(declaration, BaseModel) else
                      (declaration.get("function", declaration).get("parameters", {}).get("properties", {})
                       if isinstance(declaration, dict) else {}))
        for field_name in ("decision_reason", "evidence_refs"):
            if field_name not in own_fields:
                args.pop(field_name, None)
        basis = None
        if reason is not None or refs is not None:
            from cloud.agents.common.progress_facts import resolve_public_decision
            try:
                basis = resolve_public_decision(current.decision_space, reason, refs)
            except (ValueError, TypeError):
                emit("decision.explanation_discarded", tool=name, reason="invalid_public_metadata")
                # Mandatory fields are validated by their original business
                # executor; optional malformed display metadata is discarded.
                for field_name in ("decision_reason", "evidence_refs"):
                    field = own_fields.get(field_name)
                    if field_name in args and (field is None or
                            hasattr(field, "is_required") and not field.is_required()):
                        # Game invitation evidence remains a business precondition.
                        if name != "send_message" or args.get("interaction_kind") != "game_invite":
                            args.pop(field_name, None)
        if inspect.isclass(declaration) and issubclass(declaration, BaseModel):
            try:
                args = declaration.model_validate(args).model_dump(exclude_none=True)
            except ValidationError as exc:
                if expression:
                    # The server prepared this exact saved reference. A model
                    # repair must not substitute another behavior or version.
                    return stop("rejected", "表达动作参数无效，未执行新动作。")
                # This call never reached an executor or reserved an effect.
                # Feed the schema error back through the original Graph so the
                # model can repair it without repeating any completed action.
                result = {"result": "rejected", "error": "tool_arguments_invalid",
                          "result_kind": "validation", "execution_phase": "validation",
                          "dispatched": False, "final": False,
                          "message": "工具参数未通过校验，本次调用未执行。保留原目标和全部条件，按字段错误修正；不要重复已成功的动作。",
                          "validation_errors": exc.errors(include_input=False, include_url=False,
                                                          include_context=False)}
                step = {"step_id": call["id"], "tool_call_id": call["id"], "tool": name,
                        "params": args, "effectful": is_effectful(name), "final": final,
                        "dispatch_status": "observed", "result": result,
                        "model_turn": current.model_turn, "ts": time.time()}
                current.steps.append(step)
                current.status, current.response = "executing", ""
                sync_outer(current)
                if record:
                    record(current, step)
                emit("tool.validation_failed", step_id=call["id"], tool=name,
                     status="rejected", result=result)
                return {"run": asdict(current), "decision": {"kind": "model"},
                        "pending_calls": []}
        execute_params = args
        params = {key: value for key, value in args.items()
                  if key not in {"decision_reason", "evidence_refs"}}
        reconciling_step = None
        previous = prior_tool_step(current.steps, name) if name in once_per_run_tools else None
        if (previous is not None and previous.get("step_id") == call["id"]
                and (previous.get("result") or {}).get("result") not in SUCCESS
                and params == previous.get("params", {})
                and ledger.read(current.agent_id, thread_id, current.run_id, call["id"]) is not None):
            # Reconcile the original reservation below. Missing ledger state
            # cannot authorize another dispatch of an uncertain effect.
            reconciling_step = previous
            previous = None
        if previous is not None:
            receipt = previous.get("result") or {"result": "unknown"}
            # Unknown effects are never retried under a fresh call ID, even
            # when the model changes arguments. Preserve their original state.
            if receipt.get("result") not in SUCCESS:
                return stop(receipt.get("result", "unknown"), "原操作的结果尚未确认；未重复执行。")
            if params != previous.get("params", {}):
                return stop("rejected", "本次运行的一次性操作已完成，不能更换参数再次执行。")
            emit("effect.reused", tool=name, tool_call_id=call["id"],
                 step_id=previous.get("step_id"), status="observed", result=receipt)
            # Reusing a receipt is not another action, failure or UI step. A
            # queued new operation may continue; a repeat-only turn closes.
            if remaining and not final and name not in terminal_tools and not receipt.get("final"):
                return {"run": asdict(current), "decision": {"kind": "tool"},
                        "pending_calls": remaining}
            return stop(completed_status(current.steps), receipt.get("message") or "已沿用原操作结果。")
        if is_effectful(name) and max_effects is not None and state["effects"] >= max_effects:
            return stop("blocked", "任务动作次数已达上限；其余步骤未执行。")
        step_id = call["id"]
        resumed_step = next((row for row in current.steps
                             if row.get("step_id") == step_id and row.get("clarification_receipts")), None)
        if resumed_step is not None:
            if resumed_step.get("params", {}) != params or resumed_step.get("tool") != name:
                return stop("rejected", "原任务标识不能用于另一项操作。")
            receipt = resumed_step.get("result") or {}
            if receipt.get("result") in SUCCESS:
                if remaining and not final:
                    return {"run": asdict(current), "decision": {"kind": "tool"},
                            "pending_calls": remaining}
                return stop(completed_status(current.steps), receipt.get("message") or "已沿用原任务结果。")
            return stop(receipt.get("result", "unknown"), "原任务结果已保留，未重复执行。")
        emit("graph.node", node="tool", phase="entered", step_id=step_id, tool=name)
        is_effect = is_effectful(name)
        step = {"step_id": step_id, "tool_call_id": step_id, "tool": name,
                "params": params, "effectful": is_effect, "final": final,
                "dispatch_status": "pending", "result": None,
                "model_turn": current.model_turn,
                "sequence": current.model_turn * 1000 + (len(current.steps) + 1) * 10,
                "ts": time.time()}
        if basis:
            step["decision_basis"] = basis
        if reconciling_step is not None:
            reconciling_step.update(step)
            step = reconciling_step
        else:
            current.steps.append(step)
        sync_outer(current)
        if record:
            record(current, step)
        if on_progress:
            on_progress("decision", step)
            on_progress("dispatching", step)
        emit("tool.dispatch", step_id=step_id, tool_call_id=step_id, tool=name, params=params,
             dispatch_status="pending", effectful=is_effect)
        started = time.monotonic()
        try:
            check_goal()
            if is_effect:
                reservation = ledger.reserve(current.agent_id, thread_id, current.run_id,
                                             step_id, name, params)
                emit("effect.reserved" if reservation["reservation"] == "new" else "effect.reused",
                     step_id=step_id, tool=name, status=reservation["status"])
                if reservation["reservation"] == "existing":
                    result = reservation.get("result")
                    if result is None and reconcile_effect is not None:
                        result = await _invoke(reconcile_effect, name, params, step_id)
                    if result is None:
                        result = {"result": "unknown", "error": "prior_dispatch_unconfirmed"}
                else:
                    with use_effect(ledger, (current.agent_id, thread_id, current.run_id, step_id)):
                        result = await asyncio.wait_for(_invoke(execute, name, execute_params, step_id),
                                                        timeout=max(0.1, current.deadline - time.time()))
                if isinstance(result, dict) and result.get("result") not in {
                    "unknown", "timeout", "executing"
                }:
                    ledger.mark_result(current.agent_id, thread_id,
                                       current.run_id, step_id, result)
            else:
                if name == READ_CONTEXT_TOOL:
                    result = read_run_context(current.steps, execute_params)
                else:
                    result = await asyncio.wait_for(_invoke(execute, name, execute_params, step_id),
                                                    timeout=max(0.1, current.deadline - time.time()))
        except asyncio.TimeoutError:
            result = {"result": "timeout", "error": "run_deadline_exceeded"}
        except asyncio.CancelledError:
            observed = (ledger.read(current.agent_id, thread_id, current.run_id, step_id)
                        if is_effect else None)
            receipt = observed.get("result") if observed else None
            step.update(dispatch_status="observed" if receipt else "unknown",
                        result=receipt or {"result": "unknown", "error": "execution_cancelled"})
            sync_outer(current)
            if record:
                record(current, step)
            raise
        except Exception as exc:
            result = {"result": "unknown" if is_effect else "error",
                      "error": type(exc).__name__}
        result = task_result(result, final=final)
        if name in terminal_tools or expression:
            result["final"] = True
        if expression and result["result"] != "ok":
            # A pre-action conversational draft cannot describe an unconfirmed
            # expression. Finish with receipt-grounded speech, never replan.
            current.decision_draft = ""
        step.update(dispatch_status="observed", result=result)
        sync_outer(current)
        if record:
            record(current, step)
        if on_step:
            on_step(step)
        if on_progress:
            on_progress("observed", step)
        emit("tool.result", step_id=step_id, tool=name, status=result["result"], result=result,
             duration_ms=round((time.monotonic() - started) * 1000))
        check_goal()
        paused = delegated_question(current, step, remaining)
        if paused is not None:
            paused["effects"] = state["effects"] + int(is_effect)
            return paused
        if result["result"] in UNCERTAIN:
            current.status, current.response = result["result"], "请求已发送，但实际完成情况尚未确认；后续步骤已暂停。"
        elif result["result"] == "cancelled":
            current.status, current.response = "cancelled", "任务已取消；后续步骤未执行。"
        elif result["final"]:
            current.status = (completed_status(current.steps) if result["result"] == "ok"
                              else result["result"])
            current.response = result.get("message") or result.get("reason") or result.get("error") or result["result"]
        if result["final"] or result["result"] in UNCERTAIN:
            route = "finish"
        elif result["result"] == "ok" and remaining:
            route = "tool"
        else:
            # Failed calls invalidate the rest of this model response. Let the
            # existing model node observe the receipt and decide how to proceed.
            route = "model"
        return {"run": asdict(current), "effects": state["effects"] + int(is_effect),
                "decision": {"kind": route},
                "pending_calls": remaining if route == "tool" else []}

    async def tool_route(state: _State) -> str:
        return state["decision"]["kind"]

    async def resume_tool_node(state: _State) -> dict:
        """Resume a paused delegated run, never dispatch its original action again."""
        check_goal()
        current = GraphRun(**state["run"])
        binding = state["decision"]
        step = next((row for row in current.steps if row["step_id"] == binding["step_id"]), None)
        if step is None or resume_tool is None:
            current.status, current.response = "rejected", "原任务无法恢复；未执行新动作。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "pending_calls": []}
        if current.deadline <= time.time():
            current.status, current.response = "timeout", "原任务已到期，未恢复动作。"
            return {"run": asdict(current), "decision": {"kind": "finish"}, "pending_calls": []}
        answer = binding["answer"]
        attempt_id = binding["resume_id"]
        old = deepcopy(step.get("result") or {})
        sync_outer(current)
        try:
            reservation = ledger.reserve(current.agent_id, thread_id, current.run_id,
                attempt_id, "resume_delegated_task", {"step_id": step["step_id"],
                    "clarification_id": old.get("clarification_id"), "answer": answer})
            result = reservation.get("result")
            if result is None:
                result = await asyncio.wait_for(_invoke(resume_tool, current, deepcopy(step), answer,
                    reservation["reservation"] == "existing"),
                    timeout=max(0.1, current.deadline - time.time()))
            if isinstance(result, dict) and result.get("result") not in UNCERTAIN:
                ledger.mark_result(current.agent_id, thread_id, current.run_id, attempt_id, result)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            result = {"result": "timeout", "error": "delegated_resume_unconfirmed"}
        except Exception as exc:
            result = {"result": "unknown", "error": type(exc).__name__}
        result = task_result(result, final=step.get("final", True))
        if step.get("effectful"):
            ledger.resolve_clarification(current.agent_id, thread_id, current.run_id, step["step_id"],
                question_id=old.get("clarification_id"), resume_id=attempt_id, result=result)
        step.setdefault("clarification_receipts", []).append({"receipt": old,
            "resume_id": attempt_id, "answer": answer})
        step.update(result=result, dispatch_status="observed")
        sync_outer(current)
        if record:
            record(current, step)
        if on_step:
            on_step(step)
        if on_progress:
            on_progress("observed", step)
        emit("tool.result", step_id=step["step_id"], tool=step["tool"],
             status=result["result"], result=result)
        check_goal()
        remaining = state.get("pending_calls") or []
        paused = delegated_question(current, step, remaining)
        if paused is not None:
            return paused
        current.initial_context.pop("delegated_clarification", None)
        if result["result"] in UNCERTAIN:
            current.status, current.response = result["result"], "原任务的恢复结果尚未确认；后续步骤已暂停。"
            route = "finish"
        elif result.get("final"):
            current.status = completed_status(current.steps) if result["result"] == "ok" else result["result"]
            current.response = result.get("message") or result.get("error") or result["result"]
            route = "finish"
        elif result["result"] == "ok" and remaining:
            route = "tool"
        else:
            route = "model"
        return {"run": asdict(current), "decision": {"kind": route},
                "pending_calls": remaining if route == "tool" else []}

    async def start_route(state: _State) -> str:
        return "tool" if state.get("decision", {}).get("kind") == "tool" else "model"

    async def finalize_node(state: _State) -> dict:
        check_goal()
        current = GraphRun(**state["run"])
        current.dialogue_history = messages_to_dict(
            trim_dialogue(state.get("messages", []), include_pending=True))
        sync_outer(current)
        emit("graph.node", node="finalize", phase="entered", status=current.status)
        if finalize is not None:
            updated = await _await(finalize(current))
            if isinstance(updated, GraphRun):
                current = updated
        check_goal()
        history = completed_dialogue(state.get("messages", []), current)
        return {"run": asdict(current),
                "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *history]}

    async def ask_node(state: _State) -> dict:
        question = state["decision"]["question"]
        answer = interrupt({"question": question, "run_id": state["run"]["run_id"]})
        current = GraphRun(**state["run"])
        current.question = ""
        current.supplement = str(answer)
        current.status = "executing"
        transcript = list(state.get("messages", []))
        if not any((message.id or "").startswith(current.run_id + ":") for message in transcript):
            transcript.extend([
                HumanMessage(content=current.goal, id=f"{current.run_id}:user"),
                AIMessage(content=question,
                          id=f"{current.run_id}:clarification:question:{state['turns']}")])
        answer_key = (state["decision"].get("question_key", "") + ":answer"
                      if state["decision"].get("delegated_step_id") else
                      f"{current.run_id}:clarification:answer:{state['turns']}")
        history = trim_dialogue([*transcript,
            HumanMessage(content=str(answer),
                         id=answer_key)],
            include_pending=True)
        update = {"run": asdict(current),
                  "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *history]}
        if state["decision"].get("delegated_step_id"):
            key = state["decision"]["question_key"]
            update["decision"] = {"kind": "resume_tool", "step_id": state["decision"]["delegated_step_id"],
                                  "answer": str(answer), "resume_id": key + ":resume"}
        else:
            update["decision"] = {"kind": "model"}
        return update

    graph = StateGraph(_State)
    graph.add_node("model", model_node)
    graph.add_node("tool", tool_node)
    graph.add_node("ask", ask_node)
    graph.add_node("resume_tool", resume_tool_node)
    graph.add_node("finalize", finalize_node)
    graph.add_conditional_edges(START, start_route, {"tool": "tool", "model": "model"})
    graph.add_conditional_edges("model", model_route,
                                {"model": "model", "tool": "tool", "ask": "ask", "finish": "finalize"})
    graph.add_conditional_edges("tool", tool_route, {"tool": "tool", "model": "model", "ask": "ask", "finish": "finalize"})
    graph.add_conditional_edges("ask", tool_route, {"model": "model", "resume_tool": "resume_tool"})
    graph.add_conditional_edges("resume_tool", tool_route,
                                {"tool": "tool", "model": "model", "ask": "ask", "finish": "finalize"})
    graph.add_edge("finalize", END)
    compiled = graph.compile(checkpointer=saver)
    emit("run.resumed" if resume else "run.started", goal=run.goal)
    lock = (saver.async_run_lock(thread_id, goal_revision=run.goal_revision)
            if run.goal_revision else saver.async_run_lock(thread_id))
    async with lock:
        try:
            if resume:
                invocation = compiled.ainvoke(
                    Command(resume=resume_value if resume_value is not None else run.supplement),
                    config, durability="sync")
            else:
                first = {}
                if initial_tool is not None:
                    name, params = initial_tool
                    if name not in tool_schemas:
                        raise ValueError("initial_tool_not_allowed")
                    first = {"kind": "tool", "name": name, "params": params,
                             "step_id": f"{run.run_id}:initial"}
                head = saver.get_tuple(config)
                values = head.checkpoint.get("channel_values", {}) if head else {}
                seed = new_run_messages(saver, config, values, run.run_id)
                invocation = compiled.ainvoke({"run": asdict(run), "decision": first,
                    "pending_calls": [], "tool_format_repairs": 0,
                    "messages": seed, "turns": len(run.steps),
                    "effects": sum(bool(s.get("effectful")) for s in run.steps)},
                    config, durability="sync")
            output = await run_for_goal(invocation, run.goal_revision)
        except asyncio.CancelledError:
            superseded = bool(run.goal_revision and not get_goal_registry().is_current(run.goal_revision))
            if not superseded:
                # Device-specific interruption recovery still owns an ordinary
                # external cancellation, including its saved physical receipts.
                raise
            # Keep observed effects and uncertain dispatched steps on their
            # original run. Never convert cancelling a waiter into a device stop.
            run.status, run.response, run.question = "cancelled", "", ""
            run.reply_ready = False
            head = saver.get_tuple(config)
            if head and (head.checkpoint.get("channel_values", {}).get("run") or {}).get("run_id") == run.run_id:
                await compiled.aupdate_state(config, {"run": asdict(run),
                    "pending_calls": [], "decision": {"kind": "finish"}}, as_node="finalize")
            emit("run.finished", status="cancelled", reason="newer_user_goal")
            if record:
                record(run, None)
            return run
    if "__interrupt__" in output:
        run.__dict__.update(output["run"])
        payload = output["__interrupt__"][0].value
        run.status, run.question, run.response = "needs_clarification", payload["question"], payload["question"]
        run.reply_source = ("tool_receipt" if run.initial_context.get("delegated_clarification")
                            else "decision_model")
        emit("run.paused", reason="human_input", question=run.question)
    else:
        updated = GraphRun(**output["run"])
        run.__dict__.update(updated.__dict__)
    if record:
        record(run, None)
    if on_progress:
        on_progress("summarizing", None)
    emit("run.finished", status=run.status, response=run.response)
    return run
