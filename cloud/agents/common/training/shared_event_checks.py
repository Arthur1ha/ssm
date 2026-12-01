"""Source-bound teaching contracts; declarations only, no network or devices."""
from copy import deepcopy
import hashlib
import json
import time

import pytest

from cloud.agents.common.training.catalog import catalog_for, capability_matches
from cloud.agents.common.training.events import (
    SHARED_EVENT_IDS, current_training_event, effective_action_params,
    event_cause, event_matches, repeated_event_effect, training_event_scope,
    validate_trigger_event,
)
from cloud.agents.common.training.policy import conflicts, training_event_candidates, validate_definition
from cloud.cards.builder import build_card_from_manifest
from edge.lamp_contract import FSM_VERSION


def lamp(unit='lamp'):
    return build_card_from_manifest({'unit_id': unit, 'name': '灯', 'firmware_ver': 'test',
        'agent_type': 'actuator', 'fsm_version': FSM_VERSION,
        'capabilities': [{'action': action} for action in ('SET_STEADY', 'TURN_OFF', 'BLINK')]})


@pytest.fixture
def contract():
    target, source = lamp(), lamp('other_lamp')
    catalog = catalog_for(target, source_cards={source['unit_id']: source})
    edge = next(item for item in catalog['transitions'] if item['action'] == 'BLINK' and item['src'] == 'OFF')
    definition = {'steps': [{'transition_ids': [edge['id']], 'conditions': [],
                            'defaults': {'r': 255, 'g': 0, 'b': 0, 'count': 3}, 'goal_state': None}],
                  'origins': ['agent_autonomous'], 'cooldown_s': None,
                  'trigger': {'event_id': 'device.action_started',
                              'where': {'source_unit_id': 'other_lamp', 'action': 'BLINK',
                                        'params': {'r': 0, 'g': 0, 'b': 255}}}}
    return target, source, catalog, definition


def test_sources_do_not_change_execution_hash_and_expose_business_schema(contract):
    target, source, catalog, _ = contract
    source.update(name='改名', online=True)
    changed = catalog_for(target, source_cards={'other_lamp': source})
    assert changed['hash'] == catalog['hash']
    assert changed['event_sources'][0]['name'] == '改名'
    actions = {item['action']: item for item in changed['event_sources'][0]['actions']}
    assert actions['BLINK']['params_schema']['properties']['count']['default'] == 0
    assert changed['event_sources'][0]['parameters']['brightness']['minimum'] == 0


def test_action_conditions_bind_parameters_and_exact_source(contract):
    _, _, catalog, definition = contract
    checked = validate_definition(definition, catalog)
    event = {'id': 'device.action_started', 'event_id': 'action-1', 'source_unit_id': 'other_lamp',
             'ts': 100, 'deadline': 160,
             'values': {'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}}
    validate_trigger_event(checked['trigger'], event, catalog, now=110)
    assert event_matches(checked['trigger'], event)
    event['values']['params']['r'] = 128
    assert not event_matches(checked['trigger'], event)
    event['values']['params']['r'] = 0
    event['source_unit_id'] = 'another'
    assert not event_matches(checked['trigger'], event)


@pytest.mark.parametrize('first,second,overlap', [
    ({'r': 255}, {'r': 255, 'b': 255}, True),
    ({}, {'r': 255}, True),
    (None, {'r': 255}, True),
    ({'r': 0, 'g': 0, 'b': 255}, {'r': 255, 'g': 0, 'b': 255}, False),
    ({'count': 3}, {'count': 4}, False),
])
def test_nested_action_parameter_overlap_uses_existing_save_conflict_policy(contract, first, second, overlap):
    from cloud.agents.common.training import service
    _, _, catalog, definition = contract
    definitions = []
    for params in (first, second):
        item = deepcopy(definition)
        if params is None:
            item['trigger']['where'].pop('params')
        else:
            item['trigger']['where']['params'] = params
        definitions.append(validate_definition(item, catalog))
    old = {'teaching_id': 'old', 'desired_status': 'enabled', 'definition': definitions[0]}
    new = {'teaching_id': 'new', 'desired_status': 'enabled', 'definition': definitions[1]}
    assert bool(conflicts(definitions[1], [old])) is overlap
    if overlap:
        with pytest.raises(service.TrainingError) as error:
            service._check_conflicts(new, {'records': {'old': old}})
        assert error.value.code == 'training_conflict'
    else:
        service._check_conflicts(new, {'records': {'old': old}})


@pytest.mark.parametrize('change', ['source', 'action', 'params', 'state', 'parameter'])
def test_undeclared_source_capabilities_cannot_be_saved(contract, change):
    _, _, catalog, definition = contract
    trigger = definition['trigger']
    if change == 'source':
        trigger['where']['source_unit_id'] = 'unknown'
    elif change == 'action':
        trigger['where']['action'] = 'UNDECLARED'
    elif change == 'params':
        trigger['where']['params'] = {'r': 999}
    elif change == 'state':
        trigger.update(event_id='device.state_changed', where={
            'source_unit_id': 'other_lamp', 'state_field': 'ism', 'value': 'ERROR'})
    else:
        trigger.update(event_id='device.parameter_changed', where={
            'source_unit_id': 'other_lamp', 'parameter': 'color', 'r': 0})
    with pytest.raises(ValueError):
        validate_definition(definition, catalog)


def test_actual_source_state_and_whole_color_filters(contract):
    _, _, catalog, definition = contract
    for trigger in [
        {'event_id': 'device.state_changed', 'where': {
            'source_unit_id': 'other_lamp', 'state_field': 'ism', 'value': 'ON'}},
        {'event_id': 'device.parameter_changed', 'where': {
            'source_unit_id': 'other_lamp', 'parameter': 'color', 'r': 0, 'g': 0, 'b': 255}},
        {'event_id': 'device.parameter_changed', 'where': {
            'source_unit_id': 'other_lamp', 'parameter': 'brightness', 'brightness': 0}},
    ]:
        definition['trigger'] = trigger
        assert validate_definition(definition, catalog)['trigger'] == trigger


def test_external_event_uses_original_deadline_not_sensor_five_seconds(contract):
    _, _, catalog, definition = contract
    record = {'teaching_id': 'teaching', 'revision': 1, 'loaded_revision': 1,
              'desired_status': 'enabled', 'capability_hash': catalog['hash'], 'definition': definition}
    event = {'id': 'device.action_started', 'event_id': 'action-1', 'source_unit_id': 'other_lamp',
             'ts': 100, 'deadline': 160,
             'values': {'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}}
    facts = {'state': {'ism': 'OFF'}, 'state_fresh': True}
    assert len(training_event_candidates(event, [record], catalog, facts, now=120)) == 1
    assert not training_event_candidates(event, [record], catalog, facts, now=161)


def test_local_light_enum_is_checked(contract):
    _, _, catalog, definition = contract
    definition['trigger'] = {'event_id': 'sensor.light_changed', 'where': {'level': 'UNKNOWN'}}
    with pytest.raises(ValueError):
        validate_definition(definition, catalog)


def test_proven_legacy_hash_cannot_authorize_new_event_permissions(contract):
    target, _, catalog, definition = contract
    # Reconstruct the exact predecessor independently of compatibility output.
    legacy = {key: deepcopy(catalog[key]) for key in ('unit_id', 'transitions', 'state_fields', 'events', 'limits')}
    legacy['events'] = deepcopy(target['training_observations_legacy'])
    originals = {edge['id']: edge for region in target['state_machine']['regions']
                 for edge in region['transitions']}
    for edge in legacy['transitions']:
        edge['events'] = deepcopy(originals[edge['id']].get('training_events_legacy', []))
    old_hash = hashlib.sha256(json.dumps(legacy, sort_keys=True, ensure_ascii=False,
                                        separators=(',', ':')).encode()).hexdigest()
    assert old_hash in catalog['compatible_hashes']
    record = {'capability_hash': old_hash, 'definition': deepcopy(definition)}
    assert not capability_matches(record, catalog)
    record['definition']['trigger'] = {'event_id': 'sensor.sound_detected', 'where': {'detected': True}}
    assert capability_matches(record, catalog)
    record['definition']['trigger'] = {'event_id': 'sensor.light_changed', 'where': {'level': 'DIM'}}
    assert not capability_matches(record, catalog)


def test_causal_effects_are_parameter_sensitive_and_context_local(contract):
    target, _, _, _ = contract
    event = {'id': 'device.action_started', 'event_id': 'initial', 'source_unit_id': 'dog',
             'ts': 100, 'deadline': 160, 'values': {}, 'causal_chain': []}
    blue = effective_action_params(target, 'BLINK', {'r': 0, 'g': 0, 'b': 255}, {})
    assert blue == {'count': 0, 'r': 0, 'g': 0, 'b': 255}
    with training_event_scope(event, unit_id='lamp', action='BLINK', params=blue):
        cause = current_training_event()
        assert repeated_event_effect(cause, 'lamp', 'BLINK', blue)
        assert not repeated_event_effect(cause, 'lamp', 'BLINK', {**blue, 'r': 128})
        assert cause['root_event_id'] == 'initial'
        cause['causal_chain'].clear()
        assert current_training_event()['causal_chain']
    assert current_training_event() is None
    assert event_cause(event)['causal_chain'] == []
    steady = effective_action_params(target, 'SET_STEADY', {}, {
        'ism': 'OFF', 'last_on': {'r': 1, 'g': 2, 'b': 3, 'brightness': 30}})
    assert steady == {'r': 1, 'g': 2, 'b': 3, 'brightness': 30}


def test_source_actions_do_not_advertise_unobservable_navigation(contract):
    target, _, _, _ = contract
    source = {'unit_id': 'dog', 'agent_type': 'robot', 'state_machine': {
        'execution_field': 'pending_action', 'regions': [{'state_field': 'body_state',
            'states': ['standing', 'moving', 'greeting'], 'transitions': [
                {'src': 'standing', 'dst': 'greeting', 'action': 'Hello', 'completion': 'joint_posture'},
                {'src': 'greeting', 'dst': 'standing', 'trigger': 'action_completed'},
                {'src': 'standing', 'dst': 'moving', 'action': 'NAVIGATE', 'skill_id': 'navigate',
                 'completion': 'task_result'}]}]}, 'skills': []}
    sources = catalog_for(target, source_cards={'dog': source})['event_sources']
    assert [action['action'] for action in sources[0]['actions']] == ['Hello']
    assert sources[0]['state_fields']['body_state']['enum'] == ['standing', 'moving']


@pytest.mark.asyncio
async def test_peer_application_binds_original_occurrence_and_fixed_parameters(contract, monkeypatch):
    from cloud.agents.common.training import catalog as catalogs, service, store
    from cloud.agents.common.training.tools import prepare_training_application
    from cloud.space.execution import ExecutionContext
    target, _, catalog, definition = contract
    definition['trigger'] = {'event_id': 'peer.message', 'where': {'source_unit_id': 'other_lamp'}}
    definition['situation'] = '同伴请我提醒'
    record = {'unit_id': 'lamp', 'teaching_id': 'teaching', 'revision': 1,
              'desired_status': 'enabled', 'capability_hash': catalog['hash'], 'definition': definition}
    monkeypatch.setattr(service, '_target', lambda *_args: target)
    monkeypatch.setattr(store, 'list_records', lambda *_args, **_kwargs: [record])
    monkeypatch.setattr(catalogs, 'event_sources_for', lambda *_args: catalog['event_sources'])
    now = time.time()
    occurrence = {'id': 'peer.message', 'event_id': 'original-message',
                  'source_unit_id': 'other_lamp', 'ts': now - 10, 'deadline': now + 50, 'values': {}}
    context = ExecutionContext('peer_original', 'visitor', False, 'main', 'agent_autonomous',
                               int(now + 60), trigger_event=occurrence)
    arguments = {'unit_id': 'lamp', 'teaching_id': 'teaching', 'revision': 1, 'overrides': {}}
    prepared = await prepare_training_application(arguments, context)
    assert prepared['trigger_event'] == occurrence
    trusted = prepared['execution_context']
    assert trusted.trigger_ref == 'teaching' and trusted.trigger_revision == 1
    assert trusted.trigger_observation_id == 'peer.message' and trusted.trigger_situation_confirmed
    assert trusted.trigger_event_admitted is False
    with pytest.raises(ValueError, match='parameters_fixed'):
        await prepare_training_application({**arguments, 'overrides': {'count': 9}}, context)


@pytest.mark.asyncio
async def test_ordered_repeated_steps_emit_cumulative_confirmed_effects(contract, monkeypatch, tmp_path):
    from cloud.agents.common.training import catalog as catalogs, service, store
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.space.execution import ExecutionContext, current_context
    target, _, catalog, definition = contract
    for name in ('SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(catalogs, 'event_sources_for', lambda *_args: catalog['event_sources'])
    monkeypatch.setattr(service, '_target', lambda *_args: target)
    red = {'r': 255, 'g': 0, 'b': 0, 'count': 0}
    blue = {'r': 0, 'g': 0, 'b': 255, 'count': 0}
    definition['steps'][0]['defaults'] = red
    next_edge = next(edge for edge in catalog['transitions']
                     if edge['action'] == 'BLINK' and edge['src'] == 'BLINKING')
    definition['steps'].append({'transition_ids': [next_edge['id']], 'conditions': [],
                                'defaults': red, 'goal_state': None})
    record = {'unit_id': 'lamp', 'teaching_id': 'repeated', 'revision': 1,
              'desired_status': 'enabled', 'capability_hash': catalog['hash'], 'definition': definition}
    monkeypatch.setattr(store, 'list_records', lambda *_args, **_kwargs: [record])
    now = time.time()
    occurrence = {'id': 'device.action_started', 'event_id': 'source-start',
        'source_unit_id': 'other_lamp', 'ts': now, 'deadline': now + 60,
        'values': {'action': 'BLINK', 'params': blue},
        'causal_chain': [{'unit_id': 'other_lamp', 'action': 'BLINK', 'params': blue}]}
    context = ExecutionContext('event-chain', 'visitor', False, 'main', 'agent_autonomous',
                               int(now + 90), trigger_event=occurrence)
    prepared = {'unit_id': 'lamp', 'training_ref': 'repeated', 'training_revision': 1,
                'record': record, 'trigger_event': occurrence}
    state = {'ism': 'OFF'}
    dispatched, completed = [], []

    async def execute(action, params, trusted, _request_id):
        cause = current_training_event()
        assert current_context().trigger_event == trusted.trigger_event == cause
        dispatched.append(cause)
        state['ism'] = 'BLINKING'
        return {'result': 'ok'}

    async def after_step(_resolved, trusted, _result):
        assert current_context().trigger_event == trusted.trigger_event == current_training_event()
        completed.append(current_training_event())

    result = await run_training_workflow(prepared, context, run_id='ordered-repeat',
        snapshot=lambda: dict(state), execute=execute, after_step=after_step)
    assert result['result'] == 'ok' and len(dispatched) == 2
    assert len(dispatched[0]['causal_chain']) == 2
    assert len(dispatched[1]['causal_chain']) == 3
    assert dispatched[1]['causal_chain'][1:] == [
        {'unit_id': 'lamp', 'action': 'BLINK', 'params': red},
        {'unit_id': 'lamp', 'action': 'BLINK', 'params': red}]
    assert completed == dispatched
    assert all(receipt['effect_params'] == red for receipt in result['steps'])
    assert repeated_event_effect(dispatched[1], 'lamp', 'BLINK', red)
    assert repeated_event_effect(dispatched[1], 'other_lamp', 'BLINK', blue)
    assert not repeated_event_effect(dispatched[1], 'lamp', 'BLINK', {**red, 'b': 255})
    replayed = await run_training_workflow(prepared, context, run_id='ordered-repeat',
        snapshot=lambda: dict(state), execute=execute, after_step=after_step)
    assert replayed['replayed'] and len(dispatched) == 2


@pytest.mark.asyncio
async def test_ledger_recovery_keeps_original_effect_parameters_before_receipt_checkpoint(contract, monkeypatch, tmp_path):
    from cloud.agents.common.effects import current_effect
    from cloud.agents.common.training import catalog as catalogs, service, store
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.space.execution import ExecutionContext
    target, _, catalog, definition = contract
    for name in ('SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(catalogs, 'event_sources_for', lambda *_args: catalog['event_sources'])
    monkeypatch.setattr(service, '_target', lambda *_args: target)
    steady = next(edge for edge in catalog['transitions']
                  if edge['action'] == 'SET_STEADY' and edge['src'] == 'ON')
    white = {'r': 255, 'g': 255, 'b': 255, 'brightness': 30}
    red = {'r': 255, 'g': 0, 'b': 0, 'brightness': 30}
    definition['steps'] = [
        {'transition_ids': [steady['id']], 'conditions': [], 'defaults': {}, 'goal_state': None},
        {'transition_ids': [steady['id']], 'conditions': [], 'defaults': red, 'goal_state': None}]
    record = {'unit_id': 'lamp', 'teaching_id': 'crash-window', 'revision': 1,
              'desired_status': 'enabled', 'capability_hash': catalog['hash'], 'definition': definition}
    monkeypatch.setattr(store, 'list_records', lambda *_args, **_kwargs: [record])
    now = time.time()
    event = {'id': 'device.action_started', 'event_id': 'original-source', 'source_unit_id': 'other_lamp',
             'ts': now, 'deadline': now + 60, 'values': {
                 'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 0}}}
    context = ExecutionContext('event-recovery', 'visitor', False, 'main', 'agent_autonomous',
                               int(now + 90), trigger_event=event)
    prepared = {'unit_id': 'lamp', 'training_ref': 'crash-window', 'training_revision': 1,
                'record': record, 'trigger_event': event}
    state = {'ism': 'ON', 'last_on': white}
    scopes, saved = [], []

    async def execute(_action, _params, _trusted, _request_id):
        scopes.append(current_training_event())
        if not saved:
            ledger, identity = current_effect()
            ledger.mark_result(*identity, {'result': 'ok'}, effect_params=white)
            saved.append((ledger, identity))
            raise RuntimeError('simulated_crash_before_checkpoint')
        return {'result': 'ok'}

    with pytest.raises(RuntimeError, match='simulated_crash_before_checkpoint'):
        await run_training_workflow(prepared, context, run_id='same-run',
                                    snapshot=lambda: state, execute=execute)
    state['last_on'] = {'r': 0, 'g': 0, 'b': 255, 'brightness': 15}
    result = await run_training_workflow(prepared, context, run_id='same-run',
                                        snapshot=lambda: state, execute=execute)
    assert result['result'] == 'ok' and len(scopes) == 2
    assert result['steps'][0]['effect_params'] == white
    assert scopes[-1]['causal_chain'] == [
        {'unit_id': 'lamp', 'action': 'SET_STEADY', 'params': white},
        {'unit_id': 'lamp', 'action': 'SET_STEADY', 'params': red}]
    ledger, identity = saved[0]
    observed = ledger.read(*identity)
    assert observed['effect_params'] == white
    assert observed['result'] == {'result': 'ok'}
