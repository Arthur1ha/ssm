"""Pure clock rules and exact policy-version occurrence admission."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from cloud.agents.common.training.events import event_cause, validate_trigger_event
from cloud.agents.common.training.timers import normalize_timer, timer_due, timer_event


def instant(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()


def record(rule):
    return {'unit_id': 'lamp', 'policy_id': 'timer-policy', 'revision': 2,
            'desired_status': 'enabled', 'updated_at': instant('2026-12-01T12:00'),
            'definition': {'trigger': {'event_id': 'system.timer', 'where': normalize_timer(rule)}}}


@pytest.mark.parametrize('rule', [
    {'kind': 'daily', 'time': '25:00'}, {'kind': 'once', 'at': '2026-02-30T12:00'},
    {'kind': 'delay', 'minutes': 0}, {'kind': 'delay', 'minutes': True},
    {'kind': 'delay', 'minutes': float('inf')}, {'kind': 'daily', 'time': '12:00', 'minutes': 1},
    {'kind': 'daily', 'time': '12:00', 'timezone': 'Not/AZone'},
    {'kind': 'once', 'at': '2026-03-08T02:30', 'timezone': 'America/New_York'},
    {'kind': 'once', 'at': '2026-11-01T01:30', 'timezone': 'America/New_York'},
])
def test_invalid_or_ambiguous_timer_rules_rejected(rule):
    with pytest.raises(ValueError):
        record(rule)


def test_daily_local_time_and_missed_due_are_not_replayed():
    saved = record({'kind': 'daily', 'time': '20:30'})
    assert saved['definition']['trigger']['where']['timezone'] == 'Asia/Shanghai'
    assert timer_due(saved) == instant('2026-12-01T20:30')
    assert timer_due(saved, after=instant('2026-12-01T21:00')) == instant('2026-12-02T20:30')


def test_delay_uses_current_confirmed_policy_version_anchor():
    saved = record({'kind': 'delay', 'minutes': 5})
    first = timer_due(saved)
    assert first == saved['updated_at'] + 300
    assert timer_due(saved, after=first) is None
    changed = {**saved, 'revision': 3, 'updated_at': saved['updated_at'] + 60}
    assert timer_due(changed) == first + 60


def test_once_uses_persisted_timezone_and_does_not_catch_up():
    saved = record({'kind': 'once', 'at': '2026-12-02T09:00'})
    due = instant('2026-12-02T09:00')
    assert timer_due(saved) == due
    assert timer_due(saved, after=due + 60) is None


def test_occurrence_binds_exact_policy_target_version_and_due():
    saved = record({'kind': 'delay', 'minutes': 5})
    due = timer_due(saved)
    event = timer_event(saved, due, goal_revision=7)
    assert timer_event(saved, int(due))['event_id'] == event['event_id']
    trigger = saved['definition']['trigger']
    validate_trigger_event(trigger, event, {}, record=saved, now=due + 1)
    assert event_cause(event)['response_policy_revision'] == saved['revision']
    assert 'teaching_id' not in event and 'teaching_revision' not in event
    for changes in ({'revision': 3}, {'policy_id': 'other'}, {'unit_id': 'other'}, {'updated_at': due}):
        with pytest.raises(ValueError):
            validate_trigger_event(trigger, event, {}, record={**saved, **changes}, now=due + 1)
    for now in (due - 1, due + 5):
        with pytest.raises(ValueError):
            validate_trigger_event(trigger, event, {}, record=saved, now=now)


def test_timer_cannot_be_created_or_admitted_with_a_retired_teaching_identity():
    saved = record({'kind': 'delay', 'minutes': 5})
    due = timer_due(saved)
    legacy = {key: value for key, value in saved.items() if key != 'policy_id'}
    legacy['teaching_id'] = 'old-teaching'
    with pytest.raises(ValueError, match='timer_requires_response_policy'):
        timer_event(legacy, due)
    event = timer_event(saved, due)
    for patch in ({'teaching_id': 'old-teaching'}, {'teaching_revision': 1},
                  {'response_policy_id': None}, {'response_policy_revision': True}):
        with pytest.raises(ValueError):
            validate_trigger_event(saved['definition']['trigger'], {**event, **patch}, {},
                                   record=saved, now=due + 1)
