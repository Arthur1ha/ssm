"""Policies share the server clock without impersonating teaching occurrences."""
from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from cloud.agents.common.training.events import event_cause
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.agents.common.training.responses.validation import ResponsePolicyError, match_policy
from cloud.agents.common.training.timers import timer_due, timer_event
from cloud.space.timers import TimerRuntime, _current_targets


def timed_policy(env, monkeypatch, *, at=1000., minutes=1):
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda: at))
    payload = deepcopy(env.payload)
    payload['definition']['trigger'] = {'event_id': 'system.timer',
                                         'where': {'kind': 'delay', 'minutes': minutes}}
    return service.save(payload, env.session)['policy']


def test_policy_timer_identity_and_causal_provenance_are_distinct_from_behavior(policy_env, monkeypatch):
    env = policy_env
    policy = timed_policy(env, monkeypatch)
    due = timer_due(policy)
    occurrence = timer_event(policy, due, goal_revision=7)
    assert occurrence['response_policy_id'] == policy['policy_id']
    assert occurrence['response_policy_revision'] == 1
    assert 'teaching_id' not in occurrence and 'teaching_revision' not in occurrence
    assert event_cause(occurrence)['response_policy_id'] == policy['policy_id']
    assert match_policy(occurrence, [policy])['policy_id'] == policy['policy_id']
    assert match_policy({**occurrence, 'response_policy_revision': 2}, [policy]) is None
    selected = env.records[0]
    args = dict(policy_id=policy['policy_id'], policy_revision=1,
        teaching_id=selected['teaching_id'], teaching_revision=1, event=occurrence,
        catalog=env.catalog, policies=[policy], records=env.records, now=due)
    assert service.validate_admission(**args)['policy_id'] == policy['policy_id']
    for patch in ({'response_policy_id': selected['teaching_id']}, {'response_policy_revision': 2},
                  {'teaching_id': selected['teaching_id']}, {'due_at': due + 1}):
        with pytest.raises(ResponsePolicyError):
            service.validate_admission(**{**args, 'event': {**occurrence, **patch}})


def test_timer_reader_uses_valid_current_policy_versions(policy_env, monkeypatch):
    policy = timed_policy(policy_env, monkeypatch)
    assert [row['policy_id'] for row in _current_targets() if 'policy_id' in row] == [policy['policy_id']]
    from cloud.agents.common.training import store
    latest = store.commit(policy_env.records[0], expected_revision=1, proposal_id='behavior-edited')
    current, = [row for row in _current_targets() if 'policy_id' in row]
    assert current['definition']['candidates'][0]['revision'] == latest['revision']
    assert current['revision'] == policy['revision']
    assert timer_due(current) == timer_due(policy)


@pytest.mark.asyncio
async def test_policy_timers_claim_once_and_never_catch_up_after_restart(policy_env, monkeypatch, tmp_path):
    policy = timed_policy(policy_env, monkeypatch)
    records, clock, sent = [policy], [1001.], []
    def runtime(directory=tmp_path / 'claims'):
        return TimerRuntime(sent.append, read_targets=lambda: deepcopy(records),
            clock=lambda: clock[0], directory=directory, goal_revision=lambda: 7)
    first, second = runtime(), runtime()
    await first.poll()
    await second.poll()
    clock[0] = 1060.
    await first.poll()
    await second.poll()
    await first.wait_deliveries()
    await second.wait_deliveries()
    assert len(sent) == 1 and sent[0]['response_policy_id'] == policy['policy_id']
    row = json.loads(next((tmp_path / 'claims').glob('*.json')).read_text())
    assert row['response_policy_revision'] == 1 and 'teaching_id' not in row
    clock[0] = 1061.
    restarted = runtime(tmp_path / 'restart')
    await restarted.poll()
    await restarted.wait_deliveries()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_policy_edit_reanchors_delay_and_revokes_old_schedule(policy_env, monkeypatch, tmp_path):
    env = policy_env
    records = [timed_policy(env, monkeypatch)]
    clock, sent = [1001.], []
    scheduler = TimerRuntime(sent.append, read_targets=lambda: deepcopy(records),
        clock=lambda: clock[0], directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await scheduler.poll()
    old = records[0]
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda: 1030.))
    records[0] = service.save({**env.payload, 'policy_id': old['policy_id'],
        'definition': old['definition'], 'expected_revision': 1}, env.session)['policy']
    clock[0] = 1060.
    await scheduler.poll()
    assert not sent
    clock[0] = 1090.
    await scheduler.poll()
    await scheduler.wait_deliveries()
    assert len(sent) == 1 and sent[0]['response_policy_revision'] == 2
    assert sent[0]['due_at'] == 1090.


def test_once_policy_rejects_past_time_at_save(policy_env, monkeypatch):
    env = policy_env
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda: 2000.))
    payload = deepcopy(env.payload)
    payload['definition']['trigger'] = {'event_id': 'system.timer',
        'where': {'kind': 'once', 'at': '1970-01-01T00:01', 'timezone': 'UTC'}}
    with pytest.raises(ResponsePolicyError, match='timer_time_must_be_future'):
        service.save(payload, env.session)
