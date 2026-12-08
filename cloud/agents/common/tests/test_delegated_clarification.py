"""A device question resumes its original Graph and physical receipts."""
import json
import time
from copy import deepcopy

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.runner import GraphRun, run_role_graph


class Args(BaseModel):
    pass


class Model(JsonReplyModel):
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = 0
    def bind_tools(self, *args, **kwargs):
        return self
    async def ainvoke(self, messages):
        self.calls += 1
        return next(self.replies)


def question(text):
    return AIMessage(content=json.dumps({"kind": "question", "text": text}))


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for name in ("SSM_CHECKPOINT_DIR", "SSM_EFFECT_LEDGER_DIR", "SSM_RUN_INDEX_DIR",
                 "SSM_USER_GOALS_DIR", "SSM_MEMORY_DIR", "SSM_TRAINING_DIR",
                 "GO2_DATA_DIR", "ESP32_DATA_DIR", "ORCHESTRATOR_DATA_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    return tmp_path


@pytest.mark.parametrize("device", ["go2", "esp32_desk_led"])
async def test_parent_resumes_original_child_repeatedly_and_retains_queued_actions(isolated, device):
    saver = FileCheckpointSaver()
    ledger = FileEffectLedger()
    deadline = time.time() + 60
    child_model = Model(AIMessage(content="", tool_calls=[{
        "name": "physical", "id": "physical-original", "args": {"final": False}}]),
        question("去哪个房间？"), question("放在哪一边？"), AIMessage(content="已完成。"))
    parent_model = Model(AIMessage(content="", tool_calls=[
        {"name": "invoke_skill", "id": "child-original", "args": {"final": False}},
        {"name": "after", "id": "after-original", "args": {}}]))
    physical, after, resumes = [], [], []
    async def physical_action(*args):
        physical.append(args)
        return {"result": "ok", "task_id": "physical-original"}
    def child_run():
        return GraphRun("child-original", "session", "先执行，再去指定房间", deadline,
                        agent_id=device, parent_run_id="parent")
    async def child(answer=None):
        result = await run_role_graph(child_run(), model=child_model,
            tool_schemas={"physical": Args}, build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=physical_action, checkpointer=saver, effect_ledger=ledger,
            resume=answer is not None, resume_value=answer)
        return {"result": result.status, "question": result.question,
                "clarification_id": f"{result.run_id}:{result.model_turn}",
                "task_id": result.run_id, "steps": deepcopy(result.steps)}
    async def execute(name, params, step_id):
        if name == "invoke_skill":
            return await child()
        after.append(step_id)
        return {"result": "ok"}
    async def resume(current, step, answer, reconcile):
        resumes.append((step["step_id"], answer, reconcile))
        assert not reconcile
        return await child(answer)
    def parent():
        return GraphRun("parent", "session", "执行设备任务后收尾", deadline,
                        agent_id="cloud_orchestrator")
    common = dict(model=parent_model, tool_schemas={"invoke_skill": Args, "after": Args},
        build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
        resume_tool=resume, checkpointer=saver, effect_ledger=ledger)
    first = await run_role_graph(parent(), **common)
    assert first.status == "needs_clarification" and first.question == "去哪个房间？"
    assert after == []
    second = await run_role_graph(parent(), **common, resume=True, resume_value="书房")
    assert second.status == "needs_clarification" and second.question == "放在哪一边？"
    final = await run_role_graph(parent(), **common, resume=True, resume_value="左边")
    assert final.status == "ok" and after == ["after-original"]
    assert len(physical) == 1 and parent_model.calls == 1
    assert resumes == [("child-original", "书房", False), ("child-original", "左边", False)]
    assert len(final.steps) == 2
    assert len(final.steps[0]["clarification_receipts"]) == 2
    assert final.steps[0]["result"]["steps"][0]["result"]["task_id"] == "physical-original"


async def test_resume_timeout_never_dispatches_queued_parent_step(isolated):
    model = Model(AIMessage(content="", tool_calls=[
        {"name": "invoke_skill", "id": "original", "args": {"final": False}},
        {"name": "after", "id": "queued", "args": {}}]))
    called = []
    async def execute(name, *args):
        called.append(name)
        return {"result": "needs_clarification", "question": "在哪里？", "clarification_id": "child:1"}
    async def resume(*args):
        raise TimeoutError()
    def new():
        return GraphRun("parent", "session", "先设备后其他", time.time() + 60, agent_id="cloud_orchestrator")
    common = dict(model=model, tool_schemas={"invoke_skill": Args, "after": Args},
        build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
        resume_tool=resume, checkpointer=FileCheckpointSaver(), effect_ledger=FileEffectLedger())
    await run_role_graph(new(), **common)
    result = await run_role_graph(new(), **common, resume=True, resume_value="这里")
    assert result.status == "timeout" and called == ["invoke_skill"]


async def test_answer_identity_is_idempotent_and_a_conflicting_answer_is_rejected(isolated, monkeypatch):
    from cloud.agents.common import delegated_resume as adapter
    from cloud.space.execution import ExecutionContext
    from types import SimpleNamespace
    original = GraphRun("child", "session", "目标", time.time() + 60,
                        agent_id="go2", status="needs_clarification", model_turn=3)
    context = ExecutionContext("session", "admin", True, expires_at=int(time.time()) + 60)
    monkeypatch.setattr(adapter, "load_run", lambda *a: deepcopy(original))
    monkeypatch.setattr(adapter.FileCheckpointSaver, "get_tuple", lambda *a: SimpleNamespace(
        checkpoint={"channel_values": {"run": {"run_id": "child"}}}))
    calls = []
    async def resume(run):
        calls.append(run.run_id)
        return {"result": "ok", "task_id": "child"}
    common = dict(resume=resume, snapshot=lambda run: {"result": run.status})
    first = await adapter.resume_existing_run("go2", "child", context, "客厅", "child:3", **common)
    again = await adapter.resume_existing_run("go2", "child", context, "客厅", "child:3", **common)
    conflict = await adapter.resume_existing_run("go2", "child", context, "厨房", "child:3", **common)
    assert first == again == {"result": "ok", "task_id": "child"}
    assert conflict["result"] == "rejected" and calls == ["child"]


async def test_reserved_but_unconfirmed_answer_only_queries_original_run(isolated, monkeypatch):
    from cloud.agents.common import delegated_resume as adapter
    from cloud.space.execution import ExecutionContext
    from hashlib import sha256
    original = GraphRun("child", "session", "目标", time.time() + 60,
                        agent_id="go2", status="needs_clarification", model_turn=3)
    monkeypatch.setattr(adapter, "load_run", lambda *a: original)
    FileEffectLedger().reserve("go2", "resume:session", "child", sha256(b"child:3").hexdigest(),
                              "answer_clarification", {"answer": "客厅", "question": "child:3"})
    async def resume(run):
        pytest.fail("An unconfirmed resume is never posted again")
    result = await adapter.resume_existing_run("go2", "child",
        ExecutionContext("session", "admin", True, expires_at=int(time.time()) + 60),
        "客厅", "child:3", resume=resume, snapshot=lambda run: {"result": run.status})
    assert result["result"] == "unknown"


async def test_original_call_id_reuses_latest_resumed_receipt(isolated):
    model = Model(AIMessage(content="", tool_calls=[
        {"name": "invoke_skill", "id": "original", "args": {"final": False}}]),
        AIMessage(content="", tool_calls=[
        {"name": "invoke_skill", "id": "original", "args": {}}]))
    calls = []
    async def execute(*args):
        calls.append(args)
        return {"result": "needs_clarification", "question": "哪个房间？", "clarification_id": "child:1"}
    async def resume(*args):
        return {"result": "ok", "task_id": "child"}
    def new():
        return GraphRun("parent", "session", "完成任务", time.time() + 60, agent_id="cloud_orchestrator")
    ledger = FileEffectLedger()
    common = dict(model=model, tool_schemas={"invoke_skill": Args},
        build_messages=lambda run: [HumanMessage(content=run.goal)], execute=execute,
        resume_tool=resume, checkpointer=FileCheckpointSaver(), effect_ledger=ledger)
    await run_role_graph(new(), **common)
    final = await run_role_graph(new(), **common, resume=True, resume_value="客厅")
    from cloud.agents.common.context import thread_id_for
    receipt = ledger.read("cloud_orchestrator", thread_id_for("cloud_orchestrator", "session"),
                          "parent", "original")
    assert final.status == "ok" and len(calls) == len(final.steps) == 1
    assert receipt["result"]["result"] == "ok"


def test_uncertain_resume_can_only_be_refined_under_its_original_identity(isolated):
    ledger = FileEffectLedger()
    identity = ("cloud_orchestrator", "thread", "parent", "child")
    ledger.reserve(*identity, "invoke_skill", {})
    ledger.mark_result(*identity, {"result": "needs_clarification", "clarification_id": "child:1"})
    ledger.resolve_clarification(*identity, question_id="child:1", resume_id="answer-1",
                                 result={"result": "unknown", "task_id": "child"})
    resolved = ledger.resolve_clarification(*identity, question_id="child:1", resume_id="answer-1",
                                            result={"result": "ok", "task_id": "child"})
    assert resolved["result"]["result"] == "ok"
    with pytest.raises(ValueError):
        ledger.resolve_clarification(*identity, question_id="other", resume_id="answer-1",
                                     result={"result": "error"})


async def test_go2_resume_keeps_parent_and_updates_original_task_status(isolated, monkeypatch):
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.common.context import thread_id_for
    from cloud.agents.go2 import graph as go2_graph
    from cloud.go2 import router
    from cloud.go2.tasks import chat_tasks, ChatTask
    from cloud.space.execution import ExecutionContext
    deadline = time.time() + 60
    original = GraphRun("go2-child", "session", "去指定房间", deadline,
                        agent_id="go2", parent_run_id="parent", trace_id="tr_original")
    model = Model(question("哪个房间？"), AIMessage(content="明白了。"))
    async def child(*args, **kwargs):
        return await run_role_graph(GraphRun(**deepcopy(original.__dict__)), model=model,
            tool_schemas={}, build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=lambda *a: pytest.fail("No physical action required"),
            checkpointer=FileCheckpointSaver(), effect_ledger=FileEffectLedger(),
            resume=kwargs.get("resume", False), resume_value=args[1] if args else None)
    FileRunIndex().put_if_absent(original.run_id, "go2", "session", thread_id_for("go2", "session"))
    paused = await child()
    record = ChatTask(original.run_id, "session", "fingerprint", deadline,
                      trace_id=original.trace_id, result=go2_graph._result(paused))
    monkeypatch.setitem(chat_tasks._records, original.run_id, record)
    calls = []
    async def role(session, answer, **kwargs):
        calls.append(kwargs)
        return go2_graph._result(await child(session, answer, **kwargs))
    monkeypatch.setattr(go2_graph, "run_go2_loop", role)
    result = await router.go2_task_resume(original.run_id,
        router.ChatRequest(message="书房", clarification_id="go2-child:1"),
        ExecutionContext("session", "admin", True, expires_at=int(deadline)))
    assert result["result"] == record.snapshot()["result"] == "ok"
    assert calls[0]["parent_run_id"] == "parent" and calls[0]["trace_id"] == "tr_original"
    again = await router.go2_task_resume(original.run_id,
        router.ChatRequest(message="书房", clarification_id="go2-child:1"),
        ExecutionContext("session", "admin", True, expires_at=int(deadline)))
    assert again == result and len(calls) == 1


async def test_lamp_semantic_resume_updates_the_original_durable_task(isolated, monkeypatch):
    from types import SimpleNamespace
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.common.context import thread_id_for
    from cloud.agents.lamp.graph import _response
    from cloud.esp32 import router, tasks
    from cloud.space.execution import ExecutionContext
    import asyncio
    deadline = time.time() + 60
    original = GraphRun("lamp-child", "session", "按我的选择调光", deadline,
                        agent_id="esp32_desk_led", parent_run_id="parent", trace_id="tr_original")
    model = Model(question("什么颜色？"), AIMessage(content="明白了。"))
    async def child(answer=None):
        return await run_role_graph(GraphRun(**deepcopy(original.__dict__)), model=model,
            tool_schemas={}, build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=lambda *a: pytest.fail("No physical action required"),
            checkpointer=FileCheckpointSaver(), effect_ledger=FileEffectLedger(),
            resume=answer is not None, resume_value=answer)
    FileRunIndex().put_if_absent(original.run_id, original.agent_id, "session",
                               thread_id_for(original.agent_id, "session"))
    first = _response(await child())
    tasks.run_once(original.run_id, ("session", original.agent_id, original.goal), lambda: first)
    calls = []
    def user_loop(answer, unit_id, context, dispatch, **kwargs):
        calls.append(kwargs)
        return _response(asyncio.run(child(answer)))
    monkeypatch.setattr(router._esp32_agent, "get_agent", lambda: SimpleNamespace(run_user_loop=user_loop))
    context = ExecutionContext("session", "admin", True, expires_at=int(deadline))
    req = router.SemanticResumeRequest(message="紫色", clarification_id="lamp-child:1")
    result = await router.resume_lamp_semantic_task(original.agent_id, original.run_id, req, context)
    assert result["result"] == tasks.get(original.run_id, "session")["result"] == "ok"
    again = await router.resume_lamp_semantic_task(original.agent_id, original.run_id, req, context)
    assert again["result"] == "ok" and len(calls) == 1
    assert calls[0]["run_id"] == original.run_id and calls[0]["parent_run_id"] == "parent"


async def test_root_resume_submission_cannot_answer_the_next_question_on_retry(isolated, monkeypatch):
    from cloud.agents.steward import graph
    from cloud.agents.common.context import thread_id_for
    from cloud.space.user_goals import get_goal_registry
    revision = get_goal_registry().advance("session", "root")
    model = Model(question("去哪里？"), question("放哪一边？"), AIMessage(content="明白了。"))
    deadline = time.time() + 60
    async def inner(context, *, llm, resume, supplemental, index):
        if not index.get("root", "session", agent_id="cloud_orchestrator"):
            index.put_if_absent("root", "cloud_orchestrator", "session",
                               thread_id_for("cloud_orchestrator", "session"))
        run = await run_role_graph(GraphRun("root", "session", "原始目标", deadline,
            agent_id="cloud_orchestrator", goal_revision=revision), model=model,
            tool_schemas={}, build_messages=lambda run: [HumanMessage(content=run.goal)],
            execute=lambda *a: pytest.fail("No extra action"), checkpointer=FileCheckpointSaver(),
            effect_ledger=FileEffectLedger(), resume=resume, resume_value=supplemental)
        return {"run_id": run.run_id, "result": run.status, "response": run.response,
                "question": run.question, "steps": run.steps}
    monkeypatch.setattr(graph, "_run_intent_loop", inner)
    context = {"session_id": "session", "event_id": "root", "actor": "admin", "persist": True,
               "space_id": "main", "expires_at": deadline, "goal_revision": revision}
    await graph.run_intent_loop_async(context)
    answer = {**context, "event_id": "answer-1", "resume_run_id": "root"}
    first = await graph.run_intent_loop_async(answer, resume=True, supplemental="客厅")
    retry = await graph.run_intent_loop_async({**answer, "trace_id": "new-signature-trace"},
                                             resume=True, supplemental="客厅")
    assert first["question"] == retry["question"] == "放哪一边？"
    assert model.calls == 2
    conflict = await graph.run_intent_loop_async(answer, resume=True, supplemental="厨房")
    assert conflict["error"] == "resume_submission_conflict" and model.calls == 2
    final = await graph.run_intent_loop_async({**answer, "event_id": "answer-2"},
                                             resume=True, supplemental="左边")
    assert final["result"] == "ok" and model.calls == 3


async def test_root_unconfirmed_resume_submission_only_reads_original_state(isolated, monkeypatch):
    from cloud.agents.steward import graph
    from cloud.agents.common.context import thread_id_for
    async def inner(*args, **kwargs):
        pytest.fail("An ambiguous root resume must not consume another interrupt")
    monkeypatch.setattr(graph, "_run_intent_loop", inner)
    monkeypatch.setattr(graph, "load_run", lambda *a, **k: None)
    context = {"session_id": "session", "event_id": "answer-1", "resume_run_id": "root",
               "actor": "admin", "persist": True, "space_id": "main",
               "expires_at": time.time() + 60, "goal_revision": 0}
    FileEffectLedger().reserve("cloud_orchestrator", thread_id_for("cloud_orchestrator", "session"),
        "root", "resume-intent:answer-1", "resume_intent", {"answer": "客厅", "goal_revision": 0,
            "actor": "admin", "persist": True, "space_id": "main"})
    result = await graph.run_intent_loop_async(context, resume=True, supplemental="客厅")
    assert result["result"] == "unknown" and result["error"] == "resume_submission_unconfirmed"
