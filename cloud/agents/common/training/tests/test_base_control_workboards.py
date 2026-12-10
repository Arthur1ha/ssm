"""Base-canvas edits are user-owned statecharts, never Card mutations."""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.training import service, store, workboards
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


def request_for(env, source=None, *, trigger=None):
    step = deepcopy(env.records[0]['definition']['steps'][0])
    return {'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
        'expected_revision': 0, 'name': '基础转换编排',
        'source_transition_id': source or step['transition_ids'][0],
        'behavior': {'expected_revision': 0, 'name': '基础转换编排', 'definition': {
            'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
                'entry': 'ready', 'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'idle'}],
                'transitions': [{'id': 'act', 'source': 'ready', 'target': 'ready',
                    'trigger': trigger, 'completion': 'finish', 'steps': [step]}]}}},
        'entry_settings': []}


def update_request(request, saved):
    return {**request, 'board_id': saved['board']['board_id'],
        'expected_revision': saved['board']['revision'], 'policy_ids': saved['board']['policy_ids'],
        'entry_settings': [{'policy_id': policy['policy_id'], 'expected_revision': policy['revision'],
                            'desired_status': policy['desired_status']} for policy in saved['policies']
                           if policy['desired_status'] != 'removed'],
        'behavior': {**request['behavior'], 'teaching_id': saved['behavior']['teaching_id'],
                     'expected_revision': saved['behavior']['revision']}}


def snapshot(env):
    with store.partition_lock(env.card['unit_id'], space_id='main') as data:
        return deepcopy(data)


def test_base_edits_are_independent_versioned_records_and_card_stays_authoritative(policy_env):
    env = policy_env
    card, library = deepcopy(env.card), deepcopy(env.records)
    request = request_for(env)
    first = workboards.save(request, env.session)
    assert first['saved'] is True and first['executed'] is False
    assert first['board']['source_transition_id'] == request['source_transition_id']
    assert first['board']['policy_ids'] == []
    second_source = env.records[1]['definition']['steps'][0]['transition_ids'][0]
    second = workboards.save(request_for(env, second_source), env.session)
    assert second['behavior']['teaching_id'] != first['behavior']['teaching_id']
    updated = update_request(request, first)
    updated['behavior']['definition']['graph']['transitions'][0]['steps'] = deepcopy(env.records[1]['definition']['steps'])
    changed = workboards.save(updated, env.session)
    assert changed['board']['source_transition_id'] == request['source_transition_id']
    assert changed['behavior']['revision'] == 2
    with pytest.raises(service.TrainingError, match='revision_conflict'):
        workboards.save(updated, env.session)
    reopened = workboards.snapshot(env.card['unit_id'], env.session)
    assert {row['source_transition_id'] for row in reopened['boards']} == {request['source_transition_id'], second_source}
    assert len(reopened['owned_behavior_ids']) == 2
    assert env.card == card
    after = snapshot(env)
    assert all(after['records'][row['teaching_id']] == row for row in library)
    assert all(kind == 'training.updated' for kind, _ in env.emitted)


def test_base_event_and_its_exact_removal_share_original_atomic_save(policy_env):
    env = policy_env
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': True}}
    request = request_for(env, trigger=trigger)
    saved = workboards.save(request, env.session)
    policy = saved['policies'][0]
    assert policy['definition']['trigger'] == trigger
    updated = update_request(request, saved)
    updated['behavior']['definition']['graph']['transitions'][0]['trigger'] = None
    updated['entry_settings'][0]['expected_revision'] = 999
    before = snapshot(env)
    with pytest.raises(Exception, match='revision_conflict'):
        workboards.save(updated, env.session)
    assert snapshot(env) == before
    updated['entry_settings'][0]['expected_revision'] = policy['revision']
    changed = workboards.save(updated, env.session)
    assert changed['board']['policy_ids'] == []
    assert changed['removed_policies'][0]['policy_id'] == policy['policy_id']
    assert changed['behavior']['definition']['graph']['transitions'][0]['trigger'] is None
    removed = workboards.remove(changed['board']['board_id'], {
        'unit_id': env.card['unit_id'], 'expected_revision': changed['board']['revision'],
        'capability_hash': env.catalog['hash']}, env.session)
    assert removed['executed'] is False
    assert removed['removed_behavior']['teaching_id'] == changed['behavior']['teaching_id']
    assert workboards.snapshot(env.card['unit_id'], env.session)['boards'] == []


def test_base_source_is_current_trainable_unique_and_immutable(policy_env):
    env = policy_env
    request = request_for(env)
    before = snapshot(env)
    with pytest.raises(service.TrainingError, match='workboard_source_unavailable'):
        workboards.save({**request, 'source_transition_id': 'invented'}, env.session)
    assert snapshot(env) == before
    wrong_state = deepcopy(request)
    wrong_state['behavior']['definition']['graph']['nodes'][0]['value'] = 'active'
    with pytest.raises(service.TrainingError, match='workboard_source_state_mismatch'):
        workboards.save(wrong_state, env.session)
    assert snapshot(env) == before
    catalog = deepcopy(env.catalog)
    next(edge for edge in catalog['transitions'] if edge['id'] == request['source_transition_id'])['trainable'] = False
    with pytest.raises(service.TrainingError, match='workboard_source_unavailable'):
        workboards.stage_save(request, before, catalog)
    assert snapshot(env) == before
    saved = workboards.save(request, env.session)
    after = snapshot(env)
    with pytest.raises(service.TrainingError, match='workboard_source_conflict'):
        workboards.save(request, env.session)
    with pytest.raises(service.TrainingError, match='workboard_source_mismatch'):
        workboards.save({**update_request(request, saved),
            'source_transition_id': env.records[1]['definition']['steps'][0]['transition_ids'][0]}, env.session)
    assert snapshot(env) == after
    with pytest.raises(service.TrainingError):
        workboards.save(request, {**env.session, 'actor': 'member'})


@pytest.mark.parametrize(('action', 'params'), [
    ('NAVIGATE', {'target_type': 'visual', 'target': '窗边的蓝色杯子'}),
    ('MOVE', {'direction': 'forward', 'distance_m': 0.5}),
])
def test_card_declared_go2_skill_conversion_can_own_a_saved_base_edit(monkeypatch, tmp_path, action, params):
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.go2.card import _build_go2_card

    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = _build_go2_card()
    catalog = catalog_for(card)
    native = next(edge for edge in catalog['transitions'] if edge['action'] == action)
    assert native['trainable'] and native['skill_id']
    assert any(edge['id'] == native['id'] for region in card['state_machine']['regions']
               for edge in region['transitions'])
    original_card = deepcopy(card)
    monkeypatch.setattr(service, '_targets', lambda space: {'go2': card} if space == 'main' else {})
    emitted = []
    monkeypatch.setattr(service, '_emit', lambda event, **details: emitted.append((event, details)))
    session = {'session_id': 'go2-base-edit', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}
    definition = {'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
        'entry': 'start', 'terminals': ['done'], 'nodes': [
            {'id': 'start', 'field': native['state_field'], 'value': native['src']},
            {'id': 'done', 'field': native['state_field'], 'value': native['completion_state']}],
        'transitions': [{'id': 'act', 'source': 'start', 'target': 'done', 'trigger': None,
                         'steps': [{'transition_ids': [native['id']], 'defaults': params}]}]}}
    saved = workboards.save({'unit_id': 'go2', 'capability_hash': catalog['hash'],
        'expected_revision': 0, 'name': action + '用户编排', 'source_transition_id': native['id'],
        'behavior': {'expected_revision': 0, 'name': action + '用户编排', 'definition': definition},
        'entry_settings': []}, session)
    assert saved['saved'] is True and saved['executed'] is False
    assert saved['board']['source_transition_id'] == native['id']
    assert saved['behavior']['definition']['graph']['transitions'][0]['steps'][0]['defaults'] == params
    assert workboards.snapshot('go2', session)['boards'] == [saved['board']]
    assert card == original_card
    assert [event for event, _ in emitted] == ['training.updated']
