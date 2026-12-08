"""Complete source records support progressively disclosed inputs."""
import json
import time
from copy import deepcopy

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, Field

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import observed_tool_messages, reply_messages, role_messages
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.context_disclosure import read_run_context
from cloud.agents.common.training.model_context import training_view
from cloud.agents.common.training.tools import ListTraining
from cloud.agents.common.training.tools import list_training


def snapshot(count=100):
    return {'unit_id': 'go2', 'cursor': 3, 'catalog': {'hash': 'a' * 64, 'transitions': [
        {'id': 'sit', 'action': 'Sit', 'src': 'standing', 'dst': 'sitting',
         'completion_state': 'sitting',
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
    assert index['catalog']['transitions'][0]['completion_state'] == 'sitting'
    detail = training_view(full, details=True, teaching_id='b_99', transition_ids=['sit'])
    assert detail['behaviors'] == [full['behaviors'][99]]
    assert detail['catalog']['transitions'] == full['catalog']['transitions']
    assert detail['catalog']['hash'] == full['catalog']['hash'] and full == original


@pytest.mark.asyncio
async def test_index_and_exact_queries_preserve_configuration_limits_without_exposing_history():
    source = snapshot(count=1)
    record, = source['behaviors']
    record.update(executable=False, execution_reasons=[{'code': 'capability_changed'}],
                  source_text='private authoring text', history=[{'revision': 1}])
    record['definition']['origins'] = ['user_delegated']
    source['policies'] = [{'policy_id': 'policy', 'name': 'Configured policy',
        'desired_status': 'enabled', 'valid': False,
        'validation_reasons': [{'code': 'candidate_capability_changed'}],
        'definition': {'trigger': {'event_id': 'signal'}, 'mode': 'fixed'}}]
    original = deepcopy(source)
    async def api(*_args, **_kwargs):
        return source
    index = await list_training({'unit_id': 'go2'}, {}, api)
    behavior, = index['behaviors']
    assert behavior['executable'] is False
    assert behavior['execution_reasons'] == record['execution_reasons']
    assert behavior['origins'] == ['user_delegated']
    assert not {'source_text', 'history', 'definition'} & behavior.keys()
    policy, = index['policies']
    assert policy['valid'] is False
    assert policy['validation_reasons'] == source['policies'][0]['validation_reasons']
    detail = await list_training({'unit_id': 'go2', 'teaching_id': record['teaching_id'],
                                  'details': True}, {}, api)
    full, = detail['behaviors']
    assert full['definition'] == record['definition']
    assert full['execution_reasons'] == behavior['execution_reasons']
    assert not {'source_text', 'history'} & full.keys()
    assert source == original


@pytest.mark.parametrize('details', [False, True])
@pytest.mark.parametrize('selector,field,identity', [
    ('teaching_id', 'behaviors', 'teaching_id'), ('policy_id', 'policies', 'policy_id'),
    ('board_id', 'boards', 'board_id'), ('proposal_id', 'proposals', 'proposal_id'),
])
async def test_exact_ids_survive_snapshot_projection_and_ignore_browsing_pagination(details, selector, field, identity):
    source = snapshot()
    for key, id_key in (('policies', 'policy_id'), ('boards', 'board_id'), ('proposals', 'proposal_id')):
        source[key] = [{id_key: 'target', 'name': '完整对象', 'revision': 1,
                        'definition': {'steps': ['真实定义']}, 'desired_status': 'enabled'}]
    target = 'b_99' if field == 'behaviors' else 'target'
    original = deepcopy(source)
    async def api(*_args, **_kwargs):
        return source
    view = await list_training({'unit_id': 'go2', selector: target, 'details': details,
                                'offset': 1000, 'limit': 1}, {}, api)
    assert [row[identity] for row in view[field]] == [target]
    if details and field == 'behaviors':
        assert view[field][0]['definition'] == source[field][99]['definition']
    assert all(view[key] == [] for key in ('behaviors', 'policies', 'boards', 'proposals') if key != field)
    assert view['catalog']['transitions'] == view['catalog']['events'] == []
    assert view['context_page']['missing_ids'] == {field: []}
    assert not any(view['context_page']['has_more'].values())
    assert source == original


def test_unscoped_details_only_returns_index_and_exact_capabilities_report_missing_ids():
    source = snapshot()
    source['catalog']['transitions'].append({'id': 'internal', 'trainable': False,
        'trigger': 'action_completed', 'params_schema': {'type': 'object'}})
    source['catalog']['events'] = [{'id': 'gesture', 'name': '手势识别',
        'params_schema': {'properties': {'gesture': {'enum': ['Closed_Fist']}}}}]
    view = training_view(source, details=True)
    assert view['context_page']['detail'] == 'index'
    assert 'definition' not in view['behaviors'][0]
    assert [row['id'] for row in view['catalog']['transitions']] == ['sit']
    assert 'params_schema' not in view['catalog']['transitions'][0]
    assert view['catalog']['events'] == [{'id': 'gesture', 'name': '手势识别'}]
    detail = training_view(source, details=True, offset=1000, limit=1,
        transition_ids=['sit', 'internal', 'missing'], event_ids=['gesture', 'absent'])
    assert detail['catalog']['transitions'] == source['catalog']['transitions']
    assert detail['catalog']['events'] == source['catalog']['events']
    assert detail['behaviors'] == []
    assert detail['context_page']['missing_ids'] == {'transitions': ['missing'], 'events': ['absent']}


@pytest.mark.asyncio
@pytest.mark.parametrize('agent_id', ['cloud_orchestrator', 'esp32_desk_led', 'go2'])
async def test_large_capability_queries_are_retrievable_without_replaying_every_copy(agent_id, tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    view = training_view(snapshot(count=0), details=True, transition_ids=['sit'])
    view['catalog']['events'] = [
        {'id': 'vision.hand_gesture', 'available': True,
         'params_schema': {'properties': {'gesture': {'enum': ['Closed_Fist']}}}},
        {'id': 'vision.body_posture', 'available': True,
         'params_schema': {'properties': {'posture': {'enum': ['crouching']}}}},
    ]
    inputs, executed = [], []
    class Model(JsonReplyModel):
        def bind_tools(self, *_a, **_k): return self
        async def ainvoke(self, messages):
            inputs.append(messages)
            if len(inputs) <= 11:
                return AIMessage(content='', tool_calls=[{'name': 'list_training',
                    'args': {'unit_id': 'go2', 'details': True}, 'id': 'query_' + str(len(inputs))}])
            return AIMessage(content='已查到下蹲和握拳的能力定义。')
    async def execute(name, args, step_id):
        executed.append(step_id)
        return {'result': 'ok', 'result_kind': 'query', **view}
    current = GraphRun('queries', 'session', '我蹲下你就坐下，我握拳你就站起来',
                       time.time() + 60, agent_id=agent_id)
    await run_role_graph(current, model=Model(), tool_schemas={'list_training': ListTraining},
        effectful=lambda _: False, build_messages=lambda run: role_messages('以真实事实回应', run.goal),
        execute=execute, checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and len(executed) == len(current.steps) == 11
    for turn, messages in enumerate(inputs):
        receipts = [message for message in messages if isinstance(message, ToolMessage)]
        assert len(receipts) == (1 if turn else 0)
        if turn:
            assert receipts[0].tool_call_id == 'query_' + str(turn)
            assert json.loads(receipts[0].content)['catalog'] == view['catalog']
        if turn > 1:
            assert any('run_context' in str(message.content) for message in messages)
    assert all(step['result']['catalog'] == view['catalog'] for step in current.steps)
    page = read_run_context(current.steps, {'step_id': 'query_1', 'pointer': '/catalog/events'})
    assert not page['has_more'] and json.loads(page['chunk']) == view['catalog']['events']


def test_large_receipts_and_arguments_keep_every_native_pair_and_original_data():
    steps = [{'step_id': 'physical', 'tool': 'go2_move', 'effectful': True,
        'params': {'direction': 'forward', 'distance_m': 2},
        'result': {'result': 'unknown', 'task_id': 'original-task', 'request_id': 'original-request',
            'run_id': 'original-run', 'tool_results': [{'result': 'unknown', 'task_id': 'child-task'}],
            'raw': 'large detail' * 15000}}]
    steps += [{'step_id': 'query_' + str(i), 'tool': 'read_status', 'effectful': False,
        'params': {}, 'result': {'result': 'ok', 'result_kind': 'query', 'raw': 'x' * 30000}}
        for i in range(12)]
    steps.append({'step_id': 'proposal', 'tool': 'propose_training', 'effectful': True,
        'params': {'behaviors': [{'definition': {'graph': {'nodes': ['完整图' * 2000]}}}],
                   'policies': [{'instructions': '完整约定' * 2000}]},
        'result': {'result': 'error', 'result_kind': 'validation', 'definition': {'steps': ['保留' * 2000]}}})
    original = deepcopy(steps)
    messages = observed_tool_messages(steps)
    assert len(messages) == len(steps) * 2
    for step, call, receipt in zip(steps, messages[::2], messages[1::2]):
        assert call.tool_calls[0]['id'] == receipt.tool_call_id == step['step_id']
        assert call.tool_calls[0]['args'] == step['params']
        assert json.loads(receipt.content) == step['result']
    assert steps == original


def test_closing_keeps_fresh_complete_receipt_and_indexes_every_earlier_step():
    catalog = training_view(snapshot(count=0), details=True, transition_ids=['sit'])['catalog']
    steps = [{'step_id': str(i), 'tool': 'list_training', 'effectful': False,
              'params': {'unit_id': 'go2', 'details': True}, 'model_turn': i,
              'result': {'result': 'ok', 'result_kind': 'query', 'catalog': catalog}}
             for i in range(12)]
    current = GraphRun('closing', 'session', '看到人蹲下，你也坐下，站起时你也站起', time.time() + 60,
        steps=steps, agent_id='go2', model_turn=11)
    messages = reply_messages('依据本次事实回应', current)
    assert any(message.content == current.goal for message in messages)
    receipts = [message for message in messages if isinstance(message, ToolMessage)]
    assert len(receipts) == 1 and receipts[0].tool_call_id == '11'
    assert json.loads(receipts[0].content)['catalog'] == catalog
    assert any('run_context' in str(message.content) for message in messages)
    assert all(step['result']['catalog'] == catalog for step in current.steps)


@pytest.mark.asyncio
async def test_large_required_instructions_and_schema_reach_model_without_local_limit(tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    description = '必需业务约束' * 30000
    instructions = '必要的当前事实' * 30000
    class LargeTool(BaseModel):
        value: str = Field(description=description)
    inputs = []
    class Model(JsonReplyModel):
        def bind_tools(self, declarations, **_kwargs):
            assert declarations[0]['function']['parameters']['properties']['value']['description'] == description
            return self
        async def ainvoke(self, messages):
            inputs.append(messages)
            return AIMessage(content='已读取完整信息。')
    async def execute(*_args):
        pytest.fail('the model chose a direct reply')
    current = GraphRun('large', 'session', '查看当前信息', time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=Model(), tool_schemas={'large': LargeTool},
        build_messages=lambda run: role_messages(instructions, run.goal), execute=execute,
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and not current.steps and len(inputs) == 1
    assert any(instructions in message.content for message in inputs[0])
