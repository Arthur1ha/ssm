"""Working-set bounds preserve conversation, execution identity and full storage."""
import json
import time
from copy import deepcopy

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, Field

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import observed_tool_messages, reply_messages, role_messages
from cloud.agents.common.model_context import ContextBudgetExceeded, prepare_messages, token_count
from cloud.agents.common.replies import finalize_reply
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.training.model_context import training_view
from cloud.agents.common.training.tools import ListTraining


def snapshot(count=100):
    return {'unit_id': 'go2', 'cursor': 3, 'catalog': {'hash': 'a' * 64, 'transitions': [
        {'id': 'sit', 'action': 'Sit', 'src': 'standing', 'dst': 'sitting',
         'params_schema': {'description': '完整参数' * 4000}}], 'events': []},
        'behaviors': [{'teaching_id': 'b_' + str(index), 'revision': 2, 'name': '行为' + str(index),
            'definition': {'graph': {'nodes': ['完整图' * 1000]}}, 'desired_status': 'enabled'}
            for index in range(count)], 'policies': [], 'proposals': []}


def test_indexes_page_large_teachings_and_exact_detail_remains_retrievable():
    full = snapshot()
    original = deepcopy(full)
    index = training_view(full)
    assert len(index['behaviors']) == 20 and 'definition' not in index['behaviors'][0]
    assert index['context_page']['has_more']['behaviors']
    assert 'params_schema' not in index['catalog']['transitions'][0]
    detail = training_view(full, details=True, teaching_id='b_99', transition_ids=['sit'])
    assert detail['behaviors'] == [full['behaviors'][99]]
    assert detail['catalog']['transitions'] == full['catalog']['transitions']
    assert detail['catalog']['hash'] == full['catalog']['hash'] and full == original


@pytest.mark.asyncio
@pytest.mark.parametrize('agent_id', ['cloud_orchestrator', 'esp32_desk_led', 'go2'])
async def test_repeated_queries_do_not_expand_each_roles_model_input(agent_id, tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    view = training_view(snapshot())
    inputs, executed = [], []
    class Model(JsonReplyModel):
        def bind_tools(self, *_a, **_k): return self
        async def ainvoke(self, messages):
            inputs.append(messages)
            if len(inputs) <= 8:
                return AIMessage(content='', tool_calls=[{'name': 'list_training',
                    'args': {'unit_id': 'go2'}, 'id': 'query_' + str(len(inputs))}])
            return AIMessage(content='已查到当前教导。')
    async def execute(name, args, step_id):
        executed.append(step_id)
        return {'result': 'ok', 'result_kind': 'query', **view}
    current = GraphRun('repeat', 'session', '查看当前教导', time.time() + 60, agent_id=agent_id)
    await run_role_graph(current, model=Model(), tool_schemas={'list_training': ListTraining},
        effectful=lambda _: False, build_messages=lambda run: role_messages('以真实事实回应', run.goal),
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and len(executed) == len(current.steps) == 8
    assert token_count(inputs[-1]) <= token_count(inputs[1]) + 100
    assert len([message for message in inputs[-1] if isinstance(message, ToolMessage)]) == 1


def test_compaction_keeps_unknown_nested_ids_and_native_pairs_without_changing_receipts():
    steps = [{'step_id': 'physical', 'tool': 'go2_move', 'effectful': True,
        'params': {'direction': 'forward', 'distance_m': 2},
        'result': {'result': 'unknown', 'task_id': 'original-task', 'request_id': 'original-request',
            'run_id': 'original-run', 'tool_results': [{'result': 'unknown', 'task_id': 'child-task'}],
            'raw': 'large detail' * 15000}}]
    steps += [{'step_id': 'query_' + str(i), 'tool': 'read_status', 'effectful': False,
        'params': {}, 'result': {'result': 'ok', 'result_kind': 'query', 'ts': i, 'raw': 'x' * 30000}}
        for i in range(12)]
    original = deepcopy(steps)
    messages = observed_tool_messages(steps)
    for call, receipt in zip(messages[::2], messages[1::2]):
        assert call.tool_calls[0]['id'] == receipt.tool_call_id
    physical = json.loads(next(message.content for message in messages
        if isinstance(message, ToolMessage) and message.tool_call_id == 'physical'))
    assert physical['result'] == 'unknown' and physical['task_id'] == 'original-task'
    assert physical['request_id'] == 'original-request' and physical['run_id'] == 'original-run'
    assert physical['tool_results'][0]['task_id'] == 'child-task'
    assert token_count(messages) < 6000 and steps == original


def test_closing_has_same_bounded_pairs_and_preserves_original_request():
    steps = [{'step_id': str(i), 'tool': 'read_status', 'effectful': False, 'params': {},
              'result': {'result': 'ok', 'result_kind': 'query', 'raw': 'x' * 20000}}
             for i in range(30)]
    current = GraphRun('closing', 'session', '看到人蹲下，你也坐下，站起时你也站起', time.time() + 60,
        steps=steps, agent_id='go2')
    messages = reply_messages('依据本次事实回应', current)
    assert any(message.content == current.goal for message in messages)
    assert token_count(messages) < 8000 and len(current.steps) == 30


def test_budget_drops_old_dialogue_but_never_the_current_goal_or_fresh_identity(monkeypatch):
    monkeypatch.setenv('SSM_MODEL_INPUT_TOKENS', '1024')
    current = HumanMessage(content='记住呀', id='current:user')
    identity = HumanMessage(name='context', content='当前可信身份尚未确认')
    messages = [SystemMessage(content='只依据当前事实'), *[
        message for i in range(8) for message in (
            HumanMessage(content='旧对话' * 100, id=f'old_{i}:user'),
            AIMessage(content='旧回答' * 100, id=f'old_{i}:assistant'))], identity, current]
    projected = prepare_messages(messages, run_id='current')
    assert current in projected and identity in projected and token_count(projected) <= 1024
    with pytest.raises(ContextBudgetExceeded):
        prepare_messages([SystemMessage(content='必要条件' * 4000), current], run_id='current')


@pytest.mark.asyncio
async def test_tool_schemas_count_toward_budget_and_oversized_input_never_dispatches(tmp_path, monkeypatch):
    monkeypatch.setenv('SSM_MODEL_INPUT_TOKENS', '1024')
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    class LargeTool(BaseModel):
        value: str = Field(description='必需业务约束' * 3000)
    class Model(JsonReplyModel):
        def bind_tools(self, *_a, **_k): return self
        async def ainvoke(self, _messages): pytest.fail('oversized input must not reach model')
    current = GraphRun('budget', 'session', '做这个动作', time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=Model(), tool_schemas={'large': LargeTool},
        build_messages=lambda run: role_messages('职责', run.goal),
        execute=lambda *a: pytest.fail('must not dispatch'),
        finalize=lambda run: finalize_reply(run, model=None, instructions='回复'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'blocked' and not current.steps
    assert '超过上下文预算' in current.response
