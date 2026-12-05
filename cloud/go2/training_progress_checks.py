"""Teaching highlights retain exact observation/step identity through public SSE."""

from copy import deepcopy
import json
from dataclasses import replace
import time

import pytest

from cloud.agents.common.progress_facts import public_process_facts, training_step_facts
from cloud.go2.command_request_checks import device
from cloud.go2.training_event_checks import bound_listener


def training_facts(phase, *, observation=None, result=None):
    record = {'teaching_id': 'owner-sit', 'revision': 2, 'name': '看到主人就坐下',
              'definition': {'reusable': True, 'trigger': None}}
    resolved = {'step_index': 0, 'transition_id': 'sit-from-standing'}
    return training_step_facts(record, resolved, run_id='appearance-one', phase=phase,
                               observation=observation, observation_id='vision.owner_recognized', result=result)


def test_observation_dispatch_receipt_keep_causal_identity_and_original_frame_time(monkeypatch):
    from cloud.api import intents

    broker = intents._EventBroker()
    monkeypatch.setattr(intents, '_events', broker)
    channel = broker.subscribe('viewer')
    observation = {'event_id': 'owner-camera-one', 'id': 'vision.owner_recognized',
                   'frame_id': 17, 'ts': 100, 'values': {'recognized': True},
                   'context': {'private': 'must not escape'}}
    emitted = []
    for phase in ('observation', 'call', 'result'):
        facts = training_facts(phase, observation=observation,
                               result={'result': 'ok', 'body_state': 'sitting'} if phase == 'result' else None)
        emitted.append(intents.publish_agent_event('agent_progress', agent_id='go2',
            session_id='viewer', source='training', device_epoch='connection-one', **facts))
    assert [row['sequence'] for row in emitted] == [0, 1, 2]
    assert len({row['source_event_id'] for row in emitted}) == 3
    for row in emitted:
        assert row['teaching_id'] == 'owner-sit' and row['revision'] == row['version'] == 2
        assert row['transition_id'] == 'sit-from-standing'
        assert row['run_id'] == 'appearance-one' and row['step_id'] == 'appearance-one:0'
        assert row['step_index'] == 0 and row['step_number'] == 1
        assert row['observation_event_id'] == 'owner-camera-one'
        assert row['observation_id'] == 'vision.owner_recognized'
        assert row['frame_id'] == 17 and row['as_of'] == 100
        assert row['observation'] == {'event': 'vision.owner_recognized', 'as_of': 100, 'recognized': True}
        assert row['device_epoch'] == 'connection-one'
        assert 'private' not in json.dumps(row) and 'body_state' not in row.get('public_result', {})
        assert channel.get_nowait() == row
    assert emitted[-1]['public_result'] == {'result': 'ok'}
    assert training_facts('result')['source_event_id'] == emitted[-1]['source_event_id']


@pytest.mark.parametrize('change', [
    {'id': 'vision.person_presence'}, {'event_id': ''}, {'ts': float('nan')},
    {'ts': True}, {'ts': -1},
])
def test_unrelated_or_malformed_optional_observation_never_claims_a_trigger(change):
    observation = {'event_id': 'owner-camera-one', 'id': 'vision.owner_recognized',
                   'frame_id': 17, 'ts': 100, 'values': {'recognized': True}}
    facts = training_facts('call', observation={**observation, **change})
    assert facts['fact_kind'] == 'call' and facts['transition_id'] == 'sit-from-standing'
    assert not {'observation_event_id', 'observation_id', 'observation', 'as_of'} & facts.keys()
    assert public_process_facts(deepcopy(facts)) == facts


@pytest.mark.asyncio
@pytest.mark.parametrize('display_available', [True, False])
async def test_actual_teaching_workflow_publishes_exact_phases_and_survives_display_failure(
        bound_listener, monkeypatch, display_available):
    from cloud.api import intents

    adapter, robot, _, _ = bound_listener
    robot.send_command.return_value = {'result': 'ok', 'confirmation_scope': 'completion'}
    adapter._frame_id = 17
    adapter._frame_ts = time.time()
    published = []

    def publish(kind, **fields):
        assert kind == 'agent_progress'
        if not display_available:
            raise RuntimeError('display unavailable')
        published.append(public_process_facts(fields))

    monkeypatch.setattr(intents, 'publish_agent_event', publish)
    now = time.time()
    context = replace(adapter._context, trigger_mode_epoch=adapter._generation,
                      expires_at=int(now + 5))
    event = {'event_id': 'fresh-appearance', 'kind': 'training_event',
             'ts': now, 'deadline': now + 5}
    await adapter.handle_event(event, context)
    assert adapter.last_result['result'] == 'ok'
    robot.send_command.assert_awaited_once_with('Hello')
    if display_available:
        selection, *behavior_facts = published
        assert selection['result_kind'] == 'response_selection'
        assert selection['response_policy_id'] == 'person-greeting'
        assert [item['fact_kind'] for item in behavior_facts] == ['observation', 'call', 'result', 'result']
        assert [item['sequence'] for item in behavior_facts] == [0, 1, 2, 4]
        assert published[-1]['public_result']['training_run_finished'] is True
        assert published[-1]['public_result']['step_count'] == published[-1]['public_result']['total_steps'] == 1
        assert {item['observation_event_id'] for item in behavior_facts} == {'fresh-appearance'}
        assert {item['frame_id'] for item in behavior_facts} == {17}
        assert len({item['transition_id'] for item in behavior_facts}) == 1
        assert len({item['run_id'] for item in behavior_facts}) == 1
    await adapter.handle_event(event, context)
    assert robot.send_command.await_count == 1
    if display_available:
        assert len([item for item in published if item['result_kind'] == 'training']) == 4
        assert published[-1]['event_id'] == published[0]['event_id']
    else:
        assert published == []


@pytest.mark.asyncio
@pytest.mark.parametrize('takeover', [False, True])
async def test_appearance_starts_whole_chain_but_explicit_takeover_still_revokes(
        bound_listener, monkeypatch, tmp_path, takeover):
    from cloud.api import intents
    from cloud.go2 import training_events as events
    from cloud.go2.observation_refresh_checks import saved_behavior
    from cloud.observability import logging_config

    monkeypatch.setattr(logging_config, '_event_log_dir', tmp_path)
    adapter, robot, _, fixture = bound_listener
    saved_behavior(fixture, ['Hello', 'Sit'])
    published = []
    monkeypatch.setattr(intents, 'publish_agent_event',
                        lambda _kind, **fields: published.append(public_process_facts(fields)))

    async def execute(command):
        if command == 'Hello':
            events._ObservationTeachingListener.on_vision_frame(adapter, {
                'frame_id': 18, 'ts': time.time(), 'persons': {'detected': False}})
            adapter._frame_ts = time.time() - 10
            if takeover:
                adapter.interrupt()
        elif command == 'Sit':
            robot.runtime.body('sitting', confirmation='observed')
        return {'result': 'ok', 'confirmation_scope': 'completion'}

    robot.send_command.side_effect = execute
    adapter._frame_id = 17
    adapter._frame_ts = time.time() - .1
    now = time.time()
    context = replace(adapter._context, trigger_mode_epoch=adapter._generation,
                      expires_at=int(now + 30))
    await adapter.handle_event({'event_id': 'whole-chain', 'kind': 'training_event',
                                'ts': now, 'deadline': now + 30}, context)
    assert [call.args[0] for call in robot.send_command.await_args_list] == (
        ['Hello'] if takeover else ['Hello', 'Sit'])
    assert adapter.last_result['step_count'] == (1 if takeover else 2)
    assert adapter.last_result['result'] == ('blocked' if takeover else 'ok')
    final = published[-1]['public_result']
    assert final['training_run_finished'] is True and final['total_steps'] == 2
    assert final['step_count'] == (1 if takeover else 2)
    if takeover:
        assert final['error'] == 'training_interrupted'
        assert final['step_index'] == 1
