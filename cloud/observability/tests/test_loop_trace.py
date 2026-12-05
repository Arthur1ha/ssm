"""Graph execution emits one correlated model, tool, checkpoint and reply trace."""

import json
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.lamp.tools.schemas import SetLedSteady
from cloud.observability import bind_context, configure_logging


def _events(directory):
    path = next(directory.glob("session-*.jsonl"))
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Model:
    def __init__(self, messages):
        self.messages = iter(messages)

    def bind_tools(self, _tools, **kwargs):
        assert kwargs["parallel_tool_calls"] is False
        return self

    async def ainvoke(self, _messages):
        result = next(self.messages)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.mark.asyncio
async def test_graph_trace_records_durable_dispatch_and_receipt(tmp_path):
    configure_logging("api", log_dir=tmp_path / "logs")
    trace_id = "tr_0123456789abcdef0123456789abcdef"
    run = GraphRun("run_trace", "session", "turn on the light", time.time() + 10,
                   trace_id=trace_id, agent_id="esp32_desk_led")
    recorded = []

    def record(current, step):
        if step is not None:
            recorded.append((step["step_id"], step["dispatch_status"]))

    async def execute(_name, _params, step_id):
        assert recorded[-1] == (step_id, "pending")
        return {"result": "ok", "task_id": "task_one"}

    with bind_context(trace_id=trace_id, run_id=run.run_id,
                      agent_id=run.agent_id, session_id=run.session_id):
        await run_role_graph(
            run, model=Model([
                AIMessage(content="", tool_calls=[{"name": "set_led_steady",
                                                   "args": {"final": False}, "id": "step-1"}]),
                AIMessage(content="灯亮了"),
            ]), tool_schemas={"set_led_steady": SetLedSteady},
            build_messages=lambda current: [HumanMessage(content=current.goal)],
            execute=execute, record=record,
            checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            effect_ledger=FileEffectLedger(tmp_path / "effects"))
    events = _events(tmp_path / "logs")
    names = [event["event"] for event in events]
    assert names.index("model.request") < names.index("tool.dispatch")
    assert names.index("tool.dispatch") < names.index("tool.result") < names.index("run.finished")
    assert "checkpoint.saved" in names
    assert all(event.get("trace_id") == trace_id for event in events)
    assert recorded[0][1] == "pending"
    assert run.status == "ok"
    assert run.decision_draft == "灯亮了"


@pytest.mark.asyncio
async def test_model_failure_never_dispatches_tool(tmp_path):
    configure_logging("api", log_dir=tmp_path / "logs")
    run = GraphRun("run_timeout", "session", "move", time.time() + 10,
                   trace_id="tr_fedcba9876543210fedcba9876543210", agent_id="go2")

    async def execute(*_args):
        raise AssertionError("tool must not run")

    await run_role_graph(
        run, model=Model([TimeoutError("upstream timeout")]),
        tool_schemas={"set_led_steady": SetLedSteady},
        build_messages=lambda current: [HumanMessage(content=current.goal)],
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    names = [event["event"] for event in _events(tmp_path / "logs")]
    assert "model.error" in names
    assert "tool.dispatch" not in names
    assert run.status == "error"


@pytest.mark.asyncio
async def test_schema_repair_uses_real_event_emitter_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv('SSM_USER_GOALS_DIR', str(tmp_path / 'goals'))
    configure_logging('api', log_dir=tmp_path / 'logs')
    current = GraphRun('schema-trace', 'schema-session', '调成紫色', time.time() + 10,
                       agent_id='esp32_desk_led')
    executed = []

    async def execute(_name, args, step_id):
        executed.append(step_id)
        return {'result': 'ok', 'task_id': 'confirmed'}

    with bind_context(agent_id=current.agent_id, session_id=current.session_id,
                      run_id=current.run_id):
        await run_role_graph(current, model=Model([
            AIMessage(content='', tool_calls=[{'name': 'set_led_steady', 'id': 'bad',
                'args': {'r': -1, 'g': 0, 'b': 255}}]),
            AIMessage(content='', tool_calls=[{'name': 'set_led_steady', 'id': 'fixed',
                'args': {'r': 120, 'g': 30, 'b': 255}}]),
        ]), tool_schemas={'set_led_steady': SetLedSteady},
            build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
            checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
            effect_ledger=FileEffectLedger(tmp_path / 'effects'))

    events = _events(tmp_path / 'logs')
    failure, = [event for event in events if event['event'] == 'tool.validation_failed']
    assert failure['result']['dispatched'] is False
    assert failure['result']['validation_errors'][0]['loc'] == ['r']
    assert executed == ['fixed'] and current.status == 'ok'
