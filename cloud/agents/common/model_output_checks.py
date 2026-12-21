"""Model output budgets and incomplete decisions must not prevent safe handoff."""

import json
import time

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai.chat_models.base import _convert_dict_to_message

from cloud.agents.common import models
from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.replies import finalize_reply
from cloud.agents.common.training.tools import SCHEMAS as TRAINING_SCHEMAS
from cloud.agents.steward.tools import STEWARD_TOOL_SCHEMAS


@pytest.fixture(autouse=True)
def isolate_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_USER_GOALS_DIR", str(tmp_path / "goals"))
    monkeypatch.setattr("cloud.agents.common.checkpoint.emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr("cloud.observability.emit_agent_event", lambda *a, **k: None)


@pytest.mark.parametrize("budget", [None, "invalid", "0", "-1", "900", "4096"])
async def test_steward_can_start_game_activity_without_small_implicit_output_cap(
        budget, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.test/v1")
    monkeypatch.delenv("ORCHESTRATOR_MAX_TOKENS", raising=False)
    if budget is not None:
        monkeypatch.setenv("ORCHESTRATOR_MAX_TOKENS", budget)
    events, requests, executed = [], [], []
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event",
                        lambda event, **fields: events.append((event, fields)))
    real_client = httpx.AsyncClient

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        # A reasoning-capable provider can exhaust a small generation budget
        # before producing any content or tool call.
        limit = body.get("max_completion_tokens", body.get("max_tokens"))
        truncated = limit is not None and limit < 4096
        message = {"role": "assistant", "content": ""}
        if not truncated:
            message["tool_calls"] = [{"id": "start-game", "type": "function",
                "function": {"name": "start_activity", "arguments": "{}"}}]
        return httpx.Response(200, json={"id": "test", "object": "chat.completion",
            "created": 1, "model": body["model"], "choices": [{"index": 0,
                "message": message, "finish_reason": "length" if truncated else "tool_calls"}]})

    class LocalClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(models.httpx, "AsyncClient", LocalClient)
    current = GraphRun("game-start", "session", "你们两玩石头剪刀布", time.time() + 30,
                       agent_id="cloud_orchestrator")
    async with models.async_model_clients():
        await run_role_graph(current, model=models.get_text_model("steward"),
            tool_schemas=STEWARD_TOOL_SCHEMAS,
            build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=lambda name, args, step: executed.append((name, args, step)) or {
                "result": "ok", "activity": {"activity_id": "act_test"}},
            checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            effect_ledger=FileEffectLedger(tmp_path / "effects"))
    if budget == "900":
        assert current.status == "error" and executed == []
    else:
        assert current.status == "ok"
        assert executed == [("start_activity", {}, "start-game")]
    assert len(requests) == 1
    limit = requests[0].get("max_completion_tokens", requests[0].get("max_tokens"))
    assert limit == (int(budget) if budget in {"900", "4096"} else None)


@pytest.mark.parametrize("replies", [
    [AIMessage(content="", response_metadata={"finish_reason": "length"})],
    [AIMessage(content="", tool_calls=[{"name": "start_activity", "args": {}, "id": "partial"}],
               response_metadata={"finish_reason": "length"})],
    [AIMessage(content='{"kind":"final","text":"游戏已启动"}',
               response_metadata={"finish_reason": "length"})],
    [AIMessage(content=""), AIMessage(content="", response_metadata={"finish_reason": "length"})],
])
async def test_truncated_response_is_diagnosed_without_dispatch_or_same_budget_retry(
        replies, tmp_path, monkeypatch):
    events, inputs = [], []
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event",
                        lambda event, **fields: events.append((event, fields)))

    class Model(JsonReplyModel):
        def bind_tools(self, *_args, **_kwargs):
            return self

        async def ainvoke(self, messages):
            inputs.append(messages)
            return replies[len(inputs) - 1]

    current = GraphRun("truncated", "session", "玩猜拳", time.time() + 30,
                       agent_id="cloud_orchestrator")
    await run_role_graph(current, model=Model(), tool_schemas=STEWARD_TOOL_SCHEMAS,
        build_messages=lambda run: [HumanMessage(content=run.goal)],
        execute=lambda *a: pytest.fail("truncated decision dispatched an action"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    assert current.status == "error" and current.steps == []
    assert current.decision_draft == ""
    assert len(inputs) == len(replies)
    assert any(event == "model.error" and fields["error"] == "ModelOutputTruncated"
               for event, fields in events)


@pytest.mark.parametrize("role,agent", [("steward", "cloud_orchestrator"), ("lamp", "esp32_desk_led"), ("go2", "go2")])
@pytest.mark.parametrize("reply", ["我是空间管家。", '{"kind":"final","text":"我是空间管家。"}', " " * 51])
async def test_whitespace_retry_keeps_native_tools_without_forced_json(tmp_path, monkeypatch, reply, role, agent):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.test/v1")
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        content = " " * 32 if len(requests) == 1 else reply
        return httpx.Response(200, json={"id": "chat", "object": "chat.completion",
            "created": 1, "model": body["model"], "choices": [{"index": 0,
                "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})

    if role == "lamp":
        from cloud.agents.lamp.tools.schemas import visible_schemas
        tools = visible_schemas(lighting_only=False, user_delegated=True)
    elif role == "go2":
        from cloud.agents.go2.tools.declarations import tool_schemas
        from cloud.space.execution import ExecutionContext
        tools = tool_schemas(ExecutionContext("session", "visitor", False))
    else:
        tools = STEWARD_TOOL_SCHEMAS
    current = GraphRun("chat", "session", "你是谁", time.time() + 30,
                       agent_id=agent, origin_kind="user_delegated")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = models.get_text_model(role, model_class=lambda **kw:
            models.ChatOpenAI(**kw, http_async_client=client))
        await run_role_graph(current, model=model, tool_schemas=tools,
            build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=lambda *a: pytest.fail("unexpected action"),
            checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            effect_ledger=FileEffectLedger(tmp_path / "effects"))
    first, retry = requests
    assert "response_format" not in first
    assert "response_format" not in retry
    assert retry["tools"] == first["tools"] and retry["parallel_tool_calls"] is False
    assert "ask_user" in {t["function"]["name"] for t in first["tools"]}
    assert retry["messages"][:-1] == first["messages"]
    assert not current.steps
    if reply.strip():
        assert current.status == "ok" and current.response == "我是空间管家。"
    else:
        assert current.status == "error"


async def test_empty_retry_keeps_finish_reason_and_usage_without_private_reasoning(tmp_path, monkeypatch):
    events, inputs = [], []
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event",
                        lambda event, **fields: events.append((event, fields)))

    class Model(JsonReplyModel):
        async def ainvoke(self, messages):
            inputs.append(messages)
            return AIMessage(content="" if len(inputs) == 1 else "暂未启动游戏。",
                additional_kwargs={"reasoning_content": "private reasoning"},
                response_metadata={"finish_reason": "stop", "private_provider_field": "private value"},
                usage_metadata={"input_tokens": 20, "output_tokens": 10, "total_tokens": 30,
                                "output_token_details": {"reasoning": 8}})

    current = GraphRun("empty-retry", "session", "玩猜拳", time.time() + 30,
                       agent_id="cloud_orchestrator")
    await run_role_graph(current, model=Model(), tool_schemas={},
        build_messages=lambda run: [HumanMessage(content=run.goal)],
        execute=lambda *a: pytest.fail("unexpected action"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    responses = [fields for event, fields in events if event == "model.response"]
    assert len(inputs) == len(responses) == 2 and current.status == "ok"
    for fields in responses:
        assert fields["finish_reason"] == "stop"
        assert fields["usage"] == {"input_tokens": 20, "output_tokens": 10,
                                   "total_tokens": 30, "reasoning_tokens": 8}
    assert responses[-1]["retry"] is True
    assert "private reasoning" not in repr(events) and "private value" not in repr(events)


async def test_invalid_native_training_call_is_diagnosed_without_dispatch_or_private_payload(
        tmp_path, monkeypatch):
    """Replay the query -> invalid native call -> fallback path through LangChain."""
    events, requests, executed = [], [], []
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event",
                        lambda event, **fields: events.append((event, fields)))
    class Model:
        def bind_tools(self, *_a, **_k):
            return self

        def bind(self, **_kwargs):
            return self

        async def ainvoke(self, messages):
            requests.append(messages)
            name = "list_training" if len(requests) == 1 else "propose_training"
            arguments = ('{"unit_id":"esp32_desk_led","final":false}' if len(requests) == 1
                         else '{"name":"private argument payload", "definition": invalid}')
            # The real compatible-provider adapter delegates native argument
            # parsing here. A malformed response belongs to invalid_tool_calls.
            response = _convert_dict_to_message({"role": "assistant", "content": "",
                "reasoning_content": "private provider reasoning", "tool_calls": [{
                    "id": "training-" + str(len(requests)), "type": "function",
                    "function": {"name": name, "arguments": arguments}}]})
            response.response_metadata = {"finish_reason": "tool_calls"}
            return response
    current = GraphRun("invalid-training", "session", "以后狗打招呼就闪烁", time.time() + 30,
                       agent_id="esp32_desk_led")

    def execute(name, args, step):
        executed.append((name, args, step))
        assert name == "list_training"
        return {"result": "ok", "result_kind": "query", "records": [], "proposals": []}

    model = Model()
    await run_role_graph(current, model=model, tool_schemas=TRAINING_SCHEMAS,
        build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
        finalize=lambda run: finalize_reply(run, model=model, instructions="依据真实回执回复"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))

    # Malformed proposals get one native-call correction in the original Graph.
    assert len(requests) == 3 and len(executed) == 1
    assert current.status == "error" and current.reply_source == "runtime"
    assert "工具调用格式无效" in current.response
    assert "没有生成新草案" in current.response and "没有保存修改" in current.response
    failures = [fields for event, fields in events
                if event == "model.error" and fields.get("error") == "ModelInvalidToolCalls"]
    assert len(failures) == 2
    failure = failures[0]
    diagnostic, = failure["invalid_tool_calls"]
    assert diagnostic["tool"] == "propose_training"
    assert diagnostic["parser_error"] == "Expecting value"
    assert diagnostic["line"] == 1 and diagnostic["column"] > 1
    assert diagnostic["arguments_chars"] > diagnostic["position"]
    assert "private argument payload" not in repr(events)
    assert "private provider reasoning" not in repr(events)


@pytest.mark.parametrize('mixed', [False, True])
async def test_proposal_format_correction_discards_batch_and_preserves_receipts(
        mixed, tmp_path, monkeypatch):
    events, requests, executed = [], [], []
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event',
                        lambda event, **fields: events.append((event, fields)))

    class Model:
        def bind_tools(self, *_a, **_k):
            return self

        async def ainvoke(self, messages):
            requests.append(messages)
            if len(requests) == 1:
                return AIMessage(content='', tool_calls=[{'name': 'move', 'args': {'final': False},
                                                         'id': 'completed'}])
            if len(requests) == 2:
                response = _convert_dict_to_message({'role': 'assistant', 'content': '',
                    'tool_calls': [
                        {'id': 'discarded', 'type': 'function', 'function': {
                            'name': 'move' if mixed else 'propose_training', 'arguments': '{}'}},
                        {'id': 'bad-json', 'type': 'function', 'function': {
                            'name': 'propose_training', 'arguments': '{"unit_id":"go2" "boards":[]}'}}]})
                response.response_metadata = {'finish_reason': 'tool_calls'}
                return response
            assert '原始用户目标' in messages[-1].content
            assert any(isinstance(message, ToolMessage) and message.tool_call_id == 'completed'
                       for message in messages)
            return AIMessage(content='', tool_calls=[{'name': 'propose_training',
                'args': {'unit_id': 'go2'}, 'id': 'corrected'}])

    current = GraphRun('format-correction', 'session', '先动作，再学会自主回应',
                       time.time() + 30, agent_id='go2')
    def execute(name, args, step):
        executed.append((name, step))
        return {'result': 'ok', 'result_kind': 'training_proposal' if name == 'propose_training' else 'action'}
    await run_role_graph(current, model=Model(),
        tool_schemas={**TRAINING_SCHEMAS, 'move': {'name': 'move', 'description': 'Move once',
                                                'parameters': {'type': 'object', 'properties': {}}}},
        build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
        once_per_run_tools=frozenset({'move'}),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert executed == ([('move', 'completed')] if mixed else
                        [('move', 'completed'), ('propose_training', 'corrected')])
    assert len(requests) == (2 if mixed else 3)
    assert current.status == ('error' if mixed else 'ok')
    assert all(step['step_id'] not in {'discarded', 'bad-json'} for step in current.steps)
