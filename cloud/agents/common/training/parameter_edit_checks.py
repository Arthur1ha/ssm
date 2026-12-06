"""Parameter-only browser edits preserve the real teaching and execution boundary."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest
from pydantic import ValidationError

from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import ParameterEdit
from cloud.esp32.capability_chain_checks import card as lamp_card


@pytest.fixture
def editing(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    lamp = lamp_card()
    custom = {'unit_id': 'custom', 'skills': [{
        'invoke': {'action': 'SIGNAL'}, 'params_schema': {
            'type': 'object', 'properties': {
                'level': {'type': 'number', 'minimum': .1, 'maximum': 1},
                'style': {'type': 'string', 'enum': ['soft', 'sharp']},
                'mode': {'type': 'string', 'enum': ['signal']}}}},
        {'invoke': {'action': 'RESET'}, 'params_schema': {'type': 'object', 'properties': {}}}],
        'observations': [{'id': 'object.appeared', 'name': '看到',
                          'fields': {'target': 'string', 'detected': 'boolean'}}],
        'state_machine': {'regions': [{'id': 'body', 'state_field': 'body_state',
            'states': ['idle', 'active'], 'transitions': [{
                'src': 'idle', 'dst': 'active', 'trigger': 'signal', 'action': 'SIGNAL',
                'label': '发出信号', 'params': {'mode': 'signal'},
                'training_fixed_params': ['mode'], 'training_events': ['object.appeared']},
                {'src': 'active', 'dst': 'idle', 'trigger': 'reset', 'action': 'RESET'}]}]}}
    cards = {card['unit_id']: card for card in (lamp, custom)}
    monkeypatch.setattr(service, '_targets', lambda space: cards if space == 'main' else {})
    events = []
    monkeypatch.setattr(service, '_emit', lambda event, **details: events.append((event, details)))
    session = {'session_id': 'parameter-editor', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}

    def save(card, definition, name='原行为'):
        definition = deepcopy(definition)
        reset_action = 'TURN_OFF' if card is lamp else 'RESET'
        definition['steps'].append({'transition_ids': [edge['id'] for edge in catalog_for(card)['transitions']
            if edge['action'] == reset_action], 'defaults': {}})
        request = {'unit_id': card['unit_id'], 'capability_hash': catalog_for(card)['hash'],
            'behaviors': [{'key': 'behavior', 'operation': 'create', 'name': name, 'definition': definition}]}
        trusted = {**session, 'training_source': service.UserText(session['session_id'], '用户原话')}
        draft = service.propose(request, trusted)
        return service.confirm(draft['proposal_id'], 0, session)['behaviors'][0]

    lamp_catalog = catalog_for(lamp)
    blink = save(lamp, {'origins': ['user_delegated', 'agent_autonomous'],
        'steps': [{'transition_ids': [edge['id'] for edge in lamp_catalog['transitions']
                                    if edge['action'] == 'BLINK'], 'defaults': {'count': 5}}]})
    edge = next(edge for edge in catalog_for(custom)['transitions'] if edge['action'] == 'SIGNAL')
    signal = save(custom, {'origins': ['user_delegated', 'agent_autonomous'],
        'steps': [{'transition_ids': [edge['id']],
            'conditions': [{'field': 'body_state', 'op': 'eq', 'value': 'idle'}],
            'defaults': {'level': .4, 'style': 'soft'}}]})
    return SimpleNamespace(session=session, blink=blink, signal=signal, events=events,
                           cards=cards, save=save, root=tmp_path / 'training')


def edit(env, record, **patch):
    return service.update_parameters(record['teaching_id'], {
        'expected_revision': record['revision'], 'capability_hash': record['capability_hash'],
        **patch}, env.session)



def test_action_parameters_preserve_behavior_identity_guards_and_history(editing):
    old = editing.blink
    saved = edit(editing, old, steps=[{'step_index': 0, 'params': {'count': 3}}])
    assert saved['teaching_id'] == old['teaching_id'] and saved['revision'] == 2
    assert saved['name'] == old['name'] and 'count=3' in saved['effect_text']
    assert saved['definition']['steps'][0]['defaults'] == {'count': 3}
    assert saved['definition']['steps'][0]['transition_ids'] == old['definition']['steps'][0]['transition_ids']
    assert saved['history'][0]['definition']['steps'][0]['defaults'] == {'count': 5}
    assert saved['loaded_revision'] is None
    snapshot = service.snapshot(old['unit_id'], editing.session)
    assert snapshot['proposals'] == [] and snapshot['records'][0]['revision'] == 2


def test_parameter_changes_keep_conditions_and_fixed_parameters(editing):
    old = editing.signal
    saved = edit(editing, old, steps=[{'step_index': 0, 'params': {'level': .7}}])
    assert saved['definition']['steps'][0]['conditions'] == old['definition']['steps'][0]['conditions']
    assert saved['definition']['steps'][0]['defaults'] == {'level': .7, 'style': 'soft'}
    with pytest.raises(service.TrainingError, match='parameter_not_editable'):
        edit(editing, saved, steps=[{'step_index': 0, 'params': {'mode': 'signal'}}])


def test_parameter_edit_updates_every_response_reference_and_future_parameters(editing):
    from cloud.agents.common.training.responses import service as responses
    from cloud.agents.common.training.responses.runtime import prepare_response

    env, old = editing, editing.signal
    policies = []
    for detected in (True, False):
        policies.append(responses.save({'unit_id': old['unit_id'], 'expected_revision': 0,
            'capability_hash': old['capability_hash'], 'name': '信号响应', 'definition': {
                'trigger': {'event_id': 'object.appeared', 'where': {'target': '书本', 'detected': detected}},
                'mode': 'fixed', 'candidates': [{'teaching_id': old['teaching_id'], 'revision': old['revision']}]},
            'desired_status': 'enabled'}, env.session)['policy'])
    latest = edit(env, old, steps=[{'step_index': 0, 'params': {'level': .7}}])
    references = responses.list_policies(old['unit_id'])
    assert all(row['definition']['candidates'][0]['revision'] == latest['revision'] for row in references)
    assert all(row['revision'] == 1 for row in references)
    # Simulate executor loading only in this test's temporary partition.
    with store.partition_lock(old['unit_id'], space_id='main', write=True) as data:
        data['records'][old['teaching_id']]['loaded_revision'] = latest['revision']
    instant = time.time()
    response = prepare_response({'id': 'object.appeared', 'event_id': 'fresh-observation',
        'values': {'target': '书本', 'detected': True}, 'ts': instant, 'deadline': instant + 5},
        policies, store.list_records(old['unit_id'], space_id='main'), catalog_for(env.cards[old['unit_id']]),
        {'state_fresh': True, 'state': {'body_state': 'idle'}}, now=instant)
    assert response['candidates'][0]['params'] == {'mode': 'signal', 'level': .7, 'style': 'soft'}
    assert response['candidates'][0]['revision'] == latest['revision']


@pytest.mark.parametrize('patch', [
    {'event_params': {'target': '书本'}}, {'event_target': '主人'}, {'emotion': 'happy'},
    {'cooldown_s': 10}, {'action': 'BLINK'}, {'definition': {}},
])
def test_retired_event_and_behavior_replacement_fields_are_rejected(editing, patch):
    with pytest.raises(ValidationError):
        edit(editing, editing.blink, **patch)


@pytest.mark.parametrize('steps', [
    [{'step_index': 0, 'params': {'count': -1}}],
    [{'step_index': 0, 'params': {'invented': 1}}],
    [{'step_index': 9, 'params': {'count': 3}}],
    [{'step_index': 0, 'params': {'count': 3}}, {'step_index': 0, 'params': {'count': 4}}],
])
def test_invalid_parameter_change_does_not_write_a_partial_revision(editing, steps):
    before = deepcopy(editing.blink)
    with pytest.raises((service.TrainingError, ValueError)):
        edit(editing, before, steps=steps)
    assert store.list_records(before['unit_id'], space_id='main')[0] == before


def test_stale_version_and_nonadmin_cannot_edit_parameters(editing):
    old = editing.blink
    edit(editing, old, steps=[{'step_index': 0, 'params': {'count': 3}}])
    with pytest.raises(service.TrainingError, match='revision_conflict'):
        edit(editing, old, steps=[{'step_index': 0, 'params': {'count': 4}}])
    with pytest.raises(service.TrainingError, match='administrator_required'):
        service.update_parameters(old['teaching_id'], {'expected_revision': 2,
            'capability_hash': old['capability_hash']}, {**editing.session, 'actor': 'visitor'})
