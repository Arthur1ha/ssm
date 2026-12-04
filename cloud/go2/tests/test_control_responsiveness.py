"""Background teaching reads must not occupy the robot's control event loop."""
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud.go2.command_request_checks import device  # noqa: F401
from cloud.space.execution import ExecutionContext, current_context


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    for variable in ('SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))


async def test_slow_visual_demand_does_not_delay_direct_action(device, monkeypatch):
    from cloud.go2 import service, router
    from cloud.go2.perception.vision import VisionLoop

    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    def slow_demand():
        assert threading.get_ident() != loop_thread
        assert current_context().persist is False
        entered.set()
        assert release.wait(timeout=5)
        return ()
    observed = Mock()
    monkeypatch.setattr(service, 'person_teachings', SimpleNamespace(identity_demand=slow_demand))
    monkeypatch.setattr(service, 'identity_skill', SimpleNamespace(on_vision_frame=observed))
    callback = asyncio.create_task(VisionLoop._broadcast([service._on_identity_vision_frame], {}))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        result = await asyncio.wait_for(router.go2_command(
            router.CommandRequest(cmd='Sit'), ExecutionContext('direct-user', 'visitor', False)), .5)
        assert result['result'] == 'accepted'
        device[0].send_command.assert_awaited_once_with('Sit', {}, dispatch_only=True)
        assert not callback.done()
        observed.assert_not_called()
    finally:
        release.set()
        await callback
    observed.assert_called_once()


async def test_vision_callbacks_remain_ordered_and_bounded():
    from cloud.go2.perception.vision import VisionLoop

    entered, release = asyncio.Event(), asyncio.Event()
    seen = []
    async def first(frame):
        entered.set()
        await release.wait()
        seen.append(('first', frame))
    delivery = asyncio.create_task(VisionLoop._broadcast(
        [first, lambda frame: seen.append(('second', frame))], 'original-frame'))
    await asyncio.wait_for(entered.wait(), 1)
    assert seen == []
    assert not delivery.done()
    release.set()
    await delivery
    assert seen == [('first', 'original-frame'), ('second', 'original-frame')]


async def test_connection_retired_during_background_read_cannot_deliver_old_frame(monkeypatch):
    from cloud.go2 import service

    entered, release = threading.Event(), threading.Event()
    def slow_demand():
        entered.set()
        assert release.wait(timeout=5)
        return ()
    observed = Mock()
    loop = SimpleNamespace(_generation=1)
    monkeypatch.setattr(service, 'vision_loop', loop)
    monkeypatch.setattr(service, 'person_teachings', SimpleNamespace(identity_demand=slow_demand))
    monkeypatch.setattr(service, 'identity_skill', SimpleNamespace(on_vision_frame=observed))
    delivery = asyncio.create_task(service._on_identity_vision_frame({}))
    try:
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        loop._generation += 1
    finally:
        release.set()
        await delivery
    observed.assert_not_called()


@pytest.mark.parametrize('change', ['stop', 'remove'])
async def test_retired_callbacks_are_not_invoked_after_an_async_callback(change):
    from cloud.go2.perception.vision import VisionLoop

    entered, release = asyncio.Event(), asyncio.Event()
    active = True
    async def first(_frame):
        entered.set()
        await release.wait()
    second = Mock()
    callbacks = [first, second]
    delivery = asyncio.create_task(VisionLoop._broadcast(callbacks, {}, is_current=lambda: active))
    await asyncio.wait_for(entered.wait(), 1)
    if change == 'stop':
        active = False
    else:
        callbacks.remove(second)
    release.set()
    await delivery
    second.assert_not_called()
