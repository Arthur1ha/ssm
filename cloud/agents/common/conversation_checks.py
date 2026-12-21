"""Conversation persists between runs, independently of physical task state."""

import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.conversation import legacy_dialogue, trim_dialogue, with_dialogue
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.runner import GraphRun, run_role_graph


class Model(JsonReplyModel):
    def __init__(self):
        self.inputs = []

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        return AIMessage(content="知道了，你喜欢紫色。")


@pytest.mark.parametrize("agent_id", ["esp32_desk_led", "go2", "cloud_orchestrator"])
@pytest.mark.asyncio
async def test_dialogue_survives_new_run_and_saver_without_crossing_sessions(
        agent_id, tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    model = Model()
    executed = []

    async def execute(*args):
        executed.append(args)
        return {"result": "ok"}

    async def request(run_id, session_id, goal):
        run = GraphRun(run_id, session_id, goal, time.time() + 30,
                       agent_id=agent_id, origin_kind="user_delegated")
        return await run_role_graph(
            run, model=model, tool_schemas={},
            build_messages=lambda current: [HumanMessage(content=current.goal)],
            execute=execute, checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            effect_ledger=FileEffectLedger(tmp_path / "effects"))

    await request("first", "same-session", "我最喜欢紫色")
    await request("second", "same-session", "我刚才喜欢什么颜色？")
    contents = [message.content for message in model.inputs[-1]]
    assert contents[-1] == "我刚才喜欢什么颜色？"
    assert "我最喜欢紫色" in contents
    assert "知道了，你喜欢紫色。" in contents
    assert sum(text == "我最喜欢紫色" for text in contents) == 1
    await request("third", "different-session", "我刚才喜欢什么颜色？")
    assert "我最喜欢紫色" not in [message.content for message in model.inputs[-1]]
    assert executed == []
    saver = FileCheckpointSaver(tmp_path / "checkpoints")
    head = saver.get_tuple({"configurable": {
        "thread_id": thread_id_for(agent_id, "same-session")}})
    assert len(head.checkpoint["channel_values"]["messages"]) == 4


def test_legacy_history_uses_final_ready_reply_and_keeps_chronological_order():
    from types import SimpleNamespace

    def checkpoint(run_id, goal, **fields):
        return SimpleNamespace(checkpoint={"channel_values": {"run": {
            "run_id": run_id, "goal": goal, "status": "ok", **fields}}})

    saver = SimpleNamespace(list=lambda *_a, **_k: iter([
        checkpoint("current", "当前问题", response="当前回复"),
        checkpoint("failed", "失败的目标", response="系统错误", reply_source="runtime"),
        checkpoint("unfinished", "未完成", decision_draft="待校验"),
        checkpoint("second", "第二个问题", response="第二个回复"),
        checkpoint("second", "第二个问题", response="未定稿", reply_ready=False),
        checkpoint("first", "我喜欢紫色", response="记住了"),
        checkpoint("first", "我喜欢紫色", response="重复检查点"),
    ]))
    messages = legacy_dialogue(saver, {}, "current")
    assert [message.content for message in messages] == [
        "我喜欢紫色", "记住了", "第二个问题", "第二个回复"]


def test_dialogue_keeps_recent_complete_pairs():
    messages = [message for number in range(12) for message in (
        HumanMessage(content=f"question {number}"), AIMessage(content=f"answer {number}"))]
    recent = trim_dialogue(messages)
    assert len(recent) == 16
    assert isinstance(recent[0], HumanMessage)
    assert isinstance(recent[-1], AIMessage)
    assert recent[0].content == "question 4"
    assert recent[-1].content == "answer 11"


def test_pending_clarification_keeps_latest_answer():
    messages = [message for number in range(12) for message in (
        HumanMessage(content=f"question {number}"), AIMessage(content=f"answer {number}"))]
    messages.append(HumanMessage(content="暖一点吧"))
    recent = trim_dialogue(messages, include_pending=True)
    assert len(recent) <= 16
    assert isinstance(recent[0], HumanMessage)
    assert recent[-1].content == "暖一点吧"
    assert recent[-2].content == "answer 11"


def test_recent_dialogue_keeps_long_user_request_and_answer_in_full():
    messages = [HumanMessage(content='完整要求' * 10000), AIMessage(content='完整回复' * 10000)]
    assert trim_dialogue(messages) == messages


def test_unfinished_goal_retains_every_clarification_beyond_history_window():
    original = "先观察再移动，不能进入厨房；完成后停止，不要重复开灯。"
    active = [HumanMessage(content=original, id="active:user")]
    for number in range(12):
        active.extend([
            AIMessage(content=f"问题 {number}", id=f"active:clarification:question:{number}"),
            HumanMessage(content=f"限制 {number}", id=f"active:clarification:answer:{number}"),
        ])
    old = [HumanMessage(content="旧目标", id="old:user"),
           AIMessage(content="旧回复", id="old:assistant")]
    assert trim_dialogue([*old, *active], include_pending=True) == active
    messages = with_dialogue([HumanMessage(content=original)], [*old, *active], "active")
    assert messages == active
    assert sum(message.content == original for message in messages) == 1


def test_cropped_legacy_clarification_keeps_rebuilt_original_goal():
    original = "先观察，禁止重复上一次已经完成的动作。"
    history = [AIMessage(content="去哪里？", id="active:clarification:question:9"),
               HumanMessage(content="客厅", id="active:clarification:answer:9")]
    messages = with_dialogue([HumanMessage(content=original), HumanMessage(content="客厅")],
                             history, "active")
    assert [message.content for message in messages] == [original, "去哪里？", "客厅"]
    assert messages[0].id == "active:user"


@pytest.mark.asyncio
async def test_go2_recovery_preserves_previous_dialogue(tmp_path, monkeypatch):
    import asyncio
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.go2.run_view import Go2RunView

    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    saver = FileCheckpointSaver(tmp_path / "checkpoints")
    view = Go2RunView(checkpointer=saver, index=FileRunIndex(tmp_path / "index"))
    monkeypatch.setenv("SSM_EFFECT_LEDGER_DIR", str(tmp_path / "effects"))
    first = GraphRun("completed", "session", "我喜欢紫色", time.time() + 30, agent_id="go2")
    view.register(first.run_id, first.session_id)
    await run_role_graph(first, model=Model(), tool_schemas={},
                         build_messages=lambda current: [HumanMessage(content=current.goal)],
                         execute=lambda *_a: None, checkpointer=saver)

    entered = asyncio.Event()

    class CancelledModel(JsonReplyModel):
        async def ainvoke(self, _messages):
            entered.set()
            await asyncio.Event().wait()

    interrupted = GraphRun("interrupted", "session", "新问题", time.time() + 30, agent_id="go2")
    view.register(interrupted.run_id, interrupted.session_id)
    pending = asyncio.create_task(run_role_graph(
        interrupted, model=CancelledModel(), tool_schemas={},
        build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=lambda *_a: None, checkpointer=saver))
    await asyncio.wait_for(entered.wait(), 3)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    recovered = await view.reconcile_interrupted("session", cancelled=interrupted)
    assert recovered.status == "cancelled"
    head = saver.get_tuple({"configurable": {"thread_id": thread_id_for("go2", "session")}})
    assert [message.content for message in head.checkpoint["channel_values"]["messages"]] == [
        "我喜欢紫色", "知道了，你喜欢紫色。"]


@pytest.mark.parametrize("agent_id", ["esp32_desk_led", "go2", "cloud_orchestrator"])
async def test_runtime_notice_keeps_run_but_does_not_become_dialogue(agent_id, tmp_path, monkeypatch):
    from cloud.agents.common.conversation import is_dialogue_reply
    from cloud.agents.common.replies import finalize_reply

    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    saver = FileCheckpointSaver(tmp_path / "checkpoints")
    ledger = FileEffectLedger(tmp_path / "effects")
    model = Model()

    class Empty(Model):
        async def ainvoke(self, messages):
            return AIMessage(content="   ")

    async def invoke(identifier, text, client):
        run = GraphRun(identifier, "session", text, time.time() + 30, agent_id=agent_id)
        return await run_role_graph(run, model=client, tool_schemas={},
            build_messages=lambda value: [HumanMessage(content=value.goal)],
            execute=lambda *_: pytest.fail("unexpected action"),
            finalize=lambda value: finalize_reply(value, model=client, instructions=""),
            checkpointer=saver, effect_ledger=ledger)

    first = await invoke("one", "我喜欢紫色", model)
    assert is_dialogue_reply(first)
    failed = await invoke("two", "故障期间的问题", Empty())
    assert failed.status == "error" and failed.response and not is_dialogue_reply(failed)
    config = {"configurable": {"thread_id": thread_id_for(agent_id, "session")}}
    values = saver.get_tuple(config).checkpoint["channel_values"]
    assert values["run"]["response"] == failed.response
    assert [m.content for m in values["messages"]] == [first.goal, first.response]
    await invoke("three", "我喜欢什么？", model)
    inputs = [m.content for m in model.inputs[-1]]
    assert first.goal in inputs and failed.response not in inputs and failed.goal not in inputs


def test_failed_resume_discards_only_its_own_pending_turn():
    from cloud.agents.common.conversation import completed_dialogue
    history = [HumanMessage(content="之前的问题", id="ok:user"),
               AIMessage(content="正常回答", id="ok:assistant"),
               HumanMessage(content="开始任务", id="active:user"),
               AIMessage(content="去哪？", id="active:clarification:question:1"),
               HumanMessage(content="客厅", id="active:clarification:answer:1")]
    run = GraphRun("active", "session", "开始任务", time.time() + 10,
                   status="ok", response="回复失败", reply_source="runtime")
    assert completed_dialogue(history, run) == history[:2]
    run.response, run.reply_source = "已收到执行回执", "tool_receipt"
    assert [m.content for m in completed_dialogue(history, run)] == [
        *(m.content for m in history), run.response]


def test_new_goal_removes_only_prior_failed_or_interrupted_exchange():
    from cloud.agents.common.conversation import new_run_messages
    from langgraph.graph.message import add_messages
    old = [HumanMessage(content="之前的问题", id="ok:user"),
           AIMessage(content="正常回答", id="ok:assistant")]
    messages = [*old, HumanMessage(content="失败的问题", id="failed:user"),
                AIMessage(content="系统提示", id="failed:assistant")]
    values = {"messages": messages, "run": {"run_id": "failed", "status": "error"}}
    assert add_messages(messages, new_run_messages(None, {}, values, "new")) == old
