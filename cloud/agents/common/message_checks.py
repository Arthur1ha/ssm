"""Model-free checks of role boundaries, real receipts and final call counts."""

import json
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import reply_messages, role_messages
from cloud.agents.common.replies import factual_fallback, finalize_reply, public_reply_text, valid_reply_format
from cloud.agents.common.runner import GraphRun, run_role_graph


def run(**fields):
    return GraphRun("messages", "session", "准备看一会儿书", time.time() + 30,
                    agent_id="esp32_desk_led", **fields)


@pytest.mark.parametrize("role", ["lamp", "steward", "go2", "go2_json"])
def test_role_decisions_separate_instructions_request_and_live_facts(role, monkeypatch):
    from cloud.agents.lamp import prompts as lamp
    from cloud.agents.steward import prompts as steward
    from cloud.agents.go2 import prompts as robot

    profile = {"agent_id": "test", "name": "测试角色", "prompt": "保持当前人格",
               "revision": 1, "traits": {"social_initiative": 50,
                   "adjustment_sensitivity": 50, "clarification_tendency": 50,
                   "curiosity": 50, "extraversion": 50, "boldness": 50, "warmth": 50}}
    for module in (lamp, steward, robot):
        monkeypatch.setattr(module, "get_profile", lambda: profile)
    space = {"peers": [], "activity": None, "recent_discoveries": []}
    monkeypatch.setattr(lamp, "get_space_context", lambda *a, **k: space)
    monkeypatch.setattr(steward, "get_space_context", lambda *a, **k: space)
    monkeypatch.setattr(steward, "emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr(robot, "prompt_space_context", lambda: json.dumps(space) if role == "go2_json" else space)
    monkeypatch.setattr(robot.go2, "state_snapshot", lambda: {"body_state": "standing"})
    current = run()
    if role == "lamp":
        agent = SimpleNamespace(_state=SimpleNamespace(
            actuator_snapshot=lambda: {"lamp": {"state": {"r": 255, "brightness": 200}}}))
        messages = lamp.decision_messages(current, agent=agent, unit_id="lamp", supplement="就用上次那档")
    elif role == "steward":
        messages = steward.build_messages(current, "就用上次那档")
    else:
        messages = robot.build_messages(current, supplement="就用上次那档")
    assert isinstance(messages[0], SystemMessage)
    assert current.goal not in messages[0].content
    assert "就用上次那档" not in messages[0].content
    assert "人格用于表达" in messages[0].content
    assert "真实观测和回执" in messages[0].content
    assert "propose_training" not in messages[0].content
    assert "set_led_steady" not in messages[0].content
    assert [message.content for message in messages if isinstance(message, HumanMessage)
            and message.name is None] == [current.goal, "就用上次那档"]
    contexts = [message for message in messages if message.name == "context"]
    assert len(contexts) == 1
    assert current.decision_space == space
    assert "上下文数据" in contexts[0].content
    assert not any("recent_dialogue" in message.content for message in messages)


def test_reply_and_progress_keep_actual_tool_call_and_receipt_roles():
    current = run(steps=[{"step_id": "set-1", "tool": "set_led_steady",
                         "params": {"r": 255, "g": 236, "b": 210},
                         "result": {"result": "ok", "task_id": "device-1"}}])
    for messages in (reply_messages("用自己的口吻回复", current),):
        assert isinstance(messages[0], SystemMessage)
        call, receipt = messages[-2:]
        assert isinstance(call, AIMessage) and isinstance(receipt, ToolMessage)
        assert call.tool_calls[0]["id"] == receipt.tool_call_id == "set-1"
        assert json.loads(receipt.content) == current.steps[0]["result"]
        assert current.goal in [message.content for message in messages]


@pytest.mark.parametrize("agent_id", ["esp32_desk_led", "go2", "cloud_orchestrator"])
@pytest.mark.asyncio
async def test_final_dialogue_is_used_without_a_second_model_call(agent_id, tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr("cloud.agents.common.replies.emit_agent_event", lambda *a, **k: None)

    class Model(JsonReplyModel):
        def __init__(self): self.calls = 0
        async def ainvoke(self, messages):
            self.calls += 1
            return AIMessage(content="记得，我们刚才在调阅读时用的暖白。")

    model = Model()
    current = run()
    current.agent_id = agent_id
    await run_role_graph(current, model=model, tool_schemas={},
        build_messages=lambda value: role_messages("以当前人格回应", value.goal),
        execute=lambda *a: pytest.fail("unexpected action"),
        finalize=lambda value: finalize_reply(value, model=model, instructions="直接回复"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    assert model.calls == 1
    assert current.response == "记得，我们刚才在调阅读时用的暖白。"
    assert current.reply_source == "decision_model"


@pytest.mark.asyncio
async def test_invalid_reply_format_uses_facts_without_retrying_persona_model(monkeypatch):
    monkeypatch.setattr("cloud.agents.common.replies.emit_agent_event", lambda *a, **k: None)
    current = run(status="ok", decision_draft='{"kind":"final"}',
                  steps=[{"tool": "propose_training", "effectful": True,
                          "result": {"result": "ok", "result_kind": "training_proposal",
                                     "proposal_id": "pending"}}])
    model = SimpleNamespace(ainvoke=lambda *_a: pytest.fail("unexpected rewrite"))
    await finalize_reply(current, model=model, instructions="以自己的身份回复")
    assert current.reply_source == "tool_receipt"
    assert "核对" in current.response
    assert "调好了" not in current.response and "记住了" not in current.response


@pytest.mark.asyncio
async def test_direct_receipt_composes_once_with_original_request_and_tool_message(monkeypatch):
    monkeypatch.setattr("cloud.agents.common.replies.emit_agent_event", lambda *a, **k: None)
    inputs = []

    async def invoke(messages):
        inputs.append(messages)
        return AIMessage(content="这档暖白调好了。")

    current = run(status="ok", steps=[{"tool": "SET_STEADY", "step_id": "device-2",
        "result": {"result": "ok"}, "params": {"r": 255, "g": 236, "b": 210}}])
    await finalize_reply(current, model=SimpleNamespace(ainvoke=invoke), instructions="灯的人格")
    assert current.response == "这档暖白调好了。" and len(inputs) == 1
    assert isinstance(inputs[0][0], SystemMessage)
    assert any(message.content == current.goal for message in inputs[0])
    assert isinstance(inputs[0][-1], ToolMessage)


@pytest.mark.parametrize('agent_id', ['esp32_desk_led', 'go2', 'cloud_orchestrator'])
@pytest.mark.asyncio
async def test_query_then_model_timeout_does_not_invent_pending_training(agent_id, tmp_path, monkeypatch):
    from cloud.agents.common.training.tools import ListTraining
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)

    class Model(JsonReplyModel):
        def __init__(self):
            self.calls = 0

        def bind_tools(self, *_args, **_kwargs):
            return self

        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(content='', tool_calls=[{'name': 'list_training', 'id': 'current-events',
                    'args': {'unit_id': agent_id, 'final': False}}])
            if self.calls == 2:
                raise TimeoutError('simulated decision timeout')
            pytest.fail('A failed decision after a query must not start a persona rewrite')

    receipt = {'result': 'ok', 'result_kind': 'training', 'records': [], 'proposals': []}
    dispatched = []

    async def execute(name, params, _step_id):
        dispatched.append(name)
        assert name == 'list_training'
        return receipt

    current = run()
    current.agent_id = agent_id
    model = Model()
    await run_role_graph(current, model=model,
        tool_schemas={'list_training': ListTraining},
        build_messages=lambda value: role_messages('依据本次真实结果回应', value.goal),
        execute=execute,
        finalize=lambda value: finalize_reply(value, model=model, instructions='只回应真实结果'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert model.calls == 2 and dispatched == ['list_training']
    assert current.status == 'error' and current.reply_source == 'runtime'
    assert '模型服务响应超时' in current.response
    assert '没有生成新草案，也没有保存修改' in current.response
    assert '清理' not in current.response and '待处理' not in current.response
    assert current.steps[0]['result']['records'] == []


@pytest.mark.asyncio
async def test_failed_query_keeps_real_failure_in_runtime_reply(monkeypatch):
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    receipt = {'result': 'error', 'result_kind': 'training', 'message': '当前事件读取失败'}
    current = run(status='error', steps=[{'tool': 'list_training', 'result': receipt}])
    model = SimpleNamespace(ainvoke=lambda *_a: pytest.fail('unexpected persona rewrite'))
    await finalize_reply(current, model=model, instructions='只回应真实结果')
    assert current.reply_source == 'runtime' and '当前事件读取失败' in current.response
    assert current.steps[0]['result'] == receipt


@pytest.mark.asyncio
async def test_reply_format_error_cannot_erase_successful_lamp_receipt(tmp_path, monkeypatch):
    from cloud.agents.lamp.tools.schemas import SetLedSteady

    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr("cloud.agents.common.replies.emit_agent_event", lambda *a, **k: None)
    responses = iter([
        AIMessage(content="", tool_calls=[{"name": "set_led_steady", "id": "purple",
            "args": {"r": 140, "g": 60, "b": 200, "brightness": 120, "final": False}}]),
        AIMessage(content='{"kind":"final"}'),
        AIMessage(content="调好了，紫色，亮度也压下来了。"),
    ])
    dispatched = []

    class Model:
        def bind_tools(self, *_a, **_k): return self
        def bind(self, **_k): return self
        async def ainvoke(self, _messages): return next(responses)

    async def execute(name, params, step_id):
        dispatched.append((name, params, step_id))
        return {"result": "ok", "task_id": "confirmed-purple"}

    model = Model()
    current = run()
    current.goal = "稍微暗一些，我需要紫色的灯"
    await run_role_graph(current, model=model, tool_schemas={"set_led_steady": SetLedSteady},
        build_messages=lambda value: role_messages("按真实回执回应", value.goal),
        execute=execute,
        finalize=lambda value: finalize_reply(value, model=model, instructions="直接回复",
                                              validate=valid_reply_format),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    assert len(dispatched) == 1 and current.steps[0]["result"]["result"] == "ok"
    assert current.status == "error" and current.reply_source == "persona_model"
    assert current.response == "调好了，紫色，亮度也压下来了。"


@pytest.mark.parametrize("tool", ["list_training", "propose_training", "set_led_steady"])
def test_error_without_successful_physical_action_never_reports_light_changed(tool):
    current = run(status="error", steps=[{"tool": tool,
        "result": {"result": "error" if tool == "set_led_steady" else "ok"}}])
    assert "灯光调整已生效" not in factual_fallback(current.agent_id, current.status, current)


def test_go2_conversation_failure_without_tools_does_not_claim_action_unsupported():
    current = GraphRun('identity-failure', 'session', '你是谁呀', time.time() + 30,
                       agent_id='go2', status='error')
    answer = factual_fallback('go2', 'error', current)
    assert '做不到' not in answer and '动作' not in answer
    assert '回复暂时不可用' in answer


def test_query_and_proposal_success_never_imply_physical_completion():
    for tool in ("list_training", "propose_training"):
        current = run(status="ok", steps=[{"tool": tool, "effectful": tool == "propose_training",
                                           "result": {"result": "ok"}}])
        answer = factual_fallback(current.agent_id, current.status, current)
        assert "灯已经" not in answer and "调好了" not in answer
    assert valid_reply_format("这份教导的草案已整理好，请核对。", current)


@pytest.mark.asyncio
async def test_expired_direct_receipt_does_not_start_another_model_call():
    current = run(status="timeout", steps=[{"tool": "SET_STEADY", "result": {"result": "timeout"}}])
    current.deadline = time.time() - 1
    await finalize_reply(current, model=None, instructions="直接回复")
    assert current.reply_source == "runtime" and "确认" in current.response


@pytest.mark.asyncio
async def test_empty_response_retry_is_runtime_instruction_not_user_wording(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    inputs = []

    class Model(JsonReplyModel):
        async def ainvoke(self, messages):
            inputs.append(messages)
            return AIMessage(content="" if len(inputs) == 1 else "我在，继续说。")

    current = run()
    await run_role_graph(current, model=Model(), tool_schemas={},
        build_messages=lambda value: role_messages("当前角色", value.goal),
        execute=lambda *a: pytest.fail("unexpected action"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    assert len(inputs) == 2 and isinstance(inputs[1][-1], SystemMessage)
    assert [message.content for message in inputs[1] if isinstance(message, HumanMessage)] == [current.goal]


@pytest.mark.parametrize("value", [None, {}, "", "   ", '{"text":"回复"}', "```回复```", "字" * 4001])
def test_reply_format_rejects_invalid_envelopes(value):
    assert not valid_reply_format(value)


@pytest.mark.asyncio
async def test_reply_wording_cannot_change_receipt_status_or_dispatch(monkeypatch):
    monkeypatch.setattr("cloud.agents.common.replies.emit_agent_event", lambda *a, **k: None)
    receipt = {"result": "accepted", "task_id": "waiting"}
    current = run(status="accepted", decision_draft="我这就继续去找。",
                  steps=[{"tool": "go2_navigate", "result": receipt}])
    await finalize_reply(current, model=None, instructions="直接回复")
    assert current.response == "我这就继续去找。"
    assert current.status == "accepted" and current.steps[0]["result"] == receipt
    assert len(current.steps) == 1


@pytest.mark.parametrize("code, explanation", [
    ("localization_unavailable", "暂时未取得可用的位置数据"),
    ("posture_not_confirmed", "暂时还不能确认站立姿态"),
    ("motion_not_observed", "本次没有确认到实际移动"),
    ("unknown_provider_failure", "这一步暂时未完成"),
])
@pytest.mark.asyncio
async def test_public_reply_translates_codes_without_another_call_or_receipt_changes(code, explanation):
    receipt = {"result": "blocked", "reason": code, "final": False}
    current = run(status="partial", decision_draft=f"我看见盒子了。这一步反馈是{code}，先停在这里。",
                  steps=[{"tool": "go2_push_cargo", "result": receipt}])
    model = SimpleNamespace(ainvoke=lambda *_: pytest.fail("unexpected rewrite"))
    await finalize_reply(current, model=model, instructions="按真实回执回复。")
    assert explanation in current.response and "未完成" in current.response
    assert "我看见盒子了" not in current.response  # The draft is not an observation.
    assert current.reply_source == "runtime"
    assert current.status == "partial" and current.steps[0]["result"] == receipt
    assert code not in factual_fallback(current.agent_id, current.status, current)


def test_public_diagnostics_do_not_leak_http_exception_or_nested_executor_codes():
    raw = "盒子还在原处。cargo_search_unconfirmed:localization_unavailable。HTTP 400，BadRequestError。"
    answer = public_reply_text(raw)
    assert "盒子还在原处" in answer and "暂时未取得可用的位置数据" in answer
    assert not any(code in answer for code in ("cargo_search", "localization_", "HTTP", "400", "BadRequestError"))
    assert "400" not in public_reply_text('Error code: 400 - {"error": "invalid_parameter_error"}')
    assert "Bad Request" not in public_reply_text("HTTP 400 Bad Request")
    assert "error" not in public_reply_text('HTTP 400 {"error": {"message": "Bad Request"}}')
    assert public_reply_text("disconnected") == "设备连接已断开"
    assert public_reply_text("disconnected", diagnostic=True) == "设备连接已断开"


def test_public_reply_keeps_links_measured_distance_and_normal_speech():
    text = '已前进约0.4米。说明在https://example.com，设备页面是http://go2.local。配置为{"亮度":120}，{暖白}。盒子仍在左侧。'
    assert public_reply_text(text) == text


def test_message_fallback_does_not_claim_physical_completion():
    current = run(status="ok", steps=[{"tool": "send_message", "result": {"result": "accepted"}}])
    assert factual_fallback(current.agent_id, current.status, current) == "消息已发出；对方的处理结果以实际反馈为准。"


@pytest.mark.parametrize("message", ["Free quota exhausted", "The model example does not exist",
                                   "400 Bad Request: provider could not process the request"])
def test_fallback_hides_unstructured_provider_diagnostics(message):
    current = run(status="error", steps=[{"tool": "go2_observe",
        "result": {"result": "error", "message": message}}])
    assert factual_fallback(current.agent_id, current.status, current) == "本次请求未完成。执行反馈：这一步暂时未完成"
    assert public_reply_text("Hello, how are you?") == "Hello, how are you?"


def test_role_with_local_device_state_keeps_full_evidence_outside_model_context():
    own = {"unit_id": "go2", "agent_type": "robot", "online": True}
    lamp = {"unit_id": "lamp", "agent_type": "actuator", "online": False}
    context = {"agent_context": {"identity": {"agent_id": "go2"}},
               "device_state": {"connected": True}, "space": {"peers": [own, lamp]}}
    messages = role_messages("角色", "你好", context=context)
    sent = json.loads(messages[1].content.split("\n", 1)[1])
    assert sent["space"]["peers"] == [lamp]
    assert sent["agent_context"]["identity"]["online"] is True
    assert sent["device_state"] == context["device_state"]
    assert context["space"]["peers"] == [own, lamp]
