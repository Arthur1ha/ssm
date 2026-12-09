"""Atomic teaching authoring uses only temporary partitions and fake Card facts."""
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from cloud.agents.common.training import authoring, service, store
from cloud.agents.common.training.models import TeachingProposalRequest
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


@pytest.fixture
def bundle_env(policy_env):
    env = policy_env
    env.session = {**env.session, 'training_source': service.UserText(
        env.session['session_id'], '请记住我的行为和响应要求', 'authoring-run')}
    env.behavior = {'key': 'dance', 'operation': 'create', 'name': '跳舞',
        'definition': authoring.authored_definition(env.records[0]['definition'])}
    env.behavior['definition']['steps'] = [deepcopy(row['definition']['steps'][0]) for row in env.records]
    env.rule = {'operation': 'create', 'name': '看到信号就跳舞', 'definition': {
        'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
        'mode': 'fixed', 'candidates': [{'behavior_key': 'dance'}]}}
    env.payload = {'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
                   'behaviors': [env.behavior], 'policies': [env.rule]}
    return env


def test_one_confirmation_commits_behavior_and_exact_policy_reference_once(bundle_env):
    env = bundle_env
    before = deepcopy(env.records)
    proposal = service.propose(env.payload, env.session)
    assert proposal['request']['policies'][0]['definition']['candidates'][0]['behavior_key'] == 'dance'
    assert proposal['saved'] is False and proposal['executed'] is False
    assert store.list_records(env.card['unit_id'], space_id='main') == before
    saved = service.confirm(proposal['proposal_id'], 0, env.session, capability_hash=env.catalog['hash'])
    behavior, = saved['behaviors']
    policy, = saved['policies']
    assert behavior['definition']['reusable'] is True
    assert behavior['definition']['trigger'] is None and behavior['loaded_revision'] is None
    assert policy['definition']['candidates'][0]['teaching_id'] == behavior['teaching_id']
    assert policy['definition']['candidates'][0]['revision'] == behavior['revision'] == 1
    assert service.confirm(proposal['proposal_id'], 0, env.session) == saved
    assert len(store.list_records(env.card['unit_id'], space_id='main')) == len(before) + 1
    assert service.get_proposal(proposal['proposal_id'], env.session)['status'] == 'confirmed'


@pytest.mark.parametrize('origins', [None, ['user_delegated'], ['agent_autonomous']])
def test_saved_behavior_is_callable_from_a_later_confirmed_response(bundle_env, origins):
    env = bundle_env
    if origins is None:
        env.behavior['definition'].pop('origins')
    else:
        env.behavior['definition']['origins'] = origins
    proposal = service.propose({**env.payload, 'policies': []}, env.session)
    expected = ['user_delegated', 'agent_autonomous']
    assert proposal['behaviors'][0]['after']['definition']['origins'] == expected
    assert store.list_records(env.card['unit_id'], space_id='main') == env.records
    saved = service.confirm(proposal['proposal_id'], 0, env.session)
    behavior, = saved['behaviors']
    assert behavior['definition']['origins'] == expected
    assert saved['policies'] == []
    env.rule['definition']['candidates'] = [{
        'teaching_id': behavior['teaching_id'], 'revision': behavior['revision']}]
    response = service.propose({**env.payload, 'behaviors': []}, env.session)
    confirmed = service.confirm(response['proposal_id'], 0, env.session)
    assert confirmed['policies'][0]['definition']['candidates'][0]['teaching_id'] == behavior['teaching_id']
    assert confirmed['behaviors'] == []


def test_revision_repairs_call_sources_without_rewriting_original_history(bundle_env):
    env = bundle_env
    original = deepcopy(env.records[0])
    original['definition']['steps'] = deepcopy(env.behavior['definition']['steps'])
    original['definition']['origins'] = ['user_delegated']
    original = store.commit(original, expected_revision=1, proposal_id='manual-only-fixture')
    env.behavior.update(operation='update', teaching_id=original['teaching_id'],
                        expected_revision=original['revision'],
                        definition=authoring.authored_definition(original['definition']))
    proposal = service.propose(env.payload, env.session)
    assert next(row for row in store.list_records(env.card['unit_id'], space_id='main')
                if row['teaching_id'] == original['teaching_id']) == original
    saved = service.confirm(proposal['proposal_id'], 0, env.session)
    behavior, = saved['behaviors']
    assert behavior['teaching_id'] == original['teaching_id']
    assert behavior['definition']['origins'] == ['user_delegated', 'agent_autonomous']
    assert behavior['history'][-1]['definition']['origins'] == ['user_delegated']


def test_policy_only_bundle_reuses_existing_behaviors_without_copying(bundle_env):
    env = bundle_env
    env.payload['behaviors'] = []
    env.rule['definition'].update(mode='agent', instructions='适合时跳舞，否则暂不行动', candidates=[{
        'teaching_id': row['teaching_id'], 'revision': row['revision'], 'situation': row['name']}
        for row in env.records])
    draft = service.propose(env.payload, env.session)
    saved = service.confirm(draft['proposal_id'], 0, env.session)
    assert saved['behaviors'] == []
    assert store.list_records(env.card['unit_id'], space_id='main') == env.records
    assert len(saved['policies'][0]['definition']['candidates']) == 2


def test_independent_responses_share_one_complete_chain_without_splitting_or_copying(bundle_env):
    env = bundle_env
    env.behavior['name'] = '先招呼再表演'
    env.behavior['definition']['steps'] = [
        deepcopy(row['definition']['steps'][0]) for row in env.records]
    second = deepcopy(env.rule)
    second['name'] = '另一个独立信号'
    second['definition']['trigger']['where']['detected'] = False
    env.payload['policies'].append(second)
    draft = service.propose(env.payload, env.session)
    assert len(draft['behaviors']) == 1 and len(draft['policies']) == 2
    saved = service.confirm(draft['proposal_id'], 0, env.session)
    behavior, = saved['behaviors']
    assert [step['transition_ids'] for step in behavior['definition']['steps']] == [
        step['transition_ids'] for step in env.behavior['definition']['steps']]
    assert all(rule['definition']['candidates'][0]['teaching_id'] == behavior['teaching_id']
               for rule in saved['policies'])
    assert len(store.list_records(env.card['unit_id'], space_id='main')) == len(env.records) + 1


def test_candidate_update_before_confirmation_follows_latest_behavior(bundle_env):
    env = bundle_env
    env.rule['definition']['candidates'] = [{
        'teaching_id': env.records[0]['teaching_id'], 'revision': 1}]
    draft = service.propose(env.payload, env.session)
    latest = store.commit(env.records[0], expected_revision=1, proposal_id='concurrent-update')
    preview = service.get_proposal(draft['proposal_id'], env.session)
    assert preview['confirmation_allowed']
    assert preview['policies'][0]['after']['definition']['candidates'][0]['revision'] == latest['revision']
    saved = service.confirm(draft['proposal_id'], 0, env.session)
    assert saved['policies'][0]['definition']['candidates'][0]['revision'] == latest['revision']
    assert len(saved['behaviors']) == 1


def test_removed_candidate_at_confirmation_cannot_partially_commit_new_behavior(bundle_env):
    env = bundle_env
    env.rule['definition']['candidates'] = [{
        'teaching_id': env.records[0]['teaching_id'], 'revision': 1}]
    draft = service.propose(env.payload, env.session)
    store.commit({**env.records[0], 'desired_status': 'removed'},
                 expected_revision=1, proposal_id='concurrent-removal')
    before = store.list_records(env.card['unit_id'], space_id='main')
    with pytest.raises(service.TrainingError, match='candidate_unavailable'):
        service.confirm(draft['proposal_id'], 0, env.session)
    assert store.list_records(env.card['unit_id'], space_id='main') == before
    assert responses.list_policies(env.card['unit_id']) == []
    assert service.get_proposal(draft['proposal_id'], env.session)['confirmation_allowed'] is False


def test_bundle_can_update_behavior_and_reference_its_new_version(bundle_env):
    env = bundle_env
    record = env.records[0]
    env.behavior.update(operation='update', teaching_id=record['teaching_id'], expected_revision=1)
    draft = service.propose(env.payload, env.session)
    assert draft['policies'][0]['after']['definition']['candidates'][0]['revision'] == 2
    saved = service.confirm(draft['proposal_id'], 0, env.session)
    assert saved['behaviors'][0]['revision'] == 2
    assert saved['policies'][0]['definition']['candidates'][0]['revision'] == 2


@pytest.mark.parametrize('field,value', [('reusable', True), ('trigger', None), ('situation', 'busy'),
                                        ('emotion', 'happy'), ('cooldown_s', 10)])
def test_authored_behavior_never_accepts_legacy_start_fields(bundle_env, field, value):
    payload = deepcopy(bundle_env.payload)
    payload['behaviors'][0]['definition'][field] = value
    with pytest.raises(ValueError):
        TeachingProposalRequest.model_validate(payload)


def test_candidate_references_are_exclusive_and_cross_unit_records_are_rejected(bundle_env):
    env = bundle_env
    payload = deepcopy(env.payload)
    payload['policies'][0]['definition']['candidates'][0].update(teaching_id='old', revision=1)
    with pytest.raises(ValueError, match='candidate_reference_must_be_exclusive'):
        TeachingProposalRequest.model_validate(payload)
    payload = deepcopy(env.payload)
    payload['policies'][0]['definition']['candidates'] = [{'teaching_id': 'other-unit-behavior', 'revision': 1}]
    with pytest.raises(service.TrainingError, match='candidate_unavailable'):
        service.propose(payload, env.session)


def test_once_timer_is_rechecked_at_confirmation_without_partial_behavior(bundle_env, monkeypatch):
    env = bundle_env
    now = [1900000000.0]
    monkeypatch.setattr(service, '_now', lambda: now[0])
    env.session['expires_at'] = now[0] + 1000
    at = datetime.fromtimestamp(now[0] + 120, ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%dT%H:%M')
    env.rule['definition']['trigger'] = {'event_id': 'system.timer', 'where': {'kind': 'once', 'at': at}}
    draft = service.propose(env.payload, env.session)
    before = store.list_records(env.card['unit_id'], space_id='main')
    now[0] += 180
    with pytest.raises(service.TrainingError, match='timer_time_must_be_future'):
        service.confirm(draft['proposal_id'], 0, env.session)
    assert store.list_records(env.card['unit_id'], space_id='main') == before
    assert responses.list_policies(env.card['unit_id']) == []


def test_delay_timer_anchors_to_confirmation_and_superseded_bundle_is_inactive(bundle_env, monkeypatch):
    env = bundle_env
    now = [1900000000.0]
    monkeypatch.setattr(service, '_now', lambda: now[0])
    monkeypatch.setattr(responses.time, 'time', lambda: now[0])
    env.session['expires_at'] = now[0] + 1000
    env.rule['definition']['trigger'] = {'event_id': 'system.timer', 'where': {'kind': 'delay', 'minutes': 5}}
    draft = service.propose(env.payload, env.session)
    next_payload = {**deepcopy(env.payload), 'supersedes_proposal_id': draft['proposal_id']}
    revised = service.propose(next_payload, env.session)
    with pytest.raises(service.TrainingError, match='proposal_superseded'):
        service.confirm(draft['proposal_id'], 0, env.session)
    now[0] += 100
    saved = service.confirm(revised['proposal_id'], 0, env.session)
    from cloud.agents.common.training.timers import timer_due
    policy, = saved['policies']
    assert policy['updated_at'] == now[0]
    assert timer_due(policy) == now[0] + 300


def test_retired_partition_and_drafts_are_left_unread_and_untouched(bundle_env):
    env = bundle_env
    new = store._path(env.card['unit_id'], 'main')
    old = new.parents[2] / 'main' / f"{env.card['unit_id']}.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"schema_version":2,"retired":"must remain untouched"}')
    assert 'v3' in new.parts
    assert 'retired' not in store.list_records(env.card['unit_id'], space_id='main')
    with pytest.raises(service.TrainingError, match='proposal_not_found'):
        service.confirm('old-draft', 0, env.session)
    assert old.read_text() == '{"schema_version":2,"retired":"must remain untouched"}'


def test_draft_revision_retains_reserved_behavior_and_policy_identities(bundle_env):
    env = bundle_env
    first = service.propose(env.payload, env.session)
    revised_payload = {**deepcopy(env.payload), 'supersedes_proposal_id': first['proposal_id']}
    revised_payload['behaviors'][0]['name'] = '换个跳舞名称'
    revised = service.propose(revised_payload, env.session)
    assert revised['behaviors'][0]['after']['teaching_id'] == first['behaviors'][0]['after']['teaching_id']
    assert revised['policies'][0]['after']['policy_id'] == first['policies'][0]['after']['policy_id']
    assert revised['policies'][0]['after']['definition']['candidates'] == first['policies'][0]['after']['definition']['candidates']


@pytest.mark.parametrize('missing', ['behaviors', 'policies'])
def test_partial_draft_revision_cannot_drop_other_bundle_objects(bundle_env, missing):
    env = bundle_env
    first = service.propose(env.payload, env.session)
    revised = {**deepcopy(env.payload), 'supersedes_proposal_id': first['proposal_id']}
    revised[missing] = []
    with pytest.raises(service.TrainingError, match='teaching_bundle_incomplete'):
        service.propose(revised, env.session)
    assert service.get_proposal(first['proposal_id'], env.session)['status'] == 'pending'


def test_draft_revision_cannot_change_the_existing_behavior_base(bundle_env):
    env = bundle_env
    env.behavior.update(operation='update', teaching_id=env.records[0]['teaching_id'], expected_revision=1)
    first = service.propose(env.payload, env.session)
    revised = {**deepcopy(env.payload), 'supersedes_proposal_id': first['proposal_id']}
    revised['behaviors'][0]['teaching_id'] = env.records[1]['teaching_id']
    with pytest.raises(service.TrainingError, match='proposal_base_mismatch'):
        service.propose(revised, env.session)
    assert service.get_proposal(first['proposal_id'], env.session)['status'] == 'pending'


def test_once_expiring_during_record_staging_rolls_back_the_whole_confirmation(bundle_env, monkeypatch):
    env = bundle_env
    now = [1900000000.0]
    monkeypatch.setattr(service, '_now', lambda: now[0])
    env.session['expires_at'] = now[0] + 1000
    at = datetime.fromtimestamp(now[0] + 120, ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%dT%H:%M')
    env.rule['definition']['trigger'] = {'event_id': 'system.timer', 'where': {'kind': 'once', 'at': at}}
    draft = service.propose(env.payload, env.session)
    before = store.list_records(env.card['unit_id'], space_id='main')
    commit = service._commit
    def stage(*args, **kwargs):
        result = commit(*args, **kwargs)
        now[0] += 180
        return result
    monkeypatch.setattr(service, '_commit', stage)
    with pytest.raises(service.TrainingError, match='timer_time_must_be_future'):
        service.confirm(draft['proposal_id'], 0, env.session)
    assert store.list_records(env.card['unit_id'], space_id='main') == before
    assert responses.list_policies(env.card['unit_id']) == []


def test_proposal_identity_never_grants_another_session_read_or_write_access(bundle_env):
    env = bundle_env
    draft = service.propose(env.payload, env.session)
    other = {**env.session, 'session_id': 'different-admin-session'}
    for operation in (service.get_proposal, service.cancel):
        with pytest.raises(service.TrainingError, match='proposal_not_found'):
            operation(draft['proposal_id'], other)
    with pytest.raises(service.TrainingError, match='proposal_not_found'):
        service.confirm(draft['proposal_id'], 0, other)
    assert service.list_proposals(other)['proposals'] == []
    with pytest.raises(service.TrainingError, match='trusted_user_text_required'):
        service.propose(env.payload, other)
    assert service.get_proposal(draft['proposal_id'], env.session)['status'] == 'pending'


def test_cancelled_bundle_cannot_save_and_joint_removal_is_atomic(bundle_env):
    env = bundle_env
    cancelled = service.propose(env.payload, env.session)
    assert service.cancel(cancelled['proposal_id'], env.session)['status'] == 'cancelled'
    with pytest.raises(service.TrainingError, match='proposal_cancelled'):
        service.confirm(cancelled['proposal_id'], 0, env.session)
    assert responses.list_policies(env.card['unit_id']) == []
    draft = service.propose(env.payload, env.session)
    saved = service.confirm(draft['proposal_id'], 0, env.session)
    removal = service.propose({'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
        'behaviors': [{'key': 'dance', 'operation': 'remove',
            'teaching_id': saved['behaviors'][0]['teaching_id'], 'expected_revision': 1}],
        'policies': [{'operation': 'remove', 'policy_id': saved['policies'][0]['policy_id'],
                      'expected_revision': 1}]}, env.session)
    removed = service.confirm(removal['proposal_id'], 0, env.session)
    assert removed['behaviors'][0]['desired_status'] == removed['policies'][0]['desired_status'] == 'removed'
    assert removed['behaviors'][0]['revision'] == removed['policies'][0]['revision'] == 2
