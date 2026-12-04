"""Pure timer contracts and exact confirmed-version occurrence admission."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from zoneinfo import ZoneInfo

import pytest

from cloud.agents.common.training.catalog import catalog_for, capability_matches
from cloud.agents.common.training.events import event_cause, validate_trigger_event
from cloud.agents.common.training.policy import training_event_candidates, validate_definition
from cloud.agents.common.training.timers import normalize_timer, timer_due, timer_event
from cloud.agents.common.training.shared_event_checks import lamp


def instant(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()


def record(rule):
    card = lamp()
    catalog = catalog_for(card, source_cards={})
    edge = next(row for row in catalog['transitions'] if row['action'] == 'BLINK' and row['src'] == 'OFF')
    definition = validate_definition({'steps': [{'transition_ids': [edge['id']], 'conditions': [],
        'defaults': {'count': 3}, 'goal_state': None}], 'origins': ['agent_autonomous'],
        'cooldown_s': None, 'trigger': {'event_id': 'system.timer', 'where': rule}}, catalog)
    return {'unit_id': 'lamp', 'teaching_id': 'timer-teaching', 'revision': 2, 'loaded_revision': 2,
            'desired_status': 'enabled', 'updated_at': instant('2026-12-01T12:00'),
            'capability_hash': catalog['hash'], 'definition': definition}, catalog


@pytest.mark.parametrize('rule', [
    {'kind': 'daily', 'time': '25:00'}, {'kind': 'once', 'at': '2026-02-30T12:00'},
    {'kind': 'delay', 'minutes': 0}, {'kind': 'delay', 'minutes': True},
    {'kind': 'delay', 'minutes': float('inf')}, {'kind': 'daily', 'time': '12:00', 'minutes': 1},
    {'kind': 'daily', 'time': '12:00', 'timezone': 'Not/AZone'},
])
def test_invalid_timer_rules_rejected(rule):
    with pytest.raises(ValueError):
        record(rule)


def test_daily_local_time_and_missed_due_are_not_replayed():
    saved, _ = record({'kind': 'daily', 'time': '20:30'})
    assert saved['definition']['trigger']['where']['timezone'] == 'Asia/Shanghai'
    assert timer_due(saved) == instant('2026-12-01T20:30')
    assert timer_due(saved, after=instant('2026-12-01T21:00')) == instant('2026-12-02T20:30')


def test_delay_uses_current_confirmed_version_anchor():
    saved, _ = record({'kind': 'delay', 'minutes': 5})
    first = timer_due(saved)
    assert first == saved['updated_at'] + 300
    assert timer_due(saved, after=first) is None
    changed = {**saved, 'revision': 3, 'updated_at': saved['updated_at'] + 60}
    assert timer_due(changed) == first + 60


def test_version_anchor_is_actual_commit_time_not_draft_time(monkeypatch):
    from types import SimpleNamespace
    from cloud.agents.common.training import store
    from cloud.agents.common.training.models import Partition
    saved, _ = record({'kind': 'delay', 'minutes': 5})
    proposed = {**saved, 'schema_version': 2, 'space_id': 'main', 'name': '延时提醒',
                'source_text': '确认后五分钟提醒', 'history': [], 'created_at': 100.,
                'updated_at': 100., 'loaded_revision': None, 'revision': 1}
    data = Partition(space_id='main', unit_id='lamp').model_dump()
    monkeypatch.setattr(store, 'time', SimpleNamespace(time=lambda: 1000.))
    first = store.commit_locked(data, proposed, expected_revision=0, proposal_id='first')
    assert first['updated_at'] == 1000 and timer_due(first) == 1300
    monkeypatch.setattr(store, 'time', SimpleNamespace(time=lambda: 2000.))
    second = store.commit_locked(data, first, expected_revision=1, proposal_id='second')
    assert second['revision'] == 2 and timer_due(second) == 2300
    assert second['history'][0]['updated_at'] == 1000


def test_once_time_is_rechecked_when_user_confirms(monkeypatch):
    from cloud.agents.common.training import service
    saved, _ = record({'kind': 'once', 'at': '2026-12-02T09:00'})
    monkeypatch.setattr(service, '_now', lambda: instant('2026-12-02T09:01'))
    with pytest.raises(service.TrainingError, match='timer_time_must_be_future'):
        service._commit({}, saved, 0, 'expired-draft')


def test_proposal_and_confirm_persist_default_timezone(monkeypatch, tmp_path):
    import time
    from cloud.agents.common.training import catalog as catalogs, service, store
    saved, catalog = record({'kind': 'delay', 'minutes': 5})
    card = lamp()
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path))
    monkeypatch.setattr(catalogs, 'event_sources_for', lambda *_args: [])
    monkeypatch.setattr(service, '_targets', lambda _space: {'lamp': card})
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    session = {'session_id': 'timeradmin', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}
    session['training_source'] = service.UserText('timeradmin', '五分钟后提醒')
    definition = deepcopy(saved['definition'])
    definition['trigger']['where'].pop('timezone')
    proposal = service.propose({'unit_id': 'lamp', 'operation': 'create',
        'name': '延时提醒', 'definition': definition, 'expected_revision': 0,
        'capability_hash': catalog['hash']}, session)
    assert proposal['after']['definition']['trigger']['where']['timezone'] == 'Asia/Shanghai'
    confirmed = service.confirm(proposal['proposal_id'], 0, session)
    assert confirmed['definition']['trigger']['where']['timezone'] == 'Asia/Shanghai'
    assert store.list_records('lamp', space_id='main')[0]['updated_at'] == confirmed['updated_at']


def test_once_uses_persisted_timezone_and_does_not_catch_up():
    saved, _ = record({'kind': 'once', 'at': '2026-12-02T09:00'})
    due = instant('2026-12-02T09:00')
    assert timer_due(saved) == due
    assert timer_due(saved, after=due + 60) is None


def test_occurrence_binds_one_target_teaching_version_and_due():
    saved, catalog = record({'kind': 'delay', 'minutes': 5})
    due = timer_due(saved)
    event = timer_event(saved, due, goal_revision=7)
    assert timer_event(saved, int(due))['event_id'] == event['event_id']
    validate_trigger_event(saved['definition']['trigger'], event, catalog, record=saved, now=due + 1)
    assert event_cause(event)['teaching_revision'] == saved['revision']
    for changes in ({'revision': 3}, {'teaching_id': 'other'}, {'unit_id': 'other'}, {'updated_at': due}):
        with pytest.raises(ValueError):
            validate_trigger_event(saved['definition']['trigger'], event, catalog,
                                   record={**saved, **changes}, now=due + 1)
    with pytest.raises(ValueError):
        validate_trigger_event(saved['definition']['trigger'], event, catalog, record=saved, now=due - 1)
    with pytest.raises(ValueError):
        validate_trigger_event(saved['definition']['trigger'], event, catalog, record=saved, now=due + 5)
    facts = {'state': {'ism': 'OFF'}, 'state_fresh': True}
    other = {**saved, 'teaching_id': 'other'}
    candidates = training_event_candidates(event, [saved, other], catalog, facts, now=due + 1)
    assert [item['teaching_id'] for item in candidates] == [saved['teaching_id']]


def test_previous_shared_contract_hash_remains_compatible_without_timer_permission():
    from cloud.agents.common.training.events import LEGACY_SHARED_EVENTS
    saved, catalog = record({'kind': 'daily', 'time': '20:30'})
    previous = {key: deepcopy(catalog[key]) for key in ('unit_id', 'transitions', 'state_fields', 'events', 'limits')}
    # Reconstruct the actual pre-timer RGB contract, before category fields.
    old_events = {event['id']: event for event in LEGACY_SHARED_EVENTS}
    previous['events'] = [deepcopy(old_events.get(event['id'], event)) for event in previous['events']
                          if event['id'] != 'system.timer']
    for edge in previous['transitions']:
        edge['events'] = [event for event in edge['events'] if event != 'system.timer']
    old_hash = hashlib.sha256(json.dumps(previous, sort_keys=True, ensure_ascii=False,
                                        separators=(',', ':')).encode()).hexdigest()
    assert old_hash in catalog['compatible_hashes']
    old = deepcopy(saved)
    old['capability_hash'] = old_hash
    assert not capability_matches(old, catalog)
    old['definition']['trigger'] = {'event_id': 'sensor.sound_detected', 'where': {'detected': True}}
    assert capability_matches(old, catalog)
