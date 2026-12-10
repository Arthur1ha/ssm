"""Finite blink successors cross the real lamp boundary with measured state."""
from copy import deepcopy
from types import SimpleNamespace
from threading import RLock
import time

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.board import prepare_saved
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.execution_events import configure_event_sink
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.agents.lamp.workflows.runtime import run_training_behavior
from cloud.esp32.capability_chain_checks import card as lamp_card
from cloud.esp32.state import ESP32State
from cloud.space.execution import ExecutionContext


@pytest.fixture
def lamp_flow(monkeypatch, tmp_path):
    for name in ('SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_CHECKPOINT_DIR',
                 'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    from cloud.esp32 import physical_tasks
    monkeypatch.setattr(physical_tasks, 'PHYSICAL_TASKS_DIR', tmp_path / 'physical')
    monkeypatch.setattr('cloud.agents.common.training.catalog.event_sources_for', lambda *_a, **_k: [])
    card = lamp_card()
    monkeypatch.setattr(service, '_target', lambda *_a: card)
    monkeypatch.setattr(service, '_targets', lambda *_a: {card['unit_id']: card})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    monkeypatch.setattr('cloud.cards.registry.get_registry', lambda: SimpleNamespace(get_card=lambda _: card))
    monkeypatch.setattr('cloud.api.intents.publish_agent_event', lambda *_a, **_k: None)
    events = []
    configure_event_sink(lambda rows: events.extend(deepcopy(rows)))
    try:
        yield SimpleNamespace(card=card, catalog=catalog_for(card), events=events)
    finally:
        configure_event_sink(None)


def saved_flow(env, start='OFF', *, chain=False, count=3):
    def step(action, source, params):
        edge = next(edge for edge in env.catalog['transitions'] if edge['action'] == action and edge['src'] == source)
        return {'transition_ids': [edge['id']], 'defaults': params}
    flash = step('BLINK', start, {'count': count})
    steady = step('SET_STEADY', 'BLINKING', {'r': 160, 'g': 0, 'b': 255})
    definition = {'origins': ['user_delegated'], 'reusable': True, 'steps': [flash, steady]} if chain else {
        'origins': ['user_delegated'], 'graph': {'entry': start.lower(), 'entries': ['on' if start == 'OFF' else 'off'],
            'terminals': [], 'nodes': [{'id': key.lower(), 'field': 'ism', 'value': key} for key in ('OFF', 'ON', 'BLINKING')],
            'transitions': [{'id': 'flash_' + source.lower(), 'source': source.lower(), 'target': 'blinking',
                'trigger': None, 'steps': [step('BLINK', source, {'count': count})]} for source in ('OFF', 'ON')] + [
                {'id': 'purple', 'source': 'blinking', 'target': 'on', 'trigger': None,
                 'completion': 'finish', 'steps': [steady]}]}}
    record = store.commit({'schema_version': 2, 'unit_id': env.card['unit_id'], 'space_id': 'main',
        'teaching_id': 'welcome-lamp', 'revision': 1, 'name': '迎宾紫灯', 'source_text': 'fixture',
        'definition': validate_definition(definition, env.catalog), 'desired_status': 'enabled',
        'capability_hash': env.catalog['hash'], 'loaded_revision': 1, 'history': [], 'created_at': 0, 'updated_at': 0},
        expected_revision=0, proposal_id='finite-fixture')
    context = ExecutionContext('lamp-user', 'admin', False, expires_at=int(time.time() + 300))
    return prepare_saved({'teaching_id': record['teaching_id'], 'revision': 1}, env.card, context), context


@pytest.mark.asyncio
@pytest.mark.parametrize('start', ['OFF', 'ON'])
@pytest.mark.parametrize('chain', [False, True])
@pytest.mark.parametrize('count', [0, 3])
async def test_finite_blink_then_purple_uses_real_restored_source_and_original_tasks(lamp_flow, start, chain, count):
    env = lamp_flow
    prepared, context = saved_flow(env, start, chain=chain, count=count)
    state = ESP32State()
    last_on = {'r': 255, 'g': 255, 'b': 255, 'brightness': 30}
    state.on_agent_msg(env.card['unit_id'], 'state', {'ism': start, 'brightness': 30,
        'last_on': last_on}, received_at=time.time())
    calls = []
    agent = SimpleNamespace(_state=state, _conversation_lock=RLock(), _in_user_hold=lambda: False,
                            get_autonomy_mode=lambda: 'manual')
    def dispatch(unit, action, params, trusted, source, *, task_id):
        calls.append((action, deepcopy(params), task_id))
        if action == 'SET_STEADY':
            assert state.actuator_snapshot()[unit]['state']['ism'] == (start if count else 'BLINKING')
            assert not any(event['values']['phase'] == 'ended' for event in env.events)
        state.on_agent_msg(unit, 'state', {'ism': (start if count else 'BLINKING') if action == 'BLINK' else 'ON',
            'brightness': 30, 'last_on': last_on,
            **(params if action == 'SET_STEADY' else {})}, received_at=time.time())
        state.store_task_result(task_id, {'result': 'ok', 'confirmation_scope': 'completion'})
        return task_id
    result = await run_training_behavior(prepared, context, run_id='finite-purple', agent=agent, dispatch=dispatch)
    assert result['result'] == 'ok', repr(result)
    assert [call[0] for call in calls] == ['BLINK', 'SET_STEADY']
    assert calls[-1][1] == {'r': 160, 'g': 0, 'b': 255}
    steady_id = next(edge['id'] for edge in env.catalog['transitions'] if edge['action'] == 'SET_STEADY' and edge['src'] == (start if count else 'BLINKING'))
    assert result['steps'][-1]['transition_id'] == steady_id
    assert [event['values']['phase'] for event in env.events] == ['started', 'ended']
    assert (await run_training_behavior(prepared, context, run_id='finite-purple', agent=agent, dispatch=dispatch))['replayed']
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('chain', [False, True])
@pytest.mark.parametrize('outcome,observed,scope,age', [
    ('accepted', 'OFF', None, 0), ('accepted', 'BLINKING', None, 0),
    ('executing', 'BLINKING', None, 0), ('unknown', 'OFF', None, 0),
    ('timeout', 'OFF', None, 0), ('ok', 'BLINKING', None, 0),
    ('ok', 'BLINKING', 'request', 0), ('ok', 'OFF', 'request', 0),
    ('ok', 'ON', None, 0), ('ok', 'OFF', None, 40),
])
async def test_finite_blink_never_releases_successor_without_real_completion_and_restoration(
        lamp_flow, chain, outcome, observed, scope, age):
    env = lamp_flow
    prepared, context = saved_flow(env, chain=chain)
    current = {'ism': 'OFF', 'connected': True, '_received_at': time.time(),
               'last_on': {'r': 255, 'g': 255, 'b': 255, 'brightness': 30}}
    calls = []
    async def execute(action, params, trusted, request_id):
        calls.append((action, request_id))
        current.update(ism=observed, _received_at=time.time() - age)
        return {'result': outcome, **({'confirmation_scope': scope} if scope else {})}
    first = await run_training_workflow(prepared, context, run_id='unconfirmed-blink',
        snapshot=lambda: current, execute=execute)
    assert first['result'] in {'unknown', 'executing', 'timeout'}, repr(first)
    assert [call[0] for call in calls] == ['BLINK']
    assert not any(event['values']['phase'] == 'ended' for event in env.events)
    assert (await run_training_workflow(prepared, context, run_id='unconfirmed-blink',
        snapshot=lambda: current, execute=execute))['replayed']
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['missing', 'different_trigger'])
async def test_completion_cannot_dispatch_an_undeclared_or_different_native_variant(lamp_flow, change):
    env = lamp_flow
    region = env.card['state_machine']['regions'][0]
    candidate = next(edge for edge in region['transitions'] if edge.get('action') == 'SET_STEADY' and edge['src'] == 'OFF')
    if change == 'missing':
        region['transitions'].remove(candidate)
    else:
        candidate['trigger'] = 'OTHER_TRIGGER'
    env.catalog = catalog_for(env.card)
    prepared, context = saved_flow(env)
    current = {'ism': 'OFF', 'connected': True, '_received_at': time.time(),
               'last_on': {'r': 255, 'g': 255, 'b': 255, 'brightness': 30}}
    calls = []
    async def execute(action, params, trusted, request_id):
        calls.append(action)
        return {'result': 'ok'}
    result = await run_training_workflow(prepared, context, run_id='missing-variant',
        snapshot=lambda: current, execute=execute)
    assert result['result'] == 'blocked' and result['error'] == 'completion_transition_unavailable', repr(result)
    assert calls == ['BLINK']


@pytest.mark.asyncio
async def test_real_lamp_boundary_retains_request_only_evidence_and_keeps_original_task(lamp_flow):
    env = lamp_flow
    prepared, context = saved_flow(env)
    state = ESP32State()
    state.on_agent_msg(env.card['unit_id'], 'state', {'ism': 'OFF',
        'last_on': {'r': 255, 'g': 255, 'b': 255, 'brightness': 30}}, received_at=time.time())
    agent = SimpleNamespace(_state=state, _conversation_lock=RLock(), _in_user_hold=lambda: False,
                            get_autonomy_mode=lambda: 'manual')
    tasks = []
    def dispatch(unit, action, params, trusted, source, *, task_id):
        tasks.append(task_id)
        state.store_task_result(task_id, {'result': 'ok', 'confirmation_scope': 'request'})
        return task_id
    result = await run_training_behavior(prepared, context, run_id='request-only', agent=agent, dispatch=dispatch)
    assert result['result'] == 'unknown' and result['last_step_result']['confirmation_scope'] == 'request'
    assert result['last_step_result']['task_id'] == tasks[0]
    assert not any(event['values']['phase'] == 'ended' for event in env.events)
    assert (await run_training_behavior(prepared, context, run_id='request-only', agent=agent, dispatch=dispatch))['replayed']
    assert len(tasks) == 1
