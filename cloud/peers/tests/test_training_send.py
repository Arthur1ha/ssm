"""An authored message shares the original peer turn and action ledger."""
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.tools import prepare_training_application
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.peers.messaging import AgentMessenger
from cloud.peers.training_event_checks import DOG, LAMP, isolated, teachings  # noqa: F401
from cloud.peers.turns import peer_message_event, peer_turn
from cloud.space.execution import ExecutionContext


@pytest.fixture
def transport(teachings, monkeypatch):
    mqtt = Mock()
    mqtt.publish.return_value = SimpleNamespace(rc=0)
    messenger = AgentMessenger(mqtt, None, None, {DOG, LAMP}, Mock())
    messenger._allowed = Mock(return_value=True)
    monkeypatch.setattr('cloud.api.main.get_agent_messenger', lambda: messenger)
    try:
        yield messenger, mqtt
    finally:
        messenger._workers.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('unit,source,position', [(DOG, LAMP, 'standing'), (LAMP, DOG, 'BLINKING')])
async def test_reply_after_action_once(teachings, transport, unit, source, position):
    cards, records = teachings
    messenger, mqtt = transport
    edge = next(row for row in catalog_for(cards[unit])['transitions']
                if row['action'] == 'send_message' and row['src'] == position)
    ref = records[unit]['teaching_id']
    with store.partition_lock(unit, space_id='main', write=True) as data:
        data['records'][ref]['definition']['steps'].append({
            'transition_ids': [edge['id']], 'defaults': {'target': source, 'content': '准备好了'},
            'conditions': [], 'goal_state': None})
    original = messenger.send_message(source, unit, '请准备')
    messenger.handle_message(*mqtt.publish.call_args.args)
    incoming = messenger._inbound[original['message_id']]
    policy = responses.list_policies(unit)[0]
    ctx = ExecutionContext('peer_' + incoming['conversation_id'], 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(time.time() + 60),
        trigger_event={**peer_message_event(incoming), 'goal_revision': 0},
        response_policy_id=policy['policy_id'], response_policy_revision=1)
    prepared = await prepare_training_application(
        {'unit_id': unit, 'teaching_id': ref, 'revision': 1, 'overrides': {}}, ctx)
    execute = Mock(return_value={'result': 'ok'})
    snapshot = {'connected': True, 'ism': 'OFF', '_received_at': time.time(),
                'life_state': 'idle', 'body_state': 'standing', 'body_telemetry_fresh': True}
    with peer_turn(messenger, incoming) as turn:
        for replay in (False, True):
            result = await run_training_workflow(prepared, ctx, run_id='reply',
                snapshot=lambda: snapshot, execute=execute)
            assert result['result'] == 'ok', result
            assert result.get('replayed', False) is replay
            assert result['steps'][-1]['result']['delivery_status'] == 'sent'
        assert turn.sent
    execute.assert_called_once()
    replies = [row for call in mqtt.publish.call_args_list
               if (row := json.loads(call.args[1])).get('reply_to')]
    assert len(replies) == 1
    assert replies[0]['content'] == '准备好了'
    assert replies[0]['conversation_id'] == replies[0]['reply_to'] == original['message_id']


@pytest.mark.asyncio
@pytest.mark.parametrize('online', [True, False])
async def test_authored_invitation_respects_online_gate_and_stops_on_failure(teachings, transport, online):
    cards, records = teachings
    messenger, mqtt = transport
    messenger._allowed.return_value = online
    edge = next(row for row in catalog_for(cards[DOG])['transitions']
                if row['action'] == 'send_message' and row['src'] == 'standing')
    ref = records[DOG]['teaching_id']
    with store.partition_lock(DOG, space_id='main', write=True) as data:
        record = data['records'][ref]
        record['definition']['origins'].append('user_delegated')
        record['definition']['steps'].insert(0, {
            'transition_ids': [edge['id']], 'defaults': {'target': LAMP, 'content': '一起玩吗？'},
            'conditions': [], 'goal_state': None})
    prepared = {'unit_id': DOG, 'training_ref': ref, 'training_revision': 1, 'record': record}
    context = ExecutionContext('invitation', 'admin', True, expires_at=int(time.time() + 60))
    execute = Mock(return_value={'result': 'ok'})
    result = await run_training_workflow(prepared, context, run_id='invitation',
        snapshot=lambda: {'connected': True, 'body_state': 'standing', 'body_telemetry_fresh': True,
                          'life_state': 'idle'}, execute=execute)
    if online:
        assert result['result'] == 'ok'
        execute.assert_called_once()
        mqtt.publish.assert_called_once()
        sent = json.loads(mqtt.publish.call_args.args[1])
        assert sent['content'] == '一起玩吗？' and sent['target'] == LAMP
        assert not sent['reply_to'] and sent['conversation_id'] == sent['message_id']
    else:
        assert result['error'] == 'target_offline_or_outside_space'
        mqtt.publish.assert_not_called()
        execute.assert_not_called()
