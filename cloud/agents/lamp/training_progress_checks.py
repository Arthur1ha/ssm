"""Optional progress publication never owns physical execution or its replay."""
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
import time

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.responses import service as policies
from cloud.agents.lamp.workflows.runtime import run_training_behavior
from cloud.cards.builder import build_card_from_manifest
from cloud.esp32 import physical_tasks
from cloud.esp32.state import ESP32State
from cloud.space.execution import ExecutionContext
from edge.lamp_contract import FSM_VERSION, capabilities


@pytest.mark.asyncio
@pytest.mark.parametrize('graph', [False, True])
@pytest.mark.parametrize('mode', ['manual', 'reactive'])
@pytest.mark.parametrize('change_mode', [False, True])
async def test_progress_failure_preserves_policy_chain_receipts_and_never_redispatches(
        monkeypatch, tmp_path, graph, mode, change_mode, caplog):
    for name in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR', 'SPACE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(physical_tasks, 'PHYSICAL_TASKS_DIR', tmp_path / 'physical')
    card = build_card_from_manifest({'unit_id': 'esp32_desk_led', 'name': '灯',
        'agent_type': 'actuator', 'firmware_ver': 'test', 'fsm_version': FSM_VERSION,
        'capabilities': capabilities()})
    card['online'] = True
    unit_id = card['unit_id']
    monkeypatch.setattr('cloud.cards.registry.get_registry', lambda: SimpleNamespace(
        get_card=lambda unit: card if unit == unit_id else None,
        get_all_cards=lambda: {unit_id: card}))
    monkeypatch.setattr(service, '_targets', lambda _space: {unit_id: card})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    catalog = catalog_for(card)

    def step(action, source, params=None):
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == source)
        return {'transition_ids': [edge['id']], 'defaults': params or {}, 'conditions': []}

    on = step('SET_STEADY', 'OFF', {'r': 10, 'g': 20, 'b': 30, 'brightness': 60})
    off = step('TURN_OFF', 'ON')
    definition = {'origins': ['user_delegated', 'agent_autonomous']}
    if graph:
        definition['graph'] = {'entry': 'start', 'terminals': ['finished'], 'nodes': [
            {'id': 'start', 'field': 'ism', 'value': 'OFF'},
            {'id': 'on', 'field': 'ism', 'value': 'ON'},
            {'id': 'finished', 'field': 'ism', 'value': 'OFF'}], 'transitions': [
                {'id': 'light_on', 'source': 'start', 'target': 'on', 'steps': [on]},
                {'id': 'light_off', 'source': 'on', 'target': 'finished', 'steps': [off]}]}
    else:
        definition['steps'] = [on, off]
    session = {'session_id': 'lamp-editor', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300,
               'training_source': service.UserText('lamp-editor', '声音响起时先亮灯再关灯')}
    trigger = {'event_id': 'sensor.sound_detected', 'where': {'detected': True}}
    if graph:
        definition['graph']['transitions'][0]['trigger'] = trigger
    proposal = service.propose({'unit_id': unit_id, 'capability_hash': catalog['hash'],
        'behaviors': [{'key': 'light', 'operation': 'create', 'name': '亮后关', 'definition': definition}],
        'policies': [] if graph else [{'operation': 'create', 'name': '听到声音时回应', 'definition': {
            'trigger': trigger, 'mode': 'fixed', 'candidates': [{'behavior_key': 'light'}]}}]}, session)
    saved = service.confirm(proposal['proposal_id'], 0, session)
    record, = saved['behaviors']
    policy, = saved['policies']
    service.acknowledge(unit_id, {record['teaching_id']: {
        'revision': record['revision'], 'capability_hash': catalog['hash']}},
        service.ExecutorContext('lamp', 'main'))
    state = ESP32State()
    state.on_agent_msg(unit_id, 'state', {'ism': 'OFF', 'brightness': 100}, received_at=time.time())
    agent = SimpleNamespace(_state=state, _conversation_lock=RLock(), _command_epoch=1,
        _autonomy_epoch=1, _training_behavior_run_id=None, _peer_game_id=None,
        get_autonomy_mode=lambda: 'manual' if agent._autonomy_epoch != 1 else mode,
        _in_user_hold=lambda: False)
    now = time.time()
    occurrence = {'id': 'sensor.sound_detected', 'event_id': 'sound-current',
                  'ts': now, 'deadline': now + 5, 'goal_revision': 0,
                  'values': {'detected': True}}
    context = ExecutionContext('lamp-policy-runtime', 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(now + 120), trigger_event=occurrence,
        trigger_observation_id='sensor.sound_detected', training_run_id='parent-role-run',
        response_policy_id=policy['policy_id'], response_policy_revision=policy['revision'],
        response_entry_node=policy['definition']['candidates'][0].get('entry_node'))
    prepared = {'unit_id': unit_id, 'record': record, 'catalog': catalog,
        'steps': record['definition']['steps'], 'training_ref': record['teaching_id'],
        'training_revision': record['revision'], 'training_overrides': {},
        'response_policy_id': policy['policy_id'], 'response_policy_revision': policy['revision'],
        'response_entry_node': context.response_entry_node,
        'trigger_event': occurrence, 'observation': occurrence}
    publications = []

    def unavailable_progress(event_type, **facts):
        publications.append((event_type, deepcopy(facts)))
        raise RuntimeError('simulated_optional_progress_failure')

    monkeypatch.setattr('cloud.api.intents.publish_agent_event', unavailable_progress)
    dispatches = []

    def dispatch(unit, action, params, trusted, source, *, task_id):
        assert source == 'lamp_training'
        assert trusted.origin_kind == 'agent_autonomous'
        assert agent._command_epoch == 1
        dispatches.append((action, task_id))
        if change_mode and len(dispatches) == 1:
            agent._autonomy_epoch += 1
        state.on_agent_msg(unit, 'state', {'ism': 'ON' if action == 'SET_STEADY' else 'OFF',
                                          'brightness': 100, **params}, received_at=time.time())
        state.store_task_result(task_id, {'result': 'ok'})
        return task_id

    async def run():
        return await run_training_behavior(prepared, context, run_id='lamp-policy-chain',
                                           agent=agent, dispatch=dispatch)

    result = await run()
    assert result['result'] == 'ok', result
    assert [action for action, _ in dispatches] == ['SET_STEADY', 'TURN_OFF']
    assert len({task_id for _, task_id in dispatches}) == 2
    assert agent._training_behavior_run_id is None
    step_facts = [facts for _, facts in publications if facts.get('tool') != 'run_behavior']
    assert [facts['fact_kind'] for facts in step_facts] == ['call', 'result', 'call', 'result']
    assert len({facts['source_event_id'] for facts in step_facts}) == 4
    assert step_facts[0]['step_id'] == step_facts[1]['step_id']
    assert step_facts[2]['step_id'] == step_facts[3]['step_id']
    assert step_facts[0]['step_id'] != step_facts[2]['step_id']
    for facts in step_facts:
        assert facts['teaching_id'] == record['teaching_id'] and facts['version'] == record['revision']
        assert facts['response_policy_id'] == policy['policy_id']
        assert facts['response_policy_revision'] == policy['revision']
        assert facts['observation_event_id'] == occurrence['event_id']
        assert facts['observation_id'] == occurrence['id'] and facts['as_of'] == now
        assert facts['observation']['detected'] is True
        assert facts['parent_run_id'] == ('lamp-policy-chain' if graph else 'parent-role-run')
    if graph:
        closing, = [facts for _, facts in publications if facts.get('tool') == 'run_behavior']
        assert closing['public_result']['training_run_finished'] is True
        assert closing['response_policy_id'] == policy['policy_id']
        assert 'Lamp behavior graph progress unavailable' in caplog.text
    replay = await run()
    assert replay['replayed'] is True
    assert len(dispatches) == 2
    assert all(physical_tasks.get(task_id, unit_id=unit_id, session_id=context.session_id)['result'] == 'ok'
               for _, task_id in dispatches)
    assert store.list_records(unit_id, space_id='main')[0]['definition']['trigger'] is None
    assert 'Lamp training progress unavailable' in caplog.text
