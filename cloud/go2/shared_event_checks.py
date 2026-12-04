"""Shared events enter the existing Go2 teaching Graph without starting Drive."""
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock
from dataclasses import replace

import pytest

from cloud.go2.command_request_checks import device
from cloud.go2.training_event_checks import bound_listener


@pytest.mark.asyncio
async def test_response_policy_uses_stable_run_and_explicit_admission_without_legacy_fallback(shared_runtime, monkeypatch):
    from cloud.go2.shared_events import handle_shared_event
    from cloud.agents.common.training.responses import runtime as responses, service as policies
    from cloud.agents.common.training import policy as teaching_policy
    env = shared_runtime
    policy = {'policy_id': 'event-choice', 'revision': 3, 'definition': {'mode': 'fixed'}}
    candidate = {'teaching_id': env.record['teaching_id'], 'revision': 1,
                 'transition_id': 'hello', 'situation': ''}
    response = {'matched': True, 'policy': policy, 'candidates': [candidate]}
    monkeypatch.setattr(policies, 'list_policies', lambda *_a, **_k: [policy])
    monkeypatch.setattr(responses, 'prepare_response', lambda *_a, **_k: deepcopy(response))
    monkeypatch.setattr(teaching_policy, 'training_event_candidates', lambda *_a, **_k:
        pytest.fail('A matched response must not also consume the legacy teaching path'))
    result = await handle_shared_event(env.event)
    assert result['result'] == 'ok'
    prepared, context = env.service.run_training_behavior.call_args.args
    assert context.response_policy_id == prepared['response_policy_id'] == 'event-choice'
    assert context.response_policy_revision == prepared['response_policy_revision'] == 3
    assert context.trigger_ref is None and context.trigger_event == env.event
    assert env.service.run_training_behavior.call_args.kwargs['run_id'] == responses.response_run_id('go2', env.event['event_id'])


@pytest.mark.asyncio
async def test_response_skip_does_not_dispatch_behavior_or_fall_back(shared_runtime, monkeypatch):
    from cloud.go2.shared_events import handle_shared_event
    from cloud.agents.common.training.responses import runtime as responses, service as policies
    from cloud.agents.common.training import policy as teaching_policy
    env = shared_runtime
    policy = {'policy_id': 'event-choice', 'revision': 1, 'definition': {'mode': 'fixed'}}
    decision = {'choice': 'skip', 'teaching_id': None, 'reason': 'quiet'}
    response = {'matched': True, 'policy': policy, 'candidates': [], 'decision': decision}
    monkeypatch.setattr(policies, 'list_policies', lambda *_a, **_k: [policy])
    monkeypatch.setattr(responses, 'prepare_response', lambda *_a, **_k: response)
    monkeypatch.setattr(teaching_policy, 'training_event_candidates', lambda *_a, **_k:
        pytest.fail('A policy skip must not invoke the old teaching matcher'))
    env.graph.ainvoke.return_value = {'event_decision': 'decline', 'response_decision': decision}
    result = await handle_shared_event(env.event)
    assert result['matched'] is True and result['response_decision']['choice'] == 'skip'
    env.service.run_training_behavior.assert_not_called()

@pytest.fixture
def shared_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv('GO2_DATA_DIR', str(tmp_path / 'go2'))
    monkeypatch.setenv('SSM_CHECKPOINT_DIR', str(tmp_path / 'checkpoints'))
    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    monkeypatch.setenv('SSM_USER_GOALS_DIR', str(tmp_path / 'goals'))
    from cloud.go2 import service
    from cloud.go2 import connection
    from cloud.go2 import card
    from cloud.go2 import control
    from cloud.go2 import models
    from cloud.go2 import space_context
    from cloud.agents.common import checkpoint
    from cloud.agents.common.training import catalog, policy, store
    from cloud.agents.go2.workflows import free_explore
    from cloud.space import user_goals

    snapshot = {'epoch': 'target_epoch', 'connected': True, 'activity_state': 'active',
                'life_state': 'idle', 'body_state': 'standing', 'body_telemetry_fresh': True,
                'control_mode': 'normal', 'autonomy_mode': 'manual'}
    robot = SimpleNamespace(is_connected=True, state_snapshot=lambda: deepcopy(snapshot),
                            runtime=SimpleNamespace(active_reason=lambda: None))
    monkeypatch.setattr(connection, 'go2', robot)
    monkeypatch.setattr(service, 'drive', SimpleNamespace(
        _user_handoff_in_progress=False, _pending_question_id=None,
        start=lambda **_kwargs: pytest.fail('Shared teaching must not start free exploration')))
    monkeypatch.setattr(service, 'training_behavior_busy', lambda _context: False)
    monkeypatch.setattr(control.control_lease, 'snapshot', lambda: None)
    goals = SimpleNamespace(current=lambda: {'revision': 7}, is_current=lambda value: value == 7)
    monkeypatch.setattr(user_goals, 'get_goal_registry', lambda: goals)
    monkeypatch.setattr(card, '_build_go2_card', lambda: {'unit_id': 'go2'})
    monkeypatch.setattr(service, 'run_training_behavior', AsyncMock(return_value={'result': 'ok'}))
    monkeypatch.setattr('cloud.agents.common.training.service.load_runtime', lambda *_args: True)
    monkeypatch.setattr(catalog, 'catalog_for', lambda _card: {'hash': 'test_catalog'})
    record = {'teaching_id': 'respond_to_lamp', 'revision': 1,
              'definition': {'steps': [{'transition_ids': ['hello']}], 'trigger': {
                  'event_id': 'device.state_changed', 'where': {
                      'source_unit_id': 'lamp', 'state_field': 'ism', 'value': 'ON'}}}}
    monkeypatch.setattr(store, 'list_records', lambda *_args, **_kwargs: [record])
    candidate = {'teaching_id': record['teaching_id'], 'revision': 1,
                 'transition_id': 'hello', 'situation': None}
    matcher = lambda *_args, **_kwargs: [candidate]
    monkeypatch.setattr(policy, 'training_event_candidates', matcher)
    monkeypatch.setattr(models, 'get_text_llm', lambda: pytest.fail('A unique exact match needs no extra model'))
    monkeypatch.setattr(space_context, 'prompt_space_context', lambda: '{}')

    class Saver:
        @asynccontextmanager
        async def async_run_lock(self, _thread_id):
            yield

    monkeypatch.setattr(checkpoint, 'FileCheckpointSaver', Saver)
    graph = SimpleNamespace(ainvoke=AsyncMock(return_value={
        'event_decision': 'accept', 'selected_teaching_id': record['teaching_id']}))
    monkeypatch.setattr(free_explore, 'build_motivation_graph', lambda **_kwargs: graph)
    now = time.time()
    event = {'id': 'device.state_changed', 'event_id': 'lamp-on-event',
             'source_unit_id': 'lamp', 'ts': now, 'deadline': now + 5,
             'values': {'state_field': 'ism', 'value': 'ON'}, 'goal_revision': 7}
    return SimpleNamespace(snapshot=snapshot, robot=robot, service=service,
                           graph=graph, event=event, record=record)


@pytest.mark.asyncio
async def test_shared_event_uses_original_graph_and_exact_teaching_identity(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime
    result = await handle_shared_event(env.event)
    assert result == {'result': 'ok'}
    graph_state = env.graph.ainvoke.call_args.args[0]
    assert graph_state['pending_event']['kind'] == 'training_event'
    assert graph_state['pending_event']['observation']['event_id'] == env.event['event_id']
    prepared, context = env.service.run_training_behavior.call_args.args
    assert prepared['record'] == env.record
    assert prepared['trigger_event'] == env.event
    assert context.trigger_event == env.event
    assert context.trigger_ref == 'respond_to_lamp'
    assert context.trigger_revision == 1
    assert context.goal_revision == 7
    assert context.persist is False and context.actor == 'visitor'
    assert env.snapshot['autonomy_mode'] == 'manual'
    first_run = env.service.run_training_behavior.call_args.kwargs['run_id']
    await handle_shared_event(env.event)
    assert env.service.run_training_behavior.call_args.kwargs['run_id'] == first_run


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'control_mode': 'remote'}, {'activity_state': 'rest'}, {'pending_action': {'command': 'Sit'}},
    {'navigation_active': True}, {'velocity_requested': True}, {'body_telemetry_fresh': False},
    {'life_state': 'play', 'life_task_id': 'someone_else', 'life_owner': 'another_session'},
])
async def test_shared_event_preserves_current_device_admission(shared_runtime, changes):
    from cloud.go2.shared_events import handle_shared_event
    shared_runtime.snapshot.update(changes)
    result = await handle_shared_event(shared_runtime.event)
    assert result['result'] == 'blocked'
    shared_runtime.graph.ainvoke.assert_not_called()
    shared_runtime.service.run_training_behavior.assert_not_called()


@pytest.mark.asyncio
async def test_shared_event_does_not_steal_peer_message_or_expired_goal(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime
    assert (await handle_shared_event({**env.event, 'id': 'peer.message'}))['result'] == 'blocked'
    assert (await handle_shared_event({**env.event, 'goal_revision': 6}))['result'] == 'cancelled'
    assert (await handle_shared_event({**env.event, 'goal_revision': 0}))['error'] == 'shared_event_goal_unbound'
    assert (await handle_shared_event({**env.event, 'deadline': time.time() - 1}))['result'] == 'blocked'
    env.service.run_training_behavior.assert_not_called()


@pytest.mark.asyncio
async def test_timer_enters_only_its_exact_target_and_teaching_revision(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime
    event = {**env.event, 'id': 'system.timer', 'source_unit_id': 'system',
             'target_unit_id': 'go2', 'teaching_id': env.record['teaching_id'], 'teaching_revision': 1}
    assert (await handle_shared_event({**event, 'target_unit_id': 'lamp'}))['result'] == 'blocked'
    assert (await handle_shared_event({**event, 'teaching_revision': 2}))['matched'] is False
    env.service.run_training_behavior.assert_not_called()
    assert (await handle_shared_event(event)) == {'result': 'ok'}
    prepared, context = env.service.run_training_behavior.call_args.args
    assert prepared['trigger_event']['id'] == 'system.timer'
    assert context.trigger_event['teaching_revision'] == 1


@pytest.mark.asyncio
async def test_shared_event_rechecks_takeover_after_arbitration(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime

    async def takeover(*_args, **_kwargs):
        env.snapshot['control_mode'] = 'remote'
        return {'event_decision': 'accept', 'selected_teaching_id': env.record['teaching_id']}

    env.graph.ainvoke.side_effect = takeover
    assert (await handle_shared_event(env.event))['result'] == 'blocked'
    env.service.run_training_behavior.assert_not_called()


@pytest.mark.asyncio
async def test_original_service_lifecycle_keeps_ordered_behavior_cause(bound_listener, monkeypatch, tmp_path):
    from cloud.api import intents
    from cloud.go2.observation_refresh_checks import saved_behavior
    from cloud.observability import logging_config

    monkeypatch.setattr(logging_config, '_event_log_dir', tmp_path)
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *_args, **_kwargs: None)
    adapter, robot, _, fixture = bound_listener
    saved_behavior(fixture, ['Hello', 'Sit'])
    snapshots = []
    robot.runtime._notify = lambda: snapshots.append(robot.runtime.snapshot())

    async def execute(command):
        if command == 'Sit':
            robot.runtime.body('sitting', confirmation='observed')
        return {'result': 'ok', 'confirmation_scope': 'completion'}

    robot.send_command.side_effect = execute
    now = time.time()
    adapter._frame_ts = now
    parent = {'id': 'device.action_started', 'event_id': 'original_lamp_event',
              'source_unit_id': 'lamp', 'ts': now, 'deadline': now + 5,
              'values': {'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}},
              'causal_chain': [{'unit_id': 'lamp', 'action': 'BLINK',
                                'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}]}
    context = replace(adapter._context, trigger_mode_epoch=adapter._generation,
                      expires_at=int(now + 30), trigger_event=parent)
    await adapter.handle_event({'event_id': 'ordered_lifecycle', 'kind': 'training_event',
                                'ts': now, 'deadline': now + 30}, context)
    assert adapter.last_result['result'] == 'ok'
    life = [snapshot for snapshot in snapshots
            if 'life_state' in snapshot['last_transition']['changed_fields']]
    assert life[0]['life_state'] == 'play' and life[-1]['life_state'] == 'idle'
    for snapshot in life:
        cause = snapshot['last_transition']['trigger_event']
        assert cause['event_id'] == 'original_lamp_event'
        assert cause['causal_chain'][0] == parent['causal_chain'][0]
    assert [effect['action'] for effect in life[-1]['last_transition']['trigger_event']['causal_chain']] == [
        'BLINK', 'Hello', 'Sit']
