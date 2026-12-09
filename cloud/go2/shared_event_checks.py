"""Shared events enter the existing Go2 teaching Graph without starting Drive."""
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock

import pytest

from cloud.go2.command_request_checks import device
from cloud.go2.training_event_checks import bound_listener


@pytest.mark.asyncio
async def test_response_policy_uses_stable_run_and_explicit_admission_without_legacy_fallback(shared_runtime, monkeypatch):
    from cloud.go2.shared_events import handle_shared_event
    from cloud.agents.common.training.responses import runtime as responses, service as policies
    env = shared_runtime
    policy = {'policy_id': 'event-choice', 'revision': 3, 'definition': {'mode': 'fixed'}}
    candidate = {'teaching_id': env.record['teaching_id'], 'revision': 1,
                 'transition_id': 'hello', 'situation': ''}
    response = {'matched': True, 'policy': policy, 'candidates': [candidate]}
    monkeypatch.setattr(policies, 'list_policies', lambda *_a, **_k: [policy])
    monkeypatch.setattr(responses, 'prepare_response', lambda *_a, **_k: deepcopy(response))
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
    env = shared_runtime
    policy = {'policy_id': 'event-choice', 'revision': 1, 'definition': {'mode': 'fixed'}}
    decision = {'choice': 'skip', 'teaching_id': None, 'reason': 'quiet'}
    response = {'matched': True, 'policy': policy, 'candidates': [], 'decision': decision}
    monkeypatch.setattr(policies, 'list_policies', lambda *_a, **_k: [policy])
    monkeypatch.setattr(responses, 'prepare_response', lambda *_a, **_k: response)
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
    from cloud.agents.common.training import catalog, store
    from cloud.agents.common.training.check_fixtures import person_greeting_fixture
    from cloud.agents.common.training.responses import service as policies
    from cloud.agents.common.training.shared_event_checks import lamp
    from cloud.agents.go2.workflows import free_explore
    from cloud.space import user_goals

    snapshot = {'epoch': 'target_epoch', 'connected': True,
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
    monkeypatch.setattr(service, 'run_training_behavior', AsyncMock(return_value={'result': 'ok'}))
    monkeypatch.setattr('cloud.agents.common.training.service.load_runtime', lambda *_args: True)
    fixture = person_greeting_fixture()
    target = card._build_go2_card()
    current_catalog = catalog.catalog_for(target, source_cards={'lamp': lamp()})
    monkeypatch.setattr(catalog, 'catalog_for', lambda _card: deepcopy(current_catalog))
    record = fixture['records'][0]
    record['teaching_id'] = 'respond_to_lamp'
    policy = fixture['policies'][0]
    policy['policy_id'] = 'lamp-response'
    policy['definition']['trigger'] = {'event_id': 'device.state_changed', 'where': {
        'source_unit_id': 'lamp', 'state_field': 'ism', 'value': 'ON'}}
    policy['definition']['candidates'][0]['teaching_id'] = record['teaching_id']
    monkeypatch.setattr(store, 'list_records', lambda *_args, **_kwargs: [record])
    monkeypatch.setattr(policies, 'list_policies', lambda *_args, **_kwargs: [policy])
    monkeypatch.setattr(models, 'get_text_llm', lambda: pytest.fail('A unique exact match needs no extra model'))
    monkeypatch.setattr(space_context, 'prompt_space_context', lambda: '{}')

    class Saver:
        @asynccontextmanager
        async def async_run_lock(self, _thread_id):
            yield

    monkeypatch.setattr(checkpoint, 'FileCheckpointSaver', Saver)
    graph = SimpleNamespace(ainvoke=AsyncMock(return_value={
        'event_decision': 'accept', 'response_decision': {
            'choice': 'select', 'teaching_id': record['teaching_id']}}))
    monkeypatch.setattr(free_explore, 'build_motivation_graph', lambda **_kwargs: graph)
    now = time.time()
    event = {'id': 'device.state_changed', 'event_id': 'lamp-on-event',
             'source_unit_id': 'lamp', 'ts': now, 'deadline': now + 5,
             'values': {'state_field': 'ism', 'value': 'ON'}, 'goal_revision': 7}
    return SimpleNamespace(snapshot=snapshot, robot=robot, service=service,
                           graph=graph, event=event, record=record, policy=policy)


@pytest.mark.asyncio
async def test_shared_event_uses_original_graph_and_exact_teaching_identity(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime
    result = await handle_shared_event(env.event)
    assert result == {'result': 'ok'}
    graph_state = env.graph.ainvoke.call_args.args[0]
    assert graph_state['pending_event']['kind'] == 'response_policy_event'
    assert graph_state['pending_event']['observation']['event_id'] == env.event['event_id']
    prepared, context = env.service.run_training_behavior.call_args.args
    assert prepared['record'] == env.record
    assert prepared['trigger_event'] == env.event
    assert context.trigger_event == env.event
    assert context.trigger_ref is None and context.trigger_revision is None
    assert context.response_policy_id == 'lamp-response'
    assert context.response_policy_revision == 1
    assert context.goal_revision == 7
    assert context.persist is False and context.actor == 'visitor'
    assert env.snapshot['autonomy_mode'] == 'manual'
    first_run = env.service.run_training_behavior.call_args.kwargs['run_id']
    await handle_shared_event(env.event)
    assert env.service.run_training_behavior.call_args.kwargs['run_id'] == first_run


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['started', 'ended', 'failed', 'cancelled'])
async def test_execution_lifecycle_uses_existing_response_graph(shared_runtime, monkeypatch, phase):
    from cloud.go2.shared_events import handle_shared_event
    env = shared_runtime
    env.event.update(id='device.execution', values={
        'execution_kind': 'behavior', 'execution_id': 'lamp-welcome', 'phase': phase,
        'revision': 2, 'run_id': 'original-lamp-run'})
    env.policy['definition']['trigger'] = {
        'event_id': 'device.execution', 'where': {
            'source_unit_id': 'lamp', 'execution_kind': 'behavior',
            'execution_id': 'lamp-welcome', 'phase': phase}}
    # The shared-runtime fixture isolates the policy selection boundary.
    # Catalog validity and real publication are covered by lifecycle contracts.
    from cloud.agents.common.training.responses import runtime as responses
    response = {'matched': True, 'policy': env.policy, 'candidates': [{
        'teaching_id': env.record['teaching_id'], 'revision': 1,
        'transition_id': 'hello', 'situation': ''}]}
    monkeypatch.setattr(responses, 'prepare_response', lambda *_args, **_kwargs: deepcopy(response))
    assert (await handle_shared_event(env.event))['result'] == 'ok'
    prepared, context = env.service.run_training_behavior.call_args.args
    assert prepared['trigger_event'] == context.trigger_event == env.event
    assert env.graph.ainvoke.call_args.args[0]['pending_event']['observation'] == env.event
    assert env.service.run_training_behavior.call_args.kwargs['run_id'] == responses.response_run_id(
        'go2', env.event['event_id'])


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'control_mode': 'remote'}, {'life_state': 'rest'}, {'pending_action': {'command': 'Sit'}},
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
async def test_timer_enters_only_its_exact_target_and_policy_revision(shared_runtime):
    from cloud.go2.shared_events import handle_shared_event
    from cloud.agents.common.training.timers import timer_event
    env = shared_runtime
    now = time.time()
    env.policy['updated_at'] = now - 60
    env.policy['definition']['trigger'] = {'event_id': 'system.timer', 'where': {
        'kind': 'delay', 'minutes': 1, 'timezone': 'Asia/Shanghai'}}
    event = timer_event(env.policy, now, goal_revision=7)
    assert (await handle_shared_event({**event, 'target_unit_id': 'lamp'}))['result'] == 'blocked'
    assert (await handle_shared_event({**event, 'response_policy_revision': 2}))['matched'] is False
    env.service.run_training_behavior.assert_not_called()
    assert (await handle_shared_event(event)) == {'result': 'ok'}
    prepared, context = env.service.run_training_behavior.call_args.args
    assert prepared['trigger_event']['id'] == 'system.timer'
    assert context.trigger_event['response_policy_revision'] == 1
    assert 'teaching_id' not in context.trigger_event and 'teaching_revision' not in context.trigger_event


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
    from cloud.agents.common.training import catalog, store
    from cloud.agents.common.training.events import event_sources_for
    from cloud.agents.common.training.shared_event_checks import lamp
    from cloud.go2 import connection, service, space_context, models
    from cloud.go2.shared_events import handle_shared_event
    from cloud.go2.observation_refresh_checks import saved_behavior
    from cloud.observability import logging_config
    from cloud.space.user_goals import get_goal_registry

    monkeypatch.setattr(logging_config, '_event_log_dir', tmp_path)
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *_args, **_kwargs: None)
    adapter, robot, _, fixture = bound_listener
    saved_behavior(fixture, ['Hello', 'Sit'])
    monkeypatch.setattr(connection, 'go2', robot)
    monkeypatch.setattr(service, 'drive', SimpleNamespace(
        _user_handoff_in_progress=False, _pending_question_id=None))
    monkeypatch.setattr(space_context, 'prompt_space_context', lambda: '{}')
    monkeypatch.setattr(models, 'get_text_llm', lambda: pytest.fail('A fixed response needs no model'))
    monkeypatch.setattr(catalog, 'event_sources_for',
                        lambda target, _cards=None: event_sources_for(target, {'lamp': lamp()}))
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
              'goal_revision': get_goal_registry().advance('shared-user', 'lamp-response'),
              'values': {'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}},
              'causal_chain': [{'unit_id': 'lamp', 'action': 'BLINK',
                                'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}]}
    with store.partition_lock('go2', space_id='main', write=True) as data:
        policy = next(iter(data['response_policies'].values()))
        policy['definition']['trigger'] = {'event_id': parent['id'], 'where': {
            'source_unit_id': 'lamp', 'action': 'BLINK',
            'params': {'r': 0, 'g': 0, 'b': 255}}}
    result = await handle_shared_event(parent)
    assert result['result'] == 'ok', result
    life = [snapshot for snapshot in snapshots
            if 'life_state' in snapshot['last_transition']['changed_fields']]
    assert life[0]['life_state'] == 'play' and life[-1]['life_state'] == 'idle'
    for snapshot in life:
        cause = snapshot['last_transition']['trigger_event']
        assert cause['event_id'] == 'original_lamp_event'
        assert cause['causal_chain'][0] == parent['causal_chain'][0]
    assert [effect['action'] for effect in life[-1]['last_transition']['trigger_event']['causal_chain']] == [
        'BLINK', 'Hello', 'Sit']
