"""The same three-action lamp contract guards saved defaults and final overrides."""
from copy import deepcopy
import time
from types import SimpleNamespace

import pytest

from cloud.agents.common.training import policy, service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.cards.builder import build_card_from_manifest
from edge.lamp_contract import FSM_VERSION, capabilities


@pytest.fixture
def lamp_training(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = build_card_from_manifest({'unit_id': 'lamp_contract', 'name': '测试灯',
        'agent_type': 'actuator', 'firmware_ver': 'test', 'fsm_version': FSM_VERSION,
        'capabilities': capabilities()})
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_targets', lambda space: {card['unit_id']: card} if space == 'main' else {})
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    session = {'session_id': 'lamp-contract', 'space_id': 'main', 'actor': 'admin',
               'expires_at': time.time() + 300,
               'training_source': service.UserText('lamp-contract', '以后常亮时使用绿色')}
    edge = next(item for item in catalog['transitions']
                if item['action'] == 'SET_STEADY' and item['src'] == 'ON')
    def request(defaults):
        return {'unit_id': card['unit_id'], 'operation': 'create', 'expected_revision': 0,
                'name': '常亮绿色', 'capability_hash': catalog['hash'],
                'definition': {'origins': ['user_delegated'], 'steps': [
                    {'transition_ids': [edge['id']], 'defaults': deepcopy(defaults)}]}}
    return SimpleNamespace(card=card, catalog=catalog, session=session, request=request)


@pytest.mark.parametrize('defaults', [{'r': 0, 'g': 0, 'b': 0}, {'brightness': 0},
                                     {'r': 120}, {'r': 120, 'g': 30}])
def test_natural_language_proposal_rejects_dark_or_partial_steady_defaults(lamp_training, defaults):
    env = lamp_training
    with pytest.raises(service.TrainingError):
        request = env.request(defaults)
        service.propose({'unit_id': request['unit_id'], 'capability_hash': request['capability_hash'],
            'behaviors': [{'key': 'behavior', **{key: value for key, value in request.items()
                if key not in {'unit_id', 'capability_hash'}}}]}, env.session)
    assert store.list_records(env.card['unit_id'], space_id='main') == []
    assert service.snapshot(env.card['unit_id'], env.session)['proposals'] == []


def test_complete_saved_rgb_accepts_single_channel_override_then_validates_final_color(lamp_training):
    env = lamp_training
    request = env.request({'r': 0, 'g': 1, 'b': 0, 'brightness': 50})
    proposal = service.propose({'unit_id': request['unit_id'], 'capability_hash': request['capability_hash'],
        'behaviors': [{'key': 'behavior', **{key: value for key, value in request.items()
            if key not in {'unit_id', 'capability_hash'}}}]}, env.session)
    record = service.confirm(proposal['proposal_id'], 0, env.session)['behaviors'][0]
    original = deepcopy(record)
    resolved = policy.step_parameters(record, env.catalog, 0, {'r': 20})
    assert resolved['action'] == 'SET_STEADY'
    assert resolved['params'] == {'r': 20, 'g': 1, 'b': 0, 'brightness': 50}
    for override in ({'g': 0}, {'brightness': 0}):
        with pytest.raises(ValueError):
            policy.step_parameters(record, env.catalog, 0, override)
    assert record == original
    assert store.list_records(env.card['unit_id'], space_id='main')[0]['definition'] == original['definition']
