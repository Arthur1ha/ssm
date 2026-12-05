"""Real server clock to the shared ingress, without MQTT/model/hardware."""
import ast
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import time

import pytest

from cloud.space.timers import TimerRuntime


def ingress(monkeypatch, *, lamp_accepts=True):
    from cloud.go2 import shared_events
    from cloud.space import user_goals
    monkeypatch.setattr(user_goals, 'get_goal_registry', lambda: SimpleNamespace(
        is_current=lambda revision: revision == 7))
    go2 = AsyncMock(return_value={'result': 'blocked', 'error': 'device_busy'})
    monkeypatch.setattr(shared_events, 'handle_shared_event', go2)
    lamp = SimpleNamespace(_find_led_unit=lambda: 'lamp',
                           push_training_event=Mock(return_value=lamp_accepts))
    tree = ast.parse(Path('cloud/api/main.py').read_text())
    function = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == '_deliver_shared_event')
    scope = {'esp32_agent_mod': SimpleNamespace(get_agent=lambda: lamp)}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<shared-ingress>', 'exec'), scope)
    return scope['_deliver_shared_event'], lamp, go2


@pytest.mark.asyncio
async def test_timer_routes_only_to_its_target_and_preserves_gate_result(monkeypatch):
    deliver, lamp, go2 = ingress(monkeypatch)
    event = {'id': 'system.timer', 'source_unit_id': 'system', 'target_unit_id': 'go2',
             'goal_revision': 7}
    result = await deliver(event)
    assert result == {'result': 'blocked', 'error': 'device_busy'}
    lamp.push_training_event.assert_not_called()
    go2.assert_awaited_once_with(event)
    go2.reset_mock()
    result = await deliver({**event, 'target_unit_id': 'lamp'})
    assert result['status'] == 'dispatched' and result['reason'] == 'lamp_event_queued'
    go2.assert_not_awaited()


@pytest.mark.asyncio
async def test_unavailable_lamp_and_old_goal_remain_observable(monkeypatch):
    deliver, lamp, go2 = ingress(monkeypatch, lamp_accepts=False)
    event = {'id': 'system.timer', 'source_unit_id': 'system', 'target_unit_id': 'lamp',
             'goal_revision': 7}
    assert (await deliver(event))['reason'] == 'lamp_timer_unavailable'
    lamp.push_training_event.reset_mock()
    assert (await deliver({**event, 'goal_revision': 6}))['reason'] == 'newer_user_goal'
    assert (await deliver({**event, 'target_unit_id': 'removed'}))['reason'] == 'timer_target_unavailable'
    lamp.push_training_event.assert_not_called()
    go2.assert_not_awaited()


@pytest.mark.asyncio
async def test_running_server_clock_delivers_once_without_a_browser(monkeypatch, tmp_path):
    deliver, lamp, go2 = ingress(monkeypatch)
    records, received = [], asyncio.Event()

    async def observe(event):
        result = await deliver(event)
        received.set()
        return result

    runtime = TimerRuntime(observe, read_targets=lambda: deepcopy(records),
        directory=tmp_path, goal_revision=lambda: 7, poll_interval=.05)
    runtime.start()
    anchor = time.time()
    records.append({'unit_id': 'lamp', 'space_id': 'main', 'policy_id': 'confirmed-timer',
        'revision': 1, 'desired_status': 'enabled', 'updated_at': anchor,
        'definition': {'trigger': {'event_id': 'system.timer', 'where': {
            'kind': 'delay', 'minutes': .005, 'timezone': 'Asia/Shanghai'}}}})
    try:
        await asyncio.wait_for(received.wait(), 5)
        await runtime.wait_deliveries()
        await runtime.poll()
        await runtime.wait_deliveries()
        lamp.push_training_event.assert_called_once()
        event = lamp.push_training_event.call_args.args[0]
        assert event['due_at'] == anchor + .3
        assert event['target_unit_id'] == 'lamp' and event['response_policy_revision'] == 1
        assert event['ts'] <= time.time() < event['deadline']
        go2.assert_not_awaited()
    finally:
        await runtime.stop()
