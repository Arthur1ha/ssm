"""A fluent final sentence cannot upgrade an authoritative business outcome."""
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from cloud.agents.common.replies import finalize_reply
from cloud.agents.common.runner import GraphRun


@pytest.mark.asyncio
@pytest.mark.parametrize('agent_id', ['go2', 'esp32_desk_led', 'cloud_orchestrator'])
@pytest.mark.parametrize('draft', ['', '已经记住并完成了，之后会自动执行。'])
@pytest.mark.parametrize('status,tool,result,expected', [
    ('ok', 'propose_training', {'result': 'ok', 'result_kind': 'training_proposal',
        'status': 'pending', 'saved': False}, '尚未确认保存'),
    ('partial', 'go2_sit', {'result': 'blocked', 'reason': 'posture_not_confirmed'}, '未完成'),
    ('unknown', 'go2_sit', {'result': 'unknown', 'task_id': 'original'}, '尚未确认'),
    ('ok', 'propose_training', {'result': 'ok', 'result_kind': 'training_proposal',
        'status': 'blocked'}, '不可确认'),
])
async def test_noncompletion_cannot_become_a_success_claim(
        monkeypatch, agent_id, draft, status, tool, result, expected):
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    current = GraphRun('receipt', 'session', '记住这个要求', time.time() + 30,
        agent_id=agent_id, status=status, decision_draft=draft,
        steps=[{'tool': tool, 'result': deepcopy(result)}])
    original = deepcopy(current.steps)
    model = SimpleNamespace(ainvoke=lambda *_: pytest.fail('receipt must determine this reply'))
    await finalize_reply(current, model=model, instructions='根据真实结果回复')
    assert expected in current.response and '已经记住并完成' not in current.response
    assert current.steps == original and current.status == status
    assert current.reply_source == ('tool_receipt' if status == 'ok' else 'runtime')


@pytest.mark.asyncio
async def test_confirmed_teaching_is_saved_without_claiming_loading_or_execution(monkeypatch):
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    current = GraphRun('confirmed', 'session', '确认', time.time() + 30, status='ok',
        steps=[{'tool': 'propose_training', 'result': {'result': 'ok',
            'result_kind': 'training_proposal', 'confirmed': True}}])
    await finalize_reply(current, model=None, instructions='依据回执回复')
    assert '已确认保存' in current.response and '加载和实际执行以各自回执为准' in current.response
    assert current.reply_source == 'tool_receipt'


@pytest.mark.asyncio
async def test_recovered_validation_does_not_hide_real_success(monkeypatch):
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    current = GraphRun('repaired', 'session', '坐下', time.time() + 30, status='ok',
        decision_draft='坐好了。', steps=[
            {'step_id': 'bad', 'tool': 'go2_sit', 'result': {'result': 'rejected',
                'result_kind': 'validation', 'execution_phase': 'validation', 'dispatched': False}},
            {'step_id': 'good', 'tool': 'go2_sit', 'result': {'result': 'ok'}}])
    await finalize_reply(current, model=None, instructions='依据回执回复')
    assert current.response == '坐好了。' and current.reply_source == 'decision_model'
