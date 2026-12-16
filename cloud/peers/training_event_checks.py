"""Single-entry peer teaching integration with isolated stores and fake devices."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from inspect import isawaitable
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import HumanMessage, SystemMessage
import pytest

from cloud.agents.common.training import catalog as catalogs, service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.tools import prepare_training_application
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.runtime import response_run_id
from cloud.cards.builder import build_card_from_manifest
from cloud.go2.card import _build_go2_card
from cloud.peers.inbound import handle_api_peer_message
from cloud.peers.messaging import AgentMessenger
from cloud.peers.turns import current_peer_turn, peer_message_event
from cloud.space.execution import ExecutionContext
from edge.lamp_contract import FSM_VERSION


LAMP, DOG = 'esp32_desk_led', 'go2'


def message(**changes):
    now = time.time()
    return {'kind': 'message', 'message_id': 'msg_original', 'conversation_id': 'msg_original',
            'sender': DOG, 'target': LAMP, 'content': '请帮我提醒一下', 'deadline': now + 60,
            '_received_at': now, 'round': 1, 'reply_kind': 'reply', **changes}


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    for name in ('SSM_CHECKPOINT_DIR', 'SSM_RUN_INDEX_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_TRAINING_DIR', 'SSM_USER_GOALS_DIR', 'SPACE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv('SSM_MQTT_SIGNING_SECRET', 'peer-training-integration-test-secret')
    monkeypatch.setattr('cloud.space.activity.get_activity_store', lambda: SimpleNamespace(current=lambda **_kwargs: None))
    monkeypatch.setattr('cloud.api.intents.publish_agent_event', Mock())


@pytest.fixture
def teachings(isolated, monkeypatch):
    lamp = build_card_from_manifest({'unit_id': LAMP, 'name': '灯', 'firmware_ver': 'test',
        'agent_type': 'actuator', 'fsm_version': FSM_VERSION,
        'capabilities': [{'action': action} for action in ('SET_STEADY', 'TURN_OFF', 'BLINK')]})
    cards = {LAMP: lamp, DOG: _build_go2_card()}
    sources = {unit_id: catalog_for(card, source_cards=cards)['event_sources']
               for unit_id, card in cards.items()}
    monkeypatch.setattr(catalogs, 'event_sources_for', lambda card, *_args: deepcopy(sources[card['unit_id']]))
    monkeypatch.setattr(service, '_target', lambda unit_id, _space: cards[unit_id])
    monkeypatch.setattr(service, '_targets', lambda _space: cards)
    monkeypatch.setattr(service, 'load_runtime', lambda *_args: True)
    records = {}
    for unit_id, action, state, params, source in (
            (LAMP, 'BLINK', 'OFF', {'r': 255, 'g': 0, 'b': 0, 'count': 3}, DOG),
            (DOG, 'Hello', 'standing', {}, LAMP)):
        catalog = catalog_for(cards[unit_id])
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == state)
        definition = {'steps': [{'transition_ids': [edge['id']], 'conditions': [], 'defaults': params,
                                'goal_state': None}], 'origins': ['agent_autonomous'],
                      'reusable': True, 'cooldown_s': None, 'situation': None, 'trigger': None}
        record = store.commit({'schema_version': 2, 'unit_id': unit_id, 'space_id': 'main',
            'teaching_id': 'behavior_' + unit_id, 'name': '提醒行为', 'source_text': '保存提醒行为',
            'revision': 1, 'loaded_revision': None, 'desired_status': 'enabled', 'history': [],
            'created_at': 0, 'updated_at': 0, 'capability_hash': catalog['hash'], 'definition': definition},
            expected_revision=0, proposal_id='fixture_' + unit_id)
        responses.save({'unit_id': unit_id, 'expected_revision': 0, 'capability_hash': catalog['hash'],
            'name': '收到同伴消息时提醒', 'definition': {
                'trigger': {'event_id': 'peer.message', 'where': {'source_unit_id': source}},
                'mode': 'fixed', 'candidates': [{'teaching_id': record['teaching_id'], 'revision': 1}]}},
            {'session_id': 'peer-policy-editor', 'actor': 'admin', 'space_id': 'main',
             'expires_at': time.time() + 300})
        with store.partition_lock(unit_id, space_id='main', write=True) as data:
            data['records'][record['teaching_id']]['loaded_revision'] = 1
        records[unit_id] = store.list_records(unit_id, space_id='main')[0]
    return cards, records


@pytest.mark.parametrize('changes', [
    {'reply_to': 'prior'}, {'interaction_kind': 'game_invite', 'game_id': 'color_hunt'},
    {'game_instance_id': 'old_game'}, {'kind': 'received'}, {'kind': 'progress'}, {'kind': 'result'},
    {'deadline': 1},
])
def test_only_original_ordinary_message_can_supply_teaching_occurrence(changes):
    assert peer_message_event(message(**changes)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('role', [LAMP, DOG])
async def test_peer_application_uses_original_source_and_rejects_reinterpretation(teachings, role):
    cards, records = teachings
    source = DOG if role == LAMP else LAMP
    incoming = message(sender=source, target=role)
    policy = responses.list_policies(role)[0]
    occurrence = {**peer_message_event(incoming), 'goal_revision': 0}
    context = ExecutionContext('peer_' + incoming['conversation_id'], 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(time.time() + 90),
        trigger_event=occurrence, response_policy_id=policy['policy_id'],
        response_policy_revision=policy['revision'])
    args = {'unit_id': role, 'teaching_id': records[role]['teaching_id'], 'revision': 1, 'overrides': {}}
    prepared = await prepare_training_application(args, context)
    assert prepared['record']['definition'] == records[role]['definition']
    assert prepared['trigger_event']['event_id'] == incoming['message_id']
    assert prepared['response_policy_id'] == policy['policy_id']
    assert prepared['response_policy_revision'] == policy['revision']
    assert context.trigger_ref is None
    assert prepared['record']['definition']['trigger'] is None
    with pytest.raises(ValueError):
        await prepare_training_application({**args, 'overrides': {'count': 9}}, context)

    def admit(trusted):
        with store.partition_lock(role, space_id='main') as data:
            return service.validate_response_application(trusted, records[role], catalog_for(cards[role]),
                data['response_policies'], data['records'])

    assert admit(context)['policy_id'] == policy['policy_id']
    for replacement in (
            peer_message_event({**incoming, 'sender': role}),
            peer_message_event({**incoming, 'reply_to': 'prior'}),
            peer_message_event({**incoming, 'interaction_kind': 'game_invite'})):
        from dataclasses import replace
        with pytest.raises(ValueError):
            admit(replace(context, trigger_event=replacement))
    with pytest.raises(ValueError, match='response_policy_required'):
        await prepare_training_application(args, replace(context, response_policy_id=None,
                                                        response_policy_revision=None))


def test_signed_duplicate_enters_lamp_once_and_explicit_reply_has_no_auto_echo(isolated, monkeypatch):
    published, contexts = [], []
    done = threading.Event()
    mqtt = SimpleNamespace(publish=lambda topic, raw, **_kwargs:
        published.append((topic, raw)) or SimpleNamespace(rc=0))
    messenger = AgentMessenger(mqtt, None, None, {LAMP, DOG}, lambda row:
        (handle_api_peer_message(messenger, row, None), done.set()))
    messenger._allowed = lambda *_args: True

    def original_role(_text, unit_id, context, _dispatch, *, run_id):
        contexts.append(context)
        assert unit_id == LAMP and run_id == context.trigger_event['event_id']
        assert current_peer_turn(messenger, LAMP, DOG) is not None
        sent = messenger.send_message(LAMP, DOG, '提醒已处理')
        assert sent['result'] == 'accepted'
        return {'result': 'ok', 'reply': '不应再自动发送的最终文字'}

    agent = SimpleNamespace(run_user_loop=Mock(side_effect=original_role))
    monkeypatch.setattr('cloud.esp32.service.get_agent', lambda: agent)
    try:
        original = messenger.send_message(DOG, LAMP, '请帮我提醒一下')
        wire = published[-1]
        messenger.handle_message(*wire)
        assert done.wait(2)
        messenger._workers.submit(lambda: None).result()
        messenger.handle_message(*wire)
        messenger._workers.submit(lambda: None).result()
        assert agent.run_user_loop.call_count == 1
        assert contexts[0].trigger_event['source_unit_id'] == DOG
        assert contexts[0].trigger_event['event_id'] == original['message_id']
        replies = [json.loads(raw) for _topic, raw in published
                   if json.loads(raw).get('kind') == 'message' and json.loads(raw).get('sender') == LAMP]
        assert len(replies) == 1 and replies[0]['content'] == '提醒已处理'
        assert replies[0]['reply_to'] == original['message_id']
        assert replies[0]['conversation_id'] == original['conversation_id']
    finally:
        messenger.close()


@pytest.mark.asyncio
async def test_existing_go2_inbox_passes_original_occurrence_to_role_once(isolated, monkeypatch):
    from cloud.go2.mode import free_explore
    drive = free_explore.Drive()
    drive.owner_session_id = 'existing-owner'
    drive._context = ExecutionContext('existing-owner', 'visitor', False, origin_kind='agent_autonomous',
                                      expires_at=int(time.time() + 120))
    monkeypatch.setattr(free_explore, 'go2', SimpleNamespace(is_connected=True))
    monkeypatch.setattr(drive, '_advance_task', AsyncMock(return_value={}))
    messenger = SimpleNamespace(send_progress=Mock(), send_result=Mock(), send_message=Mock())
    incoming = message(sender=LAMP, target=DOG)
    seen = []

    async def original_role(session_id, _text, **kwargs):
        seen.append(kwargs['context'])
        assert session_id == 'peer_' + incoming['conversation_id']
        assert kwargs['run_id'] == incoming['message_id'] and kwargs['publish_reply'] is False
        assert current_peer_turn(messenger, DOG, LAMP) is not None
        return {'result': 'ok', 'response': '已处理'}

    monkeypatch.setattr('cloud.agents.go2.graph.run_go2_loop', original_role)
    await drive._handle_event_owned({'kind': 'peer_message', 'event_id': incoming['message_id'],
        'message_id': incoming['message_id'], 'deadline': incoming['deadline'],
        'message': incoming, 'messenger': messenger, 'decision': {'choice': 'accept'}}, None, None, '')
    assert len(seen) == 1
    assert seen[0].trigger_event == peer_message_event(incoming)
    messenger.send_result.assert_called_once()
    messenger.send_message.assert_called_once()


@pytest.mark.parametrize('role', [LAMP, DOG])
@pytest.mark.parametrize('outcome,explicit', [('ok', False), ('ok', True), ('unknown', False)])
def test_original_role_select_branch_passes_policy_context_to_workflow_once(
        teachings, monkeypatch, role, outcome, explicit):
    from cloud.peers.turns import peer_turn
    from cloud.agents.go2 import graph as dog_graph
    from cloud.agents.lamp import graph as lamp_graph
    from cloud.agents.go2.run_view import Go2RunView
    cards, records = teachings
    record = records[role]
    policy = responses.list_policies(role)[0]
    incoming = message(sender=DOG if role == LAMP else LAMP, target=role)
    occurrence = peer_message_event(incoming)
    context = ExecutionContext('peer_' + incoming['conversation_id'], 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(time.time() + 90), trigger_event=occurrence)
    calls = []
    module = lamp_graph if role == LAMP else dog_graph
    async def close_reply(current, **_kwargs):
        current.response = '我来接话'
        current.reply_ready = True
    closer = AsyncMock(side_effect=close_reply)
    monkeypatch.setattr(module, 'finalize_reply', closer)
    monkeypatch.setattr(module, 'build_agent_context', lambda *_a, **_k: {})
    monkeypatch.setattr('cloud.agents.go2.personality.profile.get_profile', lambda: {'prompt': '机器狗'})
    monkeypatch.setattr(lamp_graph, 'get_profile', lambda: {})

    async def workflow(prepared, trusted, **kwargs):
        calls.append((prepared, trusted, kwargs))
        assert trusted.trigger_ref is None and trusted.trigger_revision is None
        assert trusted.response_policy_id == policy['policy_id']
        assert trusted.response_policy_revision == policy['revision']
        assert trusted.trigger_event == {**occurrence, 'goal_revision': context.goal_revision}
        assert prepared['response_policy_id'] == policy['policy_id']
        return {'result': outcome, 'step_count': 1, 'task_id': 'original-physical-task'}

    async def runner(run, **kwargs):
        messages = kwargs['build_messages'](run)
        if isawaitable(messages):
            messages = await messages
        assert any('"trigger_event"' in str(row.content) and incoming['message_id'] in str(row.content)
                   for row in messages)
        assert kwargs['initial_tool'] == ('select_event_response', {})
        assert 'select_event_response' in kwargs['tool_schemas']
        result = await kwargs['execute']('select_event_response', {}, 'select-saved')
        assert result['result'] == outcome and result['final'] is True
        assert result['response_decision']['teaching_id'] == record['teaching_id']
        assert result['task_id'] == 'original-physical-task'
        run.steps = [{'step_id': 'select-saved', 'tool': 'select_event_response', 'params': {}, 'result': result}]
        run.status, run.reply_ready, run.response = outcome, False, ''
        with peer_turn(object(), incoming) as turn:
            turn.sent = explicit
            await kwargs['finalize'](run)
        assert run.reply_ready and run.response == ('' if explicit else '我来接话')
        assert closer.await_count == int(not explicit)
        return run

    base_messages = lambda *_args, **_kwargs: [SystemMessage(content='测试角色'), HumanMessage(content=incoming['content'])]
    if role == LAMP:
        monkeypatch.setattr(lamp_graph, 'capture_lamp_baseline', lambda *_args, **_kwargs: None)
        monkeypatch.setattr(lamp_graph, 'decision_messages', base_messages)
        monkeypatch.setattr(lamp_graph, 'run_role_graph', runner)
        monkeypatch.setattr(lamp_graph, 'pin_completed_run', lambda *_args, **_kwargs: {})
        monkeypatch.setattr('cloud.agents.lamp.workflows.runtime.run_training_behavior', workflow)
        monkeypatch.setattr(lamp_graph.cards, 'get_registry', lambda: SimpleNamespace(get_card=lambda _unit: cards[LAMP]))
        agent = SimpleNamespace(_llm=object(), _state=SimpleNamespace(actuator_snapshot=lambda: {
            LAMP: {'state': {'ism': 'OFF', '_received_at': time.time()}}}))
        result = lamp_graph.run_lamp_loop(agent, incoming['content'], LAMP,
                                         context, Mock(), run_id=incoming['message_id'])
    else:
        view = Go2RunView()
        monkeypatch.setattr(view, 'pin', lambda *_args: None)
        monkeypatch.setattr(dog_graph, '_view', view)
        monkeypatch.setattr(dog_graph, 'go2', SimpleNamespace(is_connected=True,
            state_snapshot=lambda: {'body_state': 'standing', 'body_telemetry_fresh': True,
                                    'life_state': 'idle'}))
        monkeypatch.setattr('cloud.go2.space_context.prompt_space_context', lambda: '{}')
        monkeypatch.setattr(dog_graph, 'go2_messages', base_messages)
        monkeypatch.setattr(dog_graph, 'get_text_llm', lambda: object())
        monkeypatch.setattr(dog_graph, 'run_role_graph', runner)
        monkeypatch.setattr('cloud.go2.service.run_training_behavior', workflow)
        result = asyncio.run(dog_graph.run_go2_loop(context.session_id, incoming['content'], context=context,
            run_id=incoming['message_id'], publish_reply=False,
            peer_response_owner=('policy', policy['policy_id'], policy['revision'])))
    assert result['result'] == outcome
    assert len(calls) == 1
    assert calls[0][0]['record']['definition'] == record['definition']
    assert calls[0][2]['run_id'] == response_run_id(role, incoming['message_id'])


def _save_message_rule(role, content, *, replace_existing=True):
    original = responses.list_policies(role)[0]
    definition = deepcopy(original['definition'])
    definition['trigger']['where']['content'] = content
    return responses.save({'unit_id': role,
        'policy_id': original['policy_id'] if replace_existing else None,
        'expected_revision': original['revision'] if replace_existing else 0,
        'capability_hash': original['capability_hash'], 'name': '按消息正文提醒',
        'definition': definition}, {'session_id': 'peer-editor', 'actor': 'admin',
                                  'space_id': 'main', 'expires_at': time.time() + 300})['policy']


def test_message_filter_rejects_overlap_and_keeps_exact_text(teachings):
    from cloud.agents.common.training.responses.validation import ResponsePolicyError, match_policy
    with pytest.raises(ResponsePolicyError, match='response_policy_conflict'):
        _save_message_rule(LAMP, '开始', replace_existing=False)
    for invalid in (None, '', ' ', ' 开始', '开始 ', 12, 'a' * 1001):
        with pytest.raises(ResponsePolicyError, match='invalid_response_policy'):
            _save_message_rule(LAMP, invalid)
    first = _save_message_rule(LAMP, '开始 A')
    second = _save_message_rule(LAMP, '开始 a', replace_existing=False)
    rules = responses.list_policies(LAMP)
    for content, policy in [('开始 A', first), ('开始 a', second)]:
        matched = match_policy(peer_message_event(message(content=content)), rules)
        assert matched['policy_id'] == policy['policy_id']
    for content in ('开始', '开始  A', '开始 A！'):
        assert match_policy(peer_message_event(message(content=content)), rules) is None
    assert match_policy(peer_message_event(message(content='开始 A', sender='other')), rules) is None


@pytest.mark.asyncio
async def test_go2_configured_message_enters_original_graph_without_social_veto(teachings, monkeypatch):
    from cloud.go2.activity_context_checks import MemorySaver
    from cloud.go2.mode import free_explore as drive_module
    drive = drive_module.Drive()
    policy = _save_message_rule(DOG, '开始')
    model = Mock()
    model.with_structured_output.return_value.ainvoke = AsyncMock(
        return_value={'choice': 'decline', 'reason': '正在休息'})
    monkeypatch.setattr(drive_module, 'get_profile', lambda: {'revision': 1, 'traits': {}})
    monkeypatch.setattr('cloud.agents.go2.workflows.free_explore.build_agent_context', lambda *_a, **_k: {})
    monkeypatch.setattr(drive_module, 'prompt_space_context', lambda: '{}')
    monkeypatch.setattr(drive_module, 'get_text_llm', lambda: model)
    monkeypatch.setattr(drive_module, 'go2', SimpleNamespace(is_connected=True))
    async def route(content):
        incoming = message(sender=LAMP, target=DOG, content=content)
        return await asyncio.wait_for(drive._decide_event({'kind': 'peer_message', 'message': incoming,
            'event_id': incoming['message_id'], 'content': content, 'deadline': incoming['deadline']},
            saver=MemorySaver()), 5)
    matched = await route('开始')
    assert matched['choice'] == 'accept'
    assert matched['response_owner'] == ('policy', policy['policy_id'], policy['revision'])
    drive.user_interrupt = True
    assert (await route('开始'))['choice'] == 'defer'
    drive.user_interrupt = False
    assert (await route('开始？'))['choice'] == 'decline'
    model.with_structured_output.return_value.ainvoke.assert_awaited_once()
