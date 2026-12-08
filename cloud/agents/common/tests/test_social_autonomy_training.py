"""A person/interaction task invokes Go2's native structured decision phase."""
import json
import time
from types import SimpleNamespace

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.space.execution import ExecutionContext
from langchain_core.messages import AIMessage, ToolMessage


@pytest.mark.parametrize('choice', ['select', 'skip', 'insufficient_information'])
@pytest.mark.parametrize('event_id,values', [
    ('vision.person_presence', {'detected': True}),
    ('vision.hand_gesture', {'gesture': 'Open_Palm'}),
])
async def test_social_task_uses_agent_choice_even_with_one_action(
        behavior_graph, tmp_path, monkeypatch, choice, event_id, values):
    card, catalog, _, session = behavior_graph
    for name in ('SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr('cloud.agents.common.checkpoint.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.observability.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.training.graph_runtime._publish_branch', lambda *a: None)
    trigger = {'event_id': event_id, 'where': values}
    transition = next(row['id'] for row in catalog['transitions']
                      if row['action'] == 'Hello' and row['src'] == 'standing')
    preference = '根据人的繁忙程度和自身状态选择回应；人忙就不打扰，主动互动可挥手，缺少观察时不猜测。'
    goal = '以后看到人根据繁忙程度和自身情况选择打招呼的方式，人忙不要打扰，互动时选择回应'
    session['training_source'] = service.UserText(session['session_id'], goal)
    proposal = service.propose({'unit_id': 'go2', 'capability_hash': catalog['hash'], 'boards': [{
        'name': '自主互动', 'expected_revision': 0,
        'behavior': {'expected_revision': 0, 'name': '自主互动', 'definition': {
            'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
                'entry': 'standing', 'nodes': [{'id': 'standing', 'field': 'body_state', 'value': 'standing'}],
                'transitions': [{'id': 'greet', 'source': 'standing', 'target': 'standing',
                    'trigger': trigger, 'situation': '人适合互动且当前身体状态允许挥手',
                    'steps': [{'transition_ids': [transition]}], 'completion': 'finish'}],
                'decisions': [{'source': 'standing', 'trigger': trigger,
                               'mode': 'agent', 'instructions': preference}]}}},
        'entries': [{'expected_revision': 0, 'name': '自主互动入口',
                     'trigger': trigger, 'entry_node': 'standing'}]}]}, session)
    assert proposal['confirmation_allowed']
    saved = service.confirm(proposal['proposal_id'], 0, session)
    assert len(saved['boards']) == len(saved['behaviors']) == len(saved['policies']) == 1
    # Simulate the executor's successful load, entirely in the temporary store.
    with store.partition_lock('go2', space_id='main', write=True) as data:
        for record in data['records'].values():
            record['loaded_revision'] = record['revision']
    records = store.list_records('go2', space_id='main')
    policy = saved['policies'][0]
    state = {'body_state': 'standing', 'body_telemetry_fresh': True, 'activity_state': 'active',
             'connected': True, 'epoch': 'social-test-connection'}
    now = time.time()
    # The test covers decision/execution, not the five-second event freshness
    # window; model imports and slow CI must not age this simulated occurrence.
    monkeypatch.setattr(time, 'time', lambda: now)
    event = {'id': event_id, 'values': values, 'event_id': 'fresh-social-event',
             'ts': now, 'deadline': now + 30, 'goal_revision': 1}
    response = prepare_response(event, [policy], records, catalog,
                                {'state': state, 'state_fresh': True})
    assert response['matched'] and len(response['candidates']) == 1
    candidate = response['candidates'][0]
    record = next(row for row in records if row['teaching_id'] == candidate['teaching_id'])
    binding = {'response_policy_id': policy['policy_id'], 'response_policy_revision': policy['revision'],
               'response_entry_node': candidate['entry_node'], 'trigger_event': event}
    prepared = {'unit_id': 'go2', 'record': record, 'catalog': catalog,
                'training_ref': record['teaching_id'], 'training_revision': record['revision'], **binding}
    context = ExecutionContext('social-event', 'admin', False, origin_kind='agent_autonomous',
                               expires_at=int(now + 60), goal_revision=1,
                               trigger_mode_epoch=7, trigger_observation_id=event_id, **binding)
    inputs, actions, observations = [], [], []
    robot = SimpleNamespace(is_connected=True, _conn=object(), _odom_session_id='social-camera',
                            state_snapshot=lambda: dict(state))
    worker = SimpleNamespace(_enabled=True, _presence=True, _device_epoch=state['epoch'],
        _frame_ts=now, _generation=7, _observation_generation=0,
        _observation_id=event_id, _observation_values=lambda: dict(values))
    monkeypatch.setattr('cloud.go2.connection.go2', robot)
    monkeypatch.setattr('cloud.go2.training_events.person_teachings',
                        SimpleNamespace(_workers=lambda: (worker,)))
    visual_text = {'select': '人物面向镜头，抬起张开的手掌。',
                   'skip': '人物坐在电脑前，头朝屏幕，手位于键盘附近。',
                   'insufficient_information': '人物被遮挡，无法看清头部朝向或手部动作。'}[choice]

    async def observe(name, params, *, context, **kwargs):
        assert name == 'go2_observe' and context.session_id == 'social-event'
        assert context.goal_revision == 1 and context.training_graph_run_id == 'social-autonomy'
        assert params['question']
        observations.append(params)
        return {'result': 'ok', 'message': visual_text, 'observation': {
            'frame_id': 42, 'captured_at': now, 'camera_session_id': robot._odom_session_id,
            'device_epoch': state['epoch']}}

    monkeypatch.setattr('cloud.go2.tools.executor.execute_tool', observe)

    class Model:
        def with_structured_output(self, schema, *, method):
            assert schema.__name__ == 'ResponseDecision' and method == 'function_calling'
            return self

        async def ainvoke(self, messages):
            inputs.append(messages)
            assert isinstance(messages[-1], ToolMessage)
            assert isinstance(messages[-2], AIMessage)
            call = messages[-2].tool_calls[0]
            assert call['name'] == 'go2_observe' and call['id'] == messages[-1].tool_call_id
            receipt = json.loads(messages[-1].content)
            assert receipt['message'] == visual_text and receipt['observation']['frame_id'] == 42
            facts = json.loads(messages[-3].content)
            assert facts['policy']['instructions'] == preference
            assert facts['event']['values'] == values
            assert facts['device']['body_state'] == 'standing'
            assert len(facts['candidates']) == 1
            assert facts['candidates'][0]['teaching_id'] == 'greet'
            # The result depends on the actual observation supplied to the
            # model, rather than a model-independent event/keyword shortcut.
            observed = receipt['message']
            answer = ('select' if '张开的手掌' in observed else
                      'skip' if '键盘' in observed else 'insufficient_information')
            return {'choice': answer, 'teaching_id': 'greet' if answer == 'select' else None}

    monkeypatch.setattr('cloud.go2.models.get_text_llm', lambda: Model())

    async def execute(action, params, trusted, request_id):
        check = service.evaluate_execution(card, state, action, params, trusted, records,
                                            lambda *a: (True, None), response_policies=[policy])
        assert check['allowed'], check
        actions.append((action, request_id))
        return {'result': 'ok'}

    async def run():
        return await run_training_workflow(prepared, context, run_id='social-autonomy',
            snapshot=lambda: state, execute=execute, decision_space=lambda: {})

    result = await run()
    assert result['result'] == 'ok' and result['behavior_graph_finished'], result
    assert len(inputs) == len(observations) == 1
    assert [action for action, _ in actions] == (['Hello'] if choice == 'select' else [])
    if choice != 'select':
        assert result['choice'] == choice and result['skipped']
    replay = await run()
    assert replay['replayed'] and len(inputs) == len(observations) == 1
    assert len(actions) == (1 if choice == 'select' else 0)
