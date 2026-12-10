"""Offline lifecycle checks for the shared physical velocity writer."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from cloud.go2.move_control_checks import robot_at_stand
from cloud.go2.motion import COMMAND_TTL_S, VelocityDeadlines


@pytest.fixture
def motion_robot(monkeypatch):
    monkeypatch.setattr('cloud.observability.emit_agent_event', lambda *_a, **_kw: None)
    robot, rpc, packets = robot_at_stand()
    yield robot, rpc, packets
    robot.move_velocity(0, 0, 0)


def api_ids(packets):
    return [call.kwargs['data']['header']['identity']['api_id']
            for call in packets.call_args_list]


@pytest.mark.asyncio
async def test_move_without_optional_deadman_still_stops(motion_robot):
    robot, rpc, packets = motion_robot
    robot.move_velocity(.2, 0, 0)
    await asyncio.sleep(COMMAND_TTL_S + .06)
    assert api_ids(packets) == [1008, 1003]
    assert not robot._velocity_command_active
    assert robot._last_velocity_watchdog['diagnostics']['deadline_kind'] == 'output'
    rpc.assert_not_awaited()


def test_new_user_inputs_cannot_extend_an_unrenewed_output_deadline():
    deadlines = VelocityDeadlines()
    deadlines.sent(10., ttl=99.)
    for now in (10.05, 10.1, 10.2):
        deadlines.received(now, ttl=1.)
    assert deadlines.next == (10. + COMMAND_TTL_S, 'output')


@pytest.mark.asyncio
async def test_continuous_input_does_not_keep_a_failed_output_loop_alive(motion_robot, monkeypatch):
    robot, _, packets = motion_robot
    robot._move_control_active = True
    # Simulate the hardware producer returning without scheduling its next tick.
    monkeypatch.setattr(robot, '_tick_manual_velocity', lambda: None)
    robot.manual_velocity(.2, 0, 0, can_continue=lambda: True)
    for _ in range(5):
        await asyncio.sleep(.04)
        robot.manual_velocity(.2, 0, 0, can_continue=lambda: True)
    assert api_ids(packets) == [1008]
    await asyncio.sleep(.15)
    assert api_ids(packets) == [1008, 1003]
    assert robot._last_velocity_watchdog['diagnostics']['deadline_kind'] == 'output'


@pytest.mark.asyncio
async def test_resampling_does_not_renew_user_input(motion_robot):
    robot, _, packets = motion_robot
    robot._move_control_active = True
    robot.manual_velocity(.2, 0, 0, can_continue=lambda: True, deadman_s=.12)
    await asyncio.sleep(.19)
    ids = api_ids(packets)
    assert ids.count(1008) >= 3, 'The output producer was alive before input expired'
    assert ids[-1] == 1003 and ids.count(1003) == 1
    assert robot._last_velocity_watchdog['diagnostics']['deadline_kind'] == 'input'
    assert not robot._velocity_command_active


@pytest.mark.asyncio
async def test_unexpired_input_cannot_hide_missing_output(motion_robot, monkeypatch):
    robot, _, packets = motion_robot
    robot._move_control_active = True
    monkeypatch.setattr(robot, '_tick_manual_velocity', lambda: None)
    robot.manual_velocity(.2, 0, 0, can_continue=lambda: True)
    await asyncio.sleep(COMMAND_TTL_S + .06)
    assert api_ids(packets) == [1008, 1003]
    assert robot._last_velocity_watchdog['diagnostics']['deadline_kind'] == 'output'


@pytest.mark.asyncio
async def test_overdue_producer_cannot_renew_expired_output_before_timer_runs(motion_robot):
    robot, _, packets = motion_robot
    robot._move_control_active = True
    robot.manual_velocity(.2, 0, 0, can_continue=lambda: True)
    # Deliberately keep the real event loop from executing either timer. The
    # resumed producer must enforce expiry even if it wins the callback race.
    time.sleep(COMMAND_TTL_S + .02)
    robot._tick_manual_velocity()
    assert api_ids(packets) == [1008, 1003]
    assert not robot._velocity_command_active


@pytest.mark.asyncio
async def test_explicit_stop_uses_stream_writer_and_repeated_stop_is_idempotent(motion_robot):
    robot, rpc, packets = motion_robot
    robot.move_velocity(.2, 0, 0)
    result = await robot.send_command('StopMove')
    assert result['result'] == 'accepted'
    assert result['confirmation'] == 'transport'
    assert result.get('request_status_code') is None
    assert api_ids(packets) == [1008, 1003]
    stopped_epoch = robot._motion_epoch
    await robot.send_command('StopMove')
    robot.move_velocity(0, 0, 0)
    robot.stop_velocity()
    assert api_ids(packets) == [1008, 1003]
    assert robot._motion_epoch == stopped_epoch
    rpc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('api_id', [1008, 1003])
async def test_native_rpc_cannot_bypass_velocity_lifecycle(motion_robot, api_id):
    robot, rpc, packets = motion_robot
    with pytest.raises(ValueError, match='shared_writer'):
        await robot._publish_sport_request(robot._conn, {'api_id': api_id})
    rpc.assert_not_awaited()
    packets.assert_not_called()


@pytest.mark.asyncio
async def test_stop_deduplication_does_not_hide_a_new_goals_stop_request(motion_robot):
    from cloud.space.execution import ExecutionContext, use_context
    robot, _, packets = motion_robot
    robot.runtime.body(None, confirmation='unknown')
    with use_context(ExecutionContext('user', 'visitor', False, goal_revision=10)):
        robot.move_velocity(0, 0, 0)
        robot.move_velocity(0, 0, 0)
        assert api_ids(packets) == [1003]
    with use_context(ExecutionContext('user', 'visitor', False, goal_revision=11)):
        robot.move_velocity(0, 0, 0)
        assert api_ids(packets) == [1003, 1003]


@pytest.mark.asyncio
async def test_obsolete_deadline_cannot_stop_a_refreshed_stream(motion_robot):
    robot, _, packets = motion_robot
    robot.move_velocity(.2, 0, 0)
    connection = robot._conn
    old_deadline = robot._velocity_deadlines.next[0]
    await asyncio.sleep(.01)
    robot.move_velocity(.2, 0, 0)
    robot._expire_velocity(connection, old_deadline)
    assert api_ids(packets) == [1008, 1008]
    assert robot._velocity_command_active


@pytest.mark.asyncio
async def test_old_connection_deadline_cannot_stop_new_connection(motion_robot):
    robot, _, packets = motion_robot
    robot.move_velocity(.2, 0, 0)
    old_connection = robot._conn
    old_deadline = robot._velocity_deadlines.next[0]
    robot._conn = SimpleNamespace(datachannel=old_connection.datachannel)
    robot._classic_walk_connection = robot._conn
    robot._native_motion_connection = robot._conn
    robot.move_velocity(.1, 0, 0)
    robot._expire_velocity(old_connection, old_deadline)
    assert api_ids(packets) == [1008, 1008]
    assert robot._velocity_command_active


@pytest.mark.asyncio
async def test_preparation_selects_gait_without_stop_or_motion(motion_robot):
    robot, rpc, packets = motion_robot
    robot._classic_walk_connection = None
    result = await robot.send_command('EnterMoveControl')
    assert result['result'] == 'accepted'
    assert result['confirmation'] == 'local'
    assert robot._move_control_active
    assert [call.args[1]['api_id'] for call in rpc.await_args_list] == [2049]
    packets.assert_not_called()


def test_active_velocity_requires_a_running_communication_loop(motion_robot):
    robot, rpc, packets = motion_robot
    with pytest.raises(RuntimeError, match='running event loop'):
        robot.move_velocity(.2, 0, 0)
    packets.assert_not_called()
    rpc.assert_not_awaited()
