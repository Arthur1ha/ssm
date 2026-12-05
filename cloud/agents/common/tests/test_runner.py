"""The shared Graph must observe each result before choosing another tool."""

import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.runner import GraphRun, run_role_graph


@tool
def read_state() -> str:
    """Read the device state."""
    return "state"


@tool
def move() -> str:
    """Move the device once."""
    return "moved"


class ScriptedModel(JsonReplyModel):
    def __init__(self, replies):
        self.replies = iter(replies)
        self.inputs = []

    def bind_tools(self, tools, **kwargs):
        assert kwargs["parallel_tool_calls"] is False
        assert tools
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        return next(self.replies)


def call(name, call_id, args=None):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": call_id}])


def run(identifier, saver):
    return GraphRun(identifier, "session", "先看状态再移动", time.time() + 30,
                    agent_id="go2", trace_id="trace")


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['', '不执行这个动作'])
async def test_invalid_native_tool_call_never_becomes_prose_or_retries(content, tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)

    class Model:
        def __init__(self): self.calls = 0
        def bind_tools(self, *a, **k): return self
        async def ainvoke(self, messages):
            self.calls += 1
            return AIMessage(content=content, invalid_tool_calls=[{
                'name': 'move', 'args': '{broken', 'id': 'bad-call',
                'error': 'invalid arguments', 'type': 'invalid_tool_call'}])

    model = Model()
    result = await run_role_graph(
        run('invalid-native', None), model=model, tool_schemas={'move': move},
        build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=lambda *a: pytest.fail('invalid call dispatched'),
        checkpointer=FileCheckpointSaver(tmp_path),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert result.status == 'error' and result.steps == []
    assert model.calls == 1 and result.decision_draft == ''


class MoveArgs(BaseModel):
    """Move for a bounded duration."""
    model_config = ConfigDict(extra="forbid")
    duration: float = Field(gt=0, le=10)


@pytest.mark.asyncio
async def test_graph_observes_result_before_next_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    model = ScriptedModel([call("read_state", "c1", {"final": False}), call("move", "c2"), AIMessage(content="已完成")])
    observed = []

    async def execute(name, params, step_id):
        observed.append((name, step_id, len(model.inputs)))
        return {"result": "ok", "fact": name}

    saver = FileCheckpointSaver(tmp_path)
    result = await run_role_graph(
        run("sequential", FileCheckpointSaver(tmp_path)), model=model,
        tool_schemas={"read_state": read_state, "move": move},
        build_messages=lambda current: [HumanMessage(content=str(current.steps))],
        execute=execute, checkpointer=saver,
        effect_ledger=FileEffectLedger(tmp_path / "effects"),
    )
    assert result.status == "ok"
    assert observed == [("read_state", "c1", 1), ("move", "c2", 2)]
    assert any(isinstance(message, HumanMessage) and "'fact': 'read_state'" in message.content
               for message in model.inputs[1])
    assert isinstance(model.inputs[1][-1], ToolMessage)
    assert model.inputs[1][-1].tool_call_id == "c1"
    checkpoint = saver.get_tuple({"configurable": {"thread_id": thread_id_for("go2", "session")}})
    assert checkpoint.checkpoint["channel_values"]["run"]["run_id"] == "sequential"


@pytest.mark.asyncio
async def test_pydantic_tool_arguments_rejected_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    model = ScriptedModel([call("move", "bad-args", {"duration": -1}),
                           AIMessage(content="参数没有设置成功。")])
    executed = []
    result = await run_role_graph(
        run("invalid", FileCheckpointSaver(tmp_path)), model=model,
        tool_schemas={"move": MoveArgs},
        build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=lambda *_args: executed.append(1) or {"result": "ok"},
        checkpointer=FileCheckpointSaver(tmp_path),
        effect_ledger=FileEffectLedger(tmp_path / "effects"),
    )
    assert result.status == "partial"
    receipt = result.steps[0]['result']
    assert receipt['execution_phase'] == 'validation' and receipt['dispatched'] is False
    assert receipt['validation_errors'][0]['loc'] == ('duration',)
    assert isinstance(model.inputs[1][-1], ToolMessage)
    assert executed == []


@pytest.mark.asyncio
async def test_schema_repair_keeps_completed_action_and_discards_the_failed_batch(tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    model = ScriptedModel([
        call('move', 'completed', {'duration': 1, 'final': False}),
        AIMessage(content='', tool_calls=[
            {'name': 'move', 'id': 'invalid', 'args': {'duration': -1}},
            {'name': 'move', 'id': 'discarded', 'args': {'duration': 3}}]),
        call('move', 'repaired', {'duration': 2}),
    ])
    executed = []
    async def execute(name, args, identifier):
        executed.append((identifier, args['duration']))
        return {'result': 'ok', 'task_id': identifier}
    current = await run_role_graph(run('repair-after-success', None), model=model,
        tool_schemas={'move': MoveArgs}, max_effects=2,
        build_messages=lambda state: [HumanMessage(content=state.goal)], execute=execute,
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert executed == [('completed', 1), ('repaired', 2)]
    assert current.status == 'ok' and len(current.steps) == 3
    assert current.steps[0]['result']['task_id'] == 'completed'
    assert current.steps[1]['result']['dispatched'] is False
    assert [message.tool_call_id for message in model.inputs[2]
            if isinstance(message, ToolMessage)] == ['completed', 'invalid']


@pytest.mark.asyncio
async def test_uncertain_result_stops_following_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    model = ScriptedModel([call("move", "c1"), call("move", "c2")])
    executed = []

    async def execute(name, params, step_id):
        executed.append(step_id)
        return {"result": "timeout"}

    result = await run_role_graph(
        run("uncertain", FileCheckpointSaver(tmp_path)), model=model,
        tool_schemas={"move": move}, build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path),
        effect_ledger=FileEffectLedger(tmp_path / "effects"),
    )
    assert result.status == "timeout"
    assert executed == ["c1"]
    assert len(model.inputs) == 1


@pytest.mark.asyncio
async def test_native_interrupt_resumes_same_thread(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    saver = FileCheckpointSaver(tmp_path)
    model = ScriptedModel([AIMessage(content='{"kind":"question","text":"去哪里？"}'),
                           AIMessage(content="明白了")])
    current = run("clarify", saver)
    kwargs = dict(model=model, tool_schemas={},
                  build_messages=lambda state: [HumanMessage(content=state.supplement or state.goal)],
                  execute=lambda *_args: {"result": "ok"}, checkpointer=saver,
                  effect_ledger=FileEffectLedger(tmp_path / "effects"))
    interrupted = await run_role_graph(current, **kwargs)
    assert interrupted.status == "needs_clarification"
    assert interrupted.question == "去哪里？"
    resumed = await run_role_graph(current, resume=True, resume_value="客厅", **kwargs)
    assert resumed.status == "ok"
    assert any(isinstance(message, HumanMessage) and message.content == "客厅"
               for message in model.inputs[-1])


@pytest.mark.asyncio
async def test_reserved_effect_is_never_dispatched_again(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    ledger = FileEffectLedger(tmp_path / "effects")
    thread_id = thread_id_for("go2", "session")
    ledger.reserve("go2", thread_id, "replay", "c1", "move", {})
    model = ScriptedModel([call("move", "c1")])
    executed = []

    async def execute(name, params, step_id):
        executed.append(step_id)
        return {"result": "ok"}

    result = await run_role_graph(
        run("replay", FileCheckpointSaver(tmp_path)), model=model,
        tool_schemas={"move": move}, build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path), effect_ledger=ledger,
    )
    assert result.status == "unknown"
    assert executed == []


@pytest.mark.asyncio
async def test_observed_effect_reuses_receipt_without_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    ledger = FileEffectLedger(tmp_path / "effects")
    thread_id = thread_id_for("go2", "session")
    ledger.reserve("go2", thread_id, "observed", "c1", "move", {})
    ledger.mark_result("go2", thread_id, "observed", "c1", {"result": "ok", "fact": "done"})
    model = ScriptedModel([call("move", "c1"), AIMessage(content="完成")])
    executed = []

    async def execute(name, params, step_id):
        executed.append(step_id)
        return {"result": "ok"}

    result = await run_role_graph(
        run("observed", FileCheckpointSaver(tmp_path)), model=model,
        tool_schemas={"move": move}, build_messages=lambda current: [HumanMessage(content=str(current.steps))],
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path), effect_ledger=ledger,
    )
    assert result.status == "ok"
    assert executed == []
    assert result.steps[0]["result"]["fact"] == "done"


@pytest.mark.asyncio
async def test_final_reply_is_saved_in_graph_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *_a, **_k: None)
    saver = FileCheckpointSaver(tmp_path)
    model = ScriptedModel([AIMessage(content="决策草稿")])

    def finalize(current):
        current.response = "管家最终回复"
        current.reply_event_id = "evt_final"

    result = await run_role_graph(
        run("final", saver), model=model, tool_schemas={"read_state": read_state},
        build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=lambda *_args: {"result": "ok"}, checkpointer=saver,
        effect_ledger=FileEffectLedger(tmp_path / "effects"), finalize=finalize,
    )
    checkpoint = saver.get_tuple({"configurable": {"thread_id": thread_id_for("go2", "session")}})
    saved = checkpoint.checkpoint["channel_values"]["run"]
    assert result.response == saved["response"] == "管家最终回复"
    assert saved["reply_event_id"] == "evt_final"
