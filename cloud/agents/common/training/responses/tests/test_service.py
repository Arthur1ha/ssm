"""Policy publication and revocation preserve exact execution references."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest

from cloud.agents.common.training import service as training, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import Partition
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.validation import (
    ResponsePolicyError, match_policy, triggers_overlap, validate_policy_definition,
)


@pytest.fixture
def policy_env(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = {'unit_id': 'response-test', 'agent_type': 'robot',
            'observations': [{'id': 'sensor.signal', 'fields': {'detected': 'boolean'}}],
            'skills': [{'invoke': {'action': action}, 'params_schema': {
                'type': 'object', 'properties': {}, 'additionalProperties': False}}
                for action in ('GREET', 'DANCE')],
            'state_machine': {'regions': [{'id': 'body', 'state_field': 'body_state',
                'states': ['idle', 'active'], 'transitions': [{
                    'src': 'idle', 'dst': 'idle', 'trigger': action, 'action': action,
                    'training_events': []} for action in ('GREET', 'DANCE')]}]}}
    monkeypatch.setattr(training, '_targets', lambda space: {card['unit_id']: card} if space == 'main' else {})
    emitted = []
    monkeypatch.setattr(training, '_emit', lambda event, **details: emitted.append((event, details)))
    catalog = catalog_for(card)
    records = []
    for index, edge in enumerate(catalog['transitions']):
        if edge.get('cloud_action'):
            continue  # This fixture builds the two parameterless device behaviors.
        record = store.commit({
            'schema_version': 2, 'teaching_id': f'behavior-{index}', 'unit_id': card['unit_id'],
            'space_id': 'main', 'name': edge['action'], 'source_text': 'confirmed test behavior',
            'revision': 1, 'definition': {'reusable': True,
                'steps': [{'transition_ids': [edge['id']], 'defaults': {}, 'conditions': []}],
                'origins': ['agent_autonomous'], 'trigger': None, 'situation': None, 'emotion': None},
            'desired_status': 'enabled', 'capability_hash': catalog['hash'],
            'loaded_revision': None, 'created_at': 0, 'updated_at': 0, 'history': [],
        }, expected_revision=0, proposal_id=f'fixture-{index}')
        records.append(record)
    session = {'session_id': 'response-editor', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}
    definition = {'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
                  'mode': 'agent', 'instructions': 'Choose an appropriate greeting.',
                  'candidates': [{'teaching_id': row['teaching_id'], 'revision': row['revision'],
                                  'conditions': [], 'situation': ''} for row in records]}
    payload = {'unit_id': card['unit_id'], 'expected_revision': 0,
               'capability_hash': catalog['hash'], 'name': 'Respond to signal',
               'definition': definition, 'desired_status': 'enabled'}
    event = {'id': 'sensor.signal', 'event_id': 'observation-1', 'ts': time.time(),
             'deadline': time.time() + 5, 'values': {'detected': True}}
    return SimpleNamespace(card=card, catalog=catalog, records=records, session=session,
                           payload=payload, emitted=emitted, event=event)


def test_save_reads_reusable_candidates_and_preserves_audit_on_remove(policy_env):
    env = policy_env
    result = service.save(env.payload, env.session)
    policy = result['policy']
    assert result['saved'] and policy['revision'] == 1
    snapshot = service.snapshot(env.card['unit_id'], env.session)
    assert snapshot['policies'][0]['valid'] is True
    assert snapshot['catalog'] == env.catalog
    assert [row['teaching_id'] for row in store.list_records(env.card['unit_id'], space_id='main')] == [
        row['teaching_id'] for row in env.records]
    removed = service.remove(policy['policy_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)['policy']
    assert removed['desired_status'] == 'removed' and removed['revision'] == 2
    assert removed['history'][0]['desired_status'] == 'enabled'
    assert service.snapshot(env.card['unit_id'], env.session)['policies'] == []
    assert service.list_policies(env.card['unit_id'])[0]['desired_status'] == 'removed'
    assert all(kind == 'training.updated' for kind, _ in env.emitted)


def test_save_rejects_policy_conflicts_and_follows_latest_behavior(policy_env):
    env = policy_env
    policy = service.save(env.payload, env.session)['policy']
    with pytest.raises(ResponsePolicyError, match='response_policy_conflict'):
        service.save(env.payload, env.session)
    update = {**env.payload, 'policy_id': policy['policy_id'], 'expected_revision': 1, 'name': 'New name'}
    changed = service.save(update, env.session)['policy']
    assert changed['history'][0]['name'] == policy['name']
    with pytest.raises(ResponsePolicyError, match='revision_conflict'):
        service.save(update, env.session)
    behavior = env.records[0]
    latest = store.commit(behavior, expected_revision=1, proposal_id='changed-behavior')
    snapshot = service.snapshot(env.card['unit_id'], env.session)
    assert snapshot['policies'][0]['valid'] is True
    assert snapshot['policies'][0]['revision'] == changed['revision']
    assert snapshot['policies'][0]['definition']['candidates'][0]['revision'] == latest['revision']
    saved = service.save({**update, 'expected_revision': 2}, env.session)['policy']
    assert saved['definition']['candidates'][0]['revision'] == latest['revision']


def test_all_policy_projections_follow_updates_without_rewriting_policy_history(policy_env):
    env = policy_env
    first = service.save(env.payload, env.session)['policy']
    other = deepcopy(env.payload)
    other['definition']['trigger']['where']['detected'] = False
    second = service.save(other, env.session)['policy']
    latest = store.commit(env.records[0], expected_revision=1, proposal_id='new-behavior')
    with store.partition_lock(env.card['unit_id'], space_id='main') as data:
        before = deepcopy(data)
    policies = service.list_policies(env.card['unit_id'])
    assert {row['policy_id'] for row in policies} == {first['policy_id'], second['policy_id']}
    assert all(row['revision'] == 1 and row['history'] == [] for row in policies)
    assert all(row['definition']['candidates'][0]['revision'] == latest['revision'] for row in policies)
    projected = training.snapshot(env.card['unit_id'], env.session)['policies']
    records = store.list_records(env.card['unit_id'], space_id='main')
    assert projected == [service.policy_projection(row, records, env.catalog) for row in policies]
    assert all(row['valid'] is True and row['validation_reasons'] == [] for row in projected)
    with store.partition_lock(env.card['unit_id'], space_id='main') as data:
        assert data == before


@pytest.mark.parametrize('patch,code', [
    ({'reusable': False}, 'candidate_requires_pure_behavior'),
    ({'situation': 'At a party'}, 'candidate_requires_pure_behavior'),
    ({'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}}}, 'candidate_requires_pure_behavior'),
    ({'origins': ['user_delegated']}, 'candidate_requires_pure_behavior'),
])
def test_implicit_or_trigger_bound_behavior_never_becomes_policy_candidate(policy_env, patch, code):
    env = policy_env
    records = deepcopy(env.records)
    records[0]['definition'].update(patch)
    with pytest.raises(ResponsePolicyError, match=code):
        validate_policy_definition(env.payload['definition'], records, env.catalog)


def test_admission_checks_selected_version_and_event_without_nested_storage(policy_env, monkeypatch):
    env = policy_env
    policy = service.save(env.payload, env.session)['policy']
    policies = {policy['policy_id']: policy}
    records = {row['teaching_id']: deepcopy(row) for row in env.records}
    selected, other = env.records
    records[other['teaching_id']]['revision'] += 1

    def no_storage(*args, **kwargs):
        raise AssertionError('execution admission must use the caller-owned locked snapshot')

    monkeypatch.setattr(store, 'partition_lock', no_storage)
    def check(**patch):
        args = dict(policy_id=policy['policy_id'], policy_revision=1,
            teaching_id=selected['teaching_id'], teaching_revision=1, event=env.event,
            catalog=env.catalog, policies=policies, records=records, now=time.time())
        return service.validate_admission(**{**args, **patch})
    assert check()['policy_id'] == policy['policy_id']
    with pytest.raises(ResponsePolicyError, match='response_policy_revision_changed'):
        check(policy_revision=2)
    with pytest.raises(ResponsePolicyError, match='response_candidate_not_selected'):
        check(teaching_id='model-invented')
    with pytest.raises(ResponsePolicyError, match='trigger_event_mismatch'):
        check(event={**env.event, 'values': {'detected': False}})
    expired = {**env.event, 'deadline': time.time() - 1}
    with pytest.raises(ResponsePolicyError, match='trigger_event_expired'):
        check(event=expired)
    assert check(event=expired, require_fresh=False)['policy_id'] == policy['policy_id']
    records[selected['teaching_id']]['revision'] += 1
    with pytest.raises(ResponsePolicyError, match='candidate_revision_changed'):
        check()
    assert check(teaching_revision=2)['definition']['candidates'][0]['revision'] == 2


@pytest.mark.parametrize('status', ['disabled', 'removed'])
def test_latest_disabled_or_removed_behavior_is_never_replaced_by_old_content(policy_env, status):
    env = policy_env
    policy = service.save(env.payload, env.session)['policy']
    latest = store.commit({**env.records[0], 'desired_status': status},
                         expected_revision=1, proposal_id='unavailable-behavior')
    snapshot = service.snapshot(env.card['unit_id'], env.session)
    assert snapshot['policies'][0]['definition']['candidates'][0]['revision'] == latest['revision']
    assert snapshot['policies'][0]['validation_reasons'][0]['code'] == 'candidate_unavailable'
    with pytest.raises(ResponsePolicyError, match='candidate_unavailable'):
        validate_policy_definition(policy['definition'], store.list_records(env.card['unit_id'], space_id='main'),
                                   env.catalog)


def test_runtime_conflict_is_rejected_even_if_storage_is_inconsistent(policy_env):
    env = policy_env
    first = service.save(env.payload, env.session)['policy']
    second = {**first, 'policy_id': 'conflicting-policy'}
    with pytest.raises(ResponsePolicyError, match='response_policy_conflict'):
        match_policy(env.event, [first, second])
    assert match_policy({**env.event, 'values': {'detected': False}}, [first]) is None


def test_partition_validates_policy_identity_and_history(policy_env):
    env = policy_env
    policy = service.save(env.payload, env.session)['policy']
    with pytest.raises(ValueError, match='partition identity mismatch'):
        Partition(space_id='main', unit_id='other-device', response_policies={policy['policy_id']: policy})
    with pytest.raises(ValueError, match='history_mismatch'):
        Partition(space_id='main', unit_id=env.card['unit_id'],
                  response_policies={policy['policy_id']: {**policy, 'revision': 2}})


def test_trigger_overlap_handles_nested_parameters_and_color_categories():
    first = {'event_id': 'device.action_completed', 'where': {'source_unit_id': 'lamp',
             'action': 'BLINK', 'color': 'red', 'params': {'count': 3}}}
    blue = {'event_id': first['event_id'], 'where': {'source_unit_id': 'lamp',
            'action': 'BLINK', 'params': {'r': 0, 'g': 0, 'b': 255, 'count': 3}}}
    assert not triggers_overlap(first, blue)
    assert triggers_overlap(first, {**blue, 'where': {**blue['where'],
        'params': {'r': 255, 'g': 0, 'b': 0, 'count': 3}}})
    assert not triggers_overlap(first, {**first, 'where': {**first['where'], 'params': {'count': 4}}})


def test_configuration_write_requires_admin_session_and_current_capability(policy_env):
    env = policy_env
    with pytest.raises(training.TrainingError, match='administrator_required'):
        service.save(env.payload, {**env.session, 'actor': 'visitor'})
    with pytest.raises(training.TrainingError, match='session_expired'):
        service.save(env.payload, {**env.session, 'expires_at': 0})
    with pytest.raises(ResponsePolicyError, match='capability_changed'):
        service.save({**env.payload, 'capability_hash': '0' * 64}, env.session)
    assert service.list_policies(env.card['unit_id']) == []
