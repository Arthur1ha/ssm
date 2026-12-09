"""Lifecycle facts share the existing ingress and trusted goal boundaries."""
from copy import deepcopy
import time

import pytest

from cloud.api.timer_ingress_checks import ingress


def occurrence(source='go2', **changes):
    now = time.time()
    return {'id': 'device.execution', 'event_id': 'execution-1',
            'source_unit_id': source, 'goal_revision': 7,
            'ts': now, 'deadline': now + 5,
            'values': {'execution_kind': 'behavior', 'execution_id': 'welcome',
                       'phase': 'started', 'revision': 1, 'run_id': 'welcome-run'},
            'causal_chain': [], **changes}


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['go2', 'lamp'])
async def test_execution_event_routes_to_other_device_with_original_identity(monkeypatch, source):
    deliver, lamp, dog = ingress(monkeypatch)
    event = occurrence(source)
    original = deepcopy(event)
    await deliver(event)
    assert event == original
    if source == 'go2':
        lamp.push_training_event.assert_called_once_with(event)
        dog.assert_not_awaited()
    else:
        lamp.push_training_event.assert_not_called()
        dog.assert_awaited_once_with(event)


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['started', 'ended', 'failed', 'cancelled'])
async def test_execution_event_keeps_each_phase_and_rejects_superseded_goal(monkeypatch, phase):
    deliver, lamp, dog = ingress(monkeypatch)
    event = occurrence()
    event['values']['phase'] = phase
    assert (await deliver({**event, 'goal_revision': 6}))['reason'] == 'newer_user_goal'
    lamp.push_training_event.assert_not_called()
    dog.assert_not_awaited()
    await deliver(event)
    assert lamp.push_training_event.call_args.args[0]['values']['phase'] == phase
