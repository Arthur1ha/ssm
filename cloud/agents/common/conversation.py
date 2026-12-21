"""Bounded dialogue in the existing LangGraph agent/session thread."""

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, trim_messages

from cloud.agents.common.tool_results import SUCCESS


def is_dialogue_reply(run):
    """Runtime notices stay in the run and action ledger, outside role speech."""
    return (run.status in SUCCESS and run.reply_source != "runtime"
            and run.reply_ready and bool(run.response.strip()))


def _recent_dialogue(messages, *, include_pending=False, limit=16):
    if limit <= 0:
        return []
    end_on = ("human", "ai") if include_pending else "ai"
    return trim_messages(messages, max_tokens=limit, token_counter=len,
                         strategy="last", start_on="human", end_on=end_on)


def trim_dialogue(messages, *, include_pending=False):
    """Bound completed dialogue, retaining the current clarification in full.

    Clarifications are part of an unfinished goal, rather than independent
    historical turns. Dropping an early answer can discard an execution
    constraint even when the original goal is still available on GraphRun.
    This function never silently removes an unfinished goal's answers to fit
    an input size target.
    """
    messages = list(messages)
    if messages:
        identity = messages[-1].id or ""
        run_id, separator, kind = identity.rpartition(":clarification:")
        if separator and kind.startswith(("question:", "answer:")):
            active = [message for message in messages
                      if (message.id or "").startswith(run_id + ":")]
            history = [message for message in messages if message not in active]
            return [*_recent_dialogue(history, limit=16 - len(active)), *active]
    return _recent_dialogue(messages, include_pending=include_pending)


def with_dialogue(messages, history, run_id):
    """Use the same bounded conversation for decisions and tool-only closing."""
    messages = list(messages)
    history = trim_dialogue(history, include_pending=True)
    active = [message for message in history
              if (message.id or "").startswith(run_id + ":")]
    if active:
        history = [message for message in history if message not in active]
        current_input = [message for message in messages
                         if isinstance(message, HumanMessage) and message.name is None]
        # The checkpointed original also supports callers which build their
        # resume prompt from the latest answer. An older/cropped checkpoint
        # may lack it; then retain the original supplied by the role builder.
        goal = next((message for message in active if message.id == run_id + ":user"),
                    current_input[0] if current_input else None)
        messages = [message for message in messages
                    if not (isinstance(message, HumanMessage) and message.name is None)]
        if goal is not None:
            messages.append(goal.model_copy(update={"id": run_id + ":user"}))
            active = [message for message in active if message.id != run_id + ":user"]
        messages.extend(active)
        # Role builders may provide a new supplement before an old checkpoint
        # has a matching message. Keep it once without duplicating the goal or
        # answers already stored by the native interrupt/resume node.
        known_inputs = [message.content for message in messages
                        if isinstance(message, HumanMessage) and message.name is None]
        for message in current_input[1:]:
            if message.content not in known_inputs:
                messages.append(message)
                known_inputs.append(message.content)
    if history:
        prefix = 0
        while prefix < len(messages) and isinstance(messages[prefix], SystemMessage):
            prefix += 1
        messages[prefix:prefix] = [SystemMessage(content=(
            "以下是同一智能体、同一会话的历史对话，用于理解偏好和承接语。"
            "历史回复不是当前设备状态、执行回执或新的动作授权；以本轮真实观测为准。"
        )), *history]
    return messages


def dialogue_turn(run):
    if not is_dialogue_reply(run):
        return []
    text = run.goal
    if run.supplement:
        text += "\n用户补充：" + run.supplement
    return [HumanMessage(content=text, id=f"{run.run_id}:user"),
            AIMessage(content=run.response, id=f"{run.run_id}:assistant")]


def completed_dialogue(history, run):
    """Commit a complete exchange or discard just this run's pending questions."""
    prefix = run.run_id + ":"
    current = [m for m in history if (m.id or "").startswith(prefix)]
    if not current:
        return trim_dialogue([*history, *dialogue_turn(run)])
    if not is_dialogue_reply(run):
        return trim_dialogue([m for m in history if not (m.id or "").startswith(prefix)])
    return trim_dialogue([*history, AIMessage(content=run.response, id=prefix + "assistant")])


def new_run_messages(saver, config, values, run_id):
    """A fresh goal cannot inherit an interrupted or failed previous exchange."""
    if "messages" not in values:
        return legacy_dialogue(saver, config, run_id)
    previous = values.get("run") or {}
    if previous.get("run_id") and (previous.get("status") not in SUCCESS
                                   or previous.get("reply_source") == "runtime"
                                   or not previous.get("reply_ready", True)):
        prefix = previous["run_id"] + ":"
        return [RemoveMessage(id=m.id) for m in values["messages"]
                if (m.id or "").startswith(prefix)]
    return []


def legacy_dialogue(saver, config, current_run_id):
    """Seed the message channel once for sessions created before it existed."""
    turns = []
    seen = {current_run_id}
    for checkpoint in saver.list(config, limit=120):
        data = checkpoint.checkpoint.get("channel_values", {}).get("run")
        if (not isinstance(data, dict) or not data.get("run_id")
                or data["run_id"] in seen
                or data.get("status") in {"executing", "needs_clarification"}
                or not data.get("reply_ready", True)):
            continue
        seen.add(data["run_id"])
        if data.get("status") not in SUCCESS or data.get("reply_source") == "runtime":
            continue
        answer = data.get("response")
        if not data.get("goal") or not answer:
            continue
        text = data["goal"]
        if data.get("supplement"):
            text += "\n用户补充：" + data["supplement"]
        turns.append([HumanMessage(content=text, id=f"{data['run_id']}:user"),
                      AIMessage(content=answer, id=f"{data['run_id']}:assistant")])
        if len(turns) >= 8:
            break
    return trim_dialogue([message for turn in reversed(turns) for message in turn])
