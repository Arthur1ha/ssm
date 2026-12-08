"""A person/interaction task invokes Go2's native structured decision phase."""
import json
import time

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.space.execution import ExecutionContext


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
             'ts': now, 'deadline': now + 60, 'goal_revision': 0}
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
                               expires_at=int(now + 60), **binding)
    inputs, actions = [], []

    class Model:
        def with_structured_output(self, schema, *, method):
            assert schema.__name__ == 'ResponseDecision' and method == 'function_calling'
            return self

        async def ainvoke(self, messages):
            inputs.append(messages)
            facts = json.loads(messages[-1].content)
            assert facts['policy']['instructions'] == preference
            assert facts['event']['values'] == values
            assert facts['device']['body_state'] == 'standing'
            assert len(facts['candidates']) == 1
            assert facts['candidates'][0]['teaching_id'] == 'greet'
            return {'choice': choice, 'teaching_id': 'greet' if choice == 'select' else None}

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
    assert len(inputs) == 1
    assert [action for action, _ in actions] == (['Hello'] if choice == 'select' else [])
    if choice != 'select':
        assert result['choice'] == choice and result['skipped']
    replay = await run()
    assert replay['replayed'] and len(inputs) == 1
    assert len(actions) == (1 if choice == 'select' else 0)
