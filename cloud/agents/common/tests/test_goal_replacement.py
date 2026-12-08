"""A fresh trusted goal retires a paused dialogue without replaying effects."""

import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import role_messages
from cloud.agents.common.run_index import FileRunIndex
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.views import load_run
from cloud.space.user_goals import get_goal_registry


class Model(JsonReplyModel):
    def __init__(self, text, question=False):
        self.text, self.question = text, question

    def bind_tools(self, *_args, **_kwargs):
        return self

    async def ainvoke(self, _messages):
        import json
        return AIMessage(content=json.dumps({
            'kind': 'question' if self.question else 'final', 'text': self.text}, ensure_ascii=False))


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key, name in [('SSM_CHECKPOINT_DIR', 'checkpoints'), ('SSM_RUN_INDEX_DIR', 'index'),
                      ('SSM_EFFECT_LEDGER_DIR', 'effects'), ('SSM_USER_GOALS_DIR', 'goals'),
                      ('SSM_MEMORY_DIR', 'memory'), ('SSM_TRAINING_DIR', 'training')]:
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    return FileCheckpointSaver(), FileRunIndex(), FileEffectLedger()


async def pause(role, isolated):
    saver, index, ledger = isolated
    revision = get_goal_registry().advance('session', 'old')
    index.put_if_absent('old', role, 'session', thread_id_for(role, 'session'))
    current = GraphRun('old', 'session', '原始目标', time.time() + 60,
        agent_id=role, origin_kind='user_delegated', goal_revision=revision)
    current.steps = [{'step_id': 'physical-already-done', 'tool': 'physical',
        'params': {}, 'effectful': True, 'dispatch_status': 'observed',
        'result': {'result': 'ok', 'task_id': 'original-physical-id'}}]
    await run_role_graph(current, model=Model('去哪个房间？', question=True), tool_schemas={},
        build_messages=lambda run: role_messages('职责', run.goal), execute=lambda *a: pytest.fail('no dispatch'),
        checkpointer=saver, effect_ledger=ledger)
    assert current.status == 'needs_clarification'
    return current


@pytest.mark.asyncio
async def test_go2_retires_superseded_question_and_preserves_original_receipt(isolated):
    from cloud.agents.go2.run_view import Go2RunView
    saver, index, ledger = isolated
    old = await pause('go2', isolated)
    revision = get_goal_registry().advance('session', 'new')
    view = Go2RunView(checkpointer=saver, index=index)
    assert view.get('old', 'session').status == 'cancelled'
    assert not view.session_busy('new', 'session')
    retired = await view.reconcile_interrupted('session')
    assert retired.status == 'cancelled' and not retired.question and not retired.reply_ready
    assert retired.steps == old.steps
    current = GraphRun('new', 'session', '新的要求', time.time() + 60,
                      agent_id='go2', goal_revision=revision)
    seen = []

    def messages(run):
        seen.append(run.goal)
        return role_messages('职责', run.goal)

    await run_role_graph(current, model=Model('新的目标已接收'), tool_schemas={},
        build_messages=messages, execute=lambda *a: pytest.fail('no dispatch'),
        checkpointer=saver, effect_ledger=ledger)
    assert current.status == 'ok' and seen == ['新的要求']
    assert view.get('old', 'session').steps == old.steps


@pytest.mark.asyncio
async def test_steward_fresh_goal_replaces_superseded_interrupt(isolated, monkeypatch):
    from cloud.agents.steward import graph
    old = await pause('cloud_orchestrator', isolated)
    revision = get_goal_registry().advance('session', 'new')
    monkeypatch.setattr(graph, 'build_messages', lambda run, *_a, **_k: role_messages('职责', run.goal))
    monkeypatch.setattr(graph, 'build_agent_context', lambda *_a, **_k: {})
    monkeypatch.setattr(graph, 'get_profile', lambda: {})
    monkeypatch.setattr(graph, 'emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr(graph.transport, 'do_publish_ui_event', lambda *a, **k: None)

    async def finalize(run, **_kwargs):
        run.reply_ready = True
        return run

    monkeypatch.setattr(graph, 'finalize_steward_reply', finalize)
    result = await graph.run_intent_loop_async({'session_id': 'session', 'event_id': 'new',
        'user_msg': '新的要求', 'goal_revision': revision, 'expires_at': time.time() + 60}, llm=Model('收到新要求'))
    assert result['result'] == 'ok' and result['run_id'] == 'new'
    assert load_run('old', 'session', 'cloud_orchestrator').status == 'cancelled'
    assert load_run('old', 'session', 'cloud_orchestrator').steps == old.steps


def test_lamp_fresh_goal_passes_superseded_wait_gate(isolated, monkeypatch):
    import asyncio
    from cloud.agents.lamp import graph
    from cloud.space.execution import ExecutionContext
    old = asyncio.run(pause('esp32_desk_led', isolated))
    revision = get_goal_registry().advance('session', 'new')
    monkeypatch.setattr(graph, 'decision_messages', lambda run, **_k: role_messages('职责', run.goal))
    monkeypatch.setattr(graph, 'capture_lamp_baseline', lambda *a, **k: None)
    monkeypatch.setattr(graph, 'build_agent_context', lambda *a, **k: {})
    monkeypatch.setattr(graph, 'get_profile', lambda: {})
    monkeypatch.setattr(graph, 'visible_schemas', lambda **_k: {})
    monkeypatch.setattr(graph, 'emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.api.intents.publish_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.lamp.memory.episode.add_dialogue', lambda *a, **k: True)
    agent = SimpleNamespace(mark_user_command=lambda *_: None, _llm=Model('收到新要求'))
    context = ExecutionContext('session', 'visitor', False, expires_at=time.time() + 60,
                               goal_revision=revision)
    result = graph.run_lamp_loop(agent, '新的要求', 'esp32_desk_led', context,
        lambda *a, **k: pytest.fail('no dispatch'), run_id='new', parent_run_id='parent')
    assert result['result'] == 'ok' and result['run_id'] == 'new'
    assert load_run('old', 'session', 'esp32_desk_led').status == 'cancelled'
    assert load_run('old', 'session', 'esp32_desk_led').steps == old.steps
