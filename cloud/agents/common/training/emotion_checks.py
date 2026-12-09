"""Saved behavior calls retain authority; reply emotion never creates a mapping."""
from dataclasses import asdict, replace
import time
from types import SimpleNamespace

import pytest

from cloud.agents.common.training import policy, service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.tools import prepare_training_application
from cloud.esp32.capability_chain_checks import card as lamp_card
from cloud.space.execution import ExecutionContext


@pytest.fixture
def teaching(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = lamp_card()
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_targets', lambda space: {card['unit_id']: card} if space == 'main' else {})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    session = {'session_id': 'behavior-test', 'space_id': 'main', 'actor': 'admin',
               'expires_at': time.time() + 300,
               'training_source': service.UserText('behavior-test', '学会紫色常亮')}
    definition = {'steps': [{'transition_ids': [edge['id'] for edge in catalog['transitions']
        if edge['action'] == 'SET_STEADY'], 'defaults': {'r': 160, 'g': 50, 'b': 255, 'brightness': 20}}],
        'origins': ['user_delegated', 'agent_autonomous']}
    definition['steps'].append({'transition_ids': [edge['id'] for edge in catalog['transitions']
        if edge['action'] == 'TURN_OFF'], 'defaults': {}})
    def save(value=None):
        pending = service.propose({'unit_id': card['unit_id'], 'capability_hash': catalog['hash'],
            'behaviors': [{'key': 'purple', 'operation': 'create', 'expected_revision': 0,
                'name': '紫色常亮', 'definition': value or definition}]}, session)
        return service.confirm(pending['proposal_id'], 0, session)['behaviors'][0]
    def arguments(record):
        return {'unit_id': card['unit_id'], 'teaching_id': record['teaching_id'], 'revision': record['revision']}
    return SimpleNamespace(card=card, catalog=catalog, definition=definition, session=session,
                           save=save, arguments=arguments)


def test_saved_behavior_never_changes_an_unselected_action(teaching):
    saved = teaching.save()
    saved['loaded_revision'] = 1
    edge = next(row for row in teaching.catalog['transitions'] if row['action'] == 'SET_STEADY' and row['src'] == 'OFF')
    params = {'r': 1, 'g': 2, 'b': 3, 'brightness': 40}
    request = {'transition_id': edge['id'], 'origin': 'user_delegated', 'params': params}
    result = policy.evaluate([saved], request, {'state_fresh': True, 'state': {'ism': 'OFF'}}, now=time.time())
    assert result['params'] == params and result['teaching_refs'] == []
    execution = ExecutionContext('session', 'visitor', False, expires_at=time.time() + 60)
    result = service.evaluate_execution(teaching.card, {'ism': 'OFF'}, 'SET_STEADY', params,
                                       execution, [saved], lambda *_a: (True, None))
    assert result['allowed'] and result['params'] == params and result['training_refs'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('actor', ['agent', 'visitor'])
async def test_autonomous_behavior_read_uses_current_local_records_without_user_impersonation(teaching, actor):
    saved = teaching.save()
    execution = ExecutionContext('autonomy', actor, False, origin_kind='agent_autonomous',
        response_policy_id='response-test', response_policy_revision=1)
    async def forbidden(*_a, **_k):
        pytest.fail('autonomy must not impersonate a user API request')
    prepared = await prepare_training_application(teaching.arguments(saved), execution, forbidden)
    assert prepared['training_ref'] == saved['teaching_id'] and prepared['training_revision'] == 1
    assert prepared['steps'][0]['defaults'] == teaching.definition['steps'][0]['defaults']


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['dict', 'persist', 'actor', 'space', 'expired'])
async def test_autonomous_read_rejects_untrusted_context(teaching, change):
    saved = teaching.save()
    execution = ExecutionContext('autonomy', 'agent', False, origin_kind='agent_autonomous',
        response_policy_id='response-test', response_policy_revision=1)
    execution = {'dict': lambda: asdict(execution),
                 'persist': lambda: replace(execution, persist=True),
                 'actor': lambda: replace(execution, actor='admin'),
                 'space': lambda: replace(execution, space_id='other'),
                 'expired': lambda: replace(execution, expires_at=time.time() - 1)}[change]()
    with pytest.raises(ValueError, match='trusted_autonomous_context_required'):
        await prepare_training_application(teaching.arguments(saved), execution)


@pytest.mark.asyncio
async def test_behavior_preparation_rechecks_revision_and_origin(teaching):
    saved = teaching.save()
    # A previously saved restriction remains authoritative until confirmed edit.
    saved['definition']['origins'] = ['user_delegated']
    saved = store.commit(saved, expected_revision=saved['revision'], proposal_id='manual-only-fixture')
    execution = ExecutionContext('autonomy', 'agent', False, origin_kind='agent_autonomous',
        response_policy_id='response-test', response_policy_revision=1)
    args = teaching.arguments(saved)
    with pytest.raises(ValueError, match='training_origin_mismatch'):
        await prepare_training_application(args, execution)
    store.commit(saved, expected_revision=saved['revision'], proposal_id='next-revision')
    with pytest.raises(ValueError, match='training_revision_changed'):
        await prepare_training_application(args, execution)


@pytest.mark.asyncio
async def test_autonomous_behavior_requires_a_response_policy(teaching):
    saved = teaching.save()
    with pytest.raises(ValueError, match='response_policy_required'):
        await prepare_training_application(teaching.arguments(saved), ExecutionContext(
            'autonomy', 'agent', False, origin_kind='agent_autonomous'))
