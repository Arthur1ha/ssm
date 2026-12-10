"""Default gait regressions using simulated transports only."""

import asyncio
import json

import pytest
from cloud.go2 import movement as motion_module

from cloud.go2.move_control_checks import robot_at_stand
from cloud.go2.tests.test_relative_move import movement


@pytest.mark.asyncio
@pytest.mark.parametrize('code', [0, -1])
async def test_coordinate_navigation_prepares_gait_before_streaming(movement, code):
    from cloud.go2.navigation import navigator as module

    robot, rpc, packets = robot_at_stand()
    robot._classic_walk_connection = None
    rpc.return_value = {'data': {'header': {'status': {'code': code}}}}
    movement.robot.prepare_motion = robot.prepare_motion
    original = movement.robot.move_velocity
    sent_at = []
    clock = motion_module.time.monotonic

    def move(vx, vy, yaw, **kwargs):
        if vx or vy or yaw:
            assert robot._classic_walk_connection is robot._conn
            sent_at.append(clock())
        return original(vx, vy, yaw, **kwargs)

    movement.robot.move_velocity = move
    pose = movement.robot.odom
    pose.update(y=0., heading=0.)
    result = await movement.nav.go_to_coordinate(pose['x']+.6, 0., speed_limit=.25,
                                                arrival_tolerance_m=.05)
    assert [call.args[1]['api_id'] for call in rpc.await_args_list] == [2049]
    packets.assert_not_called()  # Gait preparation never commands a speed.
    assert movement.commands[-1] == (0, 0, 0)
    if code == 0:
        assert result['status'] == 'succeeded', result
        assert len(sent_at) > 10
        assert max(b-a for a, b in zip(sent_at, sent_at[1:])) < .3
        assert max(vx for vx, _, _ in movement.commands) == pytest.approx(.25)
        active = [i for i, command in enumerate(movement.commands) if any(command)]
        assert all(any(command) for command in movement.commands[active[0]:active[-1]+1])
        await robot.prepare_motion()
        assert rpc.await_count == 1  # Reuse the confirmed gait in this connection.
    else:
        assert result['status'] == 'blocked', result
        assert not sent_at


@pytest.mark.asyncio
async def test_navigation_rechecks_session_after_gait_preparation(movement):
    async def prepare():
        movement.robot._odom_session_id = 'replacement'
    movement.robot.prepare_motion = prepare
    result = await movement.nav.go_to_coordinate(.4, .3)
    assert result['status'] == 'failed' and result['reason'] == 'map_mismatch'
    assert not any(any(command) for command in movement.commands)


@pytest.mark.asyncio
async def test_tasks_and_joystick_reselect_classic_after_native_stop():
    robot, rpc, packets = robot_at_stand()
    robot._classic_walk_connection = None
    await robot.send_command('EnterMoveControl')
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == [2049]
    assert rpc.await_args.args[1]['parameter'] == {'data': True}
    packets.assert_not_called()
    try:
        robot.manual_velocity(.2, .1, .3, can_continue=lambda: True)
        await asyncio.sleep(.04)
        assert sum(c.args[1]['api_id'] == 2049 for c in rpc.await_args_list) == 1
        robot.move_velocity(0, 0, 0)
        assert robot.motion_preparation_required
        await robot.send_command('Move', {'x': .2})
        assert sum(c.args[1]['api_id'] == 2049 for c in rpc.await_args_list) == 2
        robot.move_velocity(0, 0, 0)
        replacement, replacement_rpc, _ = robot_at_stand()
        robot._conn = replacement._conn
        await robot.send_command('EnterMoveControl')
        assert [c.args[1]['api_id'] for c in replacement_rpc.await_args_list] == [2049]
    finally:
        robot.move_velocity(0, 0, 0)


@pytest.mark.parametrize('stop_kind', ['velocity', 'rpc', 'watchdog'])
async def test_stop_retires_gait_ack_and_failed_reselection_never_moves(stop_kind):
    robot, rpc, packets = robot_at_stand()
    await robot.send_command('Move', {'x': .2})
    if stop_kind == 'rpc':
        await robot.send_command('StopMove')
    elif stop_kind == 'watchdog':
        robot._expire_velocity()
    else:
        robot.move_velocity(0, 0, 0)
    assert robot.motion_preparation_required
    count = packets.call_count
    with pytest.raises(ValueError, match='gait_preparation_required'):
        robot.move_velocity(.2, 0, 0)
    rpc.return_value = {'data': {'header': {'status': {'code': -1}}}}
    with pytest.raises(ValueError, match='步态尚未确认'):
        await robot.send_command('Move', {'x': .2})
    assert packets.call_count == count
    robot.move_velocity(0, 0, 0)  # A failed gait preparation cannot disable stop.


async def test_local_idle_zero_preserves_gait_without_native_stop():
    robot, rpc, packets = robot_at_stand()
    assert robot.move_velocity(0, 0, 0)['stop_sent'] is False
    assert not robot.motion_preparation_required
    await robot.prepare_motion()
    rpc.assert_not_awaited()
    packets.assert_not_called()


@pytest.mark.parametrize('reselection_code', [0, -1])
async def test_navigation_reprepares_between_turn_and_walk(movement, monkeypatch, reselection_code):
    """MCF forgets ClassicWalk when axis handoff sends native StopMove."""
    robot, rpc, packets = robot_at_stand()
    robot._classic_walk_connection = None
    selections = []

    async def select(_topic, options):
        assert options['api_id'] == 2049
        selections.append(options)
        return {'data': {'header': {'status': {'code': 0 if len(selections) == 1 else reselection_code}}}}

    rpc.side_effect = select
    class SimulatedRobot:
        def __getattr__(self, name):
            return getattr(movement.robot, name)

        @property
        def motion_preparation_required(self):
            return robot.motion_preparation_required

    simulated = SimulatedRobot()
    integrate = simulated.move_velocity
    def move(vx, vy, yaw, **kwargs):
        if any((vx, vy, yaw)):
            assert not robot.motion_preparation_required
        robot.move_velocity(vx, vy, yaw, **kwargs)
        return integrate(vx, vy, yaw, **kwargs)

    simulated.move_velocity = move
    simulated.prepare_motion = robot.prepare_motion
    monkeypatch.setattr(motion_module, 'go2', simulated)
    pose = simulated.odom
    pose.update(x=.5, y=.5, heading=.7)
    result = await movement.nav.go_to_coordinate(pose['x']+.6, pose['y'],
        speed_limit=.25, arrival_tolerance_m=.05)
    assert len(selections) >= 2, result
    assert result['status'] == ('succeeded' if reselection_code == 0 else 'blocked'), result
    assert any(yaw for _, _, yaw in movement.commands)
    assert any(vx for vx, _, _ in movement.commands) == (reselection_code == 0)
    assert movement.commands[-1] == (0, 0, 0)


@pytest.mark.asyncio
async def test_direct_move_selects_gait_before_sending_velocity():
    robot, rpc, packets = robot_at_stand()
    robot._classic_walk_connection = None
    await robot.send_command('Move', {'x': .2})
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == [2049]
    assert packets.call_args.kwargs['data']['header']['identity']['api_id'] == 1008
    robot.move_velocity(0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', [None, {}, {'data': 'invalid'},
    {'data': {'header': {'status': {'code': -1}}}},
    {'data': {'header': {'status': {'code': False}}}}])
async def test_unconfirmed_gait_blocks_move_and_keeps_stop_available(reply):
    robot, rpc, packets = robot_at_stand()
    robot._classic_walk_connection = None
    rpc.return_value = reply
    with pytest.raises(ValueError, match='步态尚未确认'):
        await robot.send_command('Move', {'x': .2})
    assert robot.is_connected
    assert robot._classic_walk_connection is None
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == [2049]
    packets.assert_not_called()
    released = robot.move_velocity(0, 0, 0)
    assert released['confirmation'] == 'local' and released['stop_sent'] is False
    packets.assert_not_called()  # Rejected Move never started a velocity stream.
    rpc.return_value = {'data': {'header': {'status': {'code': 0}}}}
    assert (await robot.send_command('StopMove'))['result'] == 'accepted'
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == [2049]
    packets.assert_not_called()  # Already stationary; no extra native action.


@pytest.mark.asyncio
@pytest.mark.parametrize('initial', ['mcf', 'normal', 'ai'])
async def test_native_controller_is_confirmed_before_classic_walk(initial):
    from unitree_webrtc_connect.constants import RTC_TOPIC
    robot, rpc, packets = robot_at_stand()
    del robot.read_motion_mode  # Exercise the real protocol reader.
    robot._native_motion_connection = robot._classic_walk_connection = None
    mode = [initial]
    async def response(topic, options):
        payload = None
        if topic == RTC_TOPIC['MOTION_SWITCHER']:
            if options['api_id'] == 1001:
                payload = {'name': mode[0]}
            else:
                assert options['parameter'] == {'name': 'normal'}
                mode[0] = 'normal'
        else:
            assert mode[0] == 'mcf' and options['api_id'] == 2049
        return {'data': {'header': {'status': {'code': 0}}, 'data': payload}}
    rpc.side_effect = response
    await robot.prepare_motion()
    assert robot._native_motion_mode == ('mcf' if initial == 'mcf' else 'normal')
    assert robot._classic_walk_connection is (robot._conn if initial == 'mcf' else None)
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == {
        'mcf': [1001, 2049], 'normal': [1001], 'ai': [1001, 1002, 1001],
    }[initial]
    packets.assert_not_called()  # Controller/gait configuration cannot send Move.
    before = rpc.await_count
    await robot.prepare_motion()
    assert rpc.await_count == before


@pytest.mark.asyncio
async def test_unknown_native_controller_is_not_assumed_normal():
    robot, rpc, packets = robot_at_stand()
    del robot.read_motion_mode
    robot._native_motion_connection = robot._classic_walk_connection = None
    with pytest.raises(ValueError, match='控制模式尚未确认'):
        await robot.prepare_motion()
    assert [c.args[1]['api_id'] for c in rpc.await_args_list] == [1001]
    assert robot._classic_walk_connection is None
    packets.assert_not_called()
    robot.move_velocity(0, 0, 0)


@pytest.mark.asyncio
async def test_mode_query_cannot_prepare_a_replacement_connection():
    robot, rpc, packets = robot_at_stand()
    del robot.read_motion_mode
    robot._native_motion_connection = robot._classic_walk_connection = None
    async def replacement(*_):
        robot._conn = object()
        return {'data': {'header': {'status': {'code': 0}}, 'data': {'name': 'normal'}}}
    rpc.side_effect = replacement
    with pytest.raises(ValueError, match='connection_changed'):
        await robot.prepare_motion()
    assert robot._native_motion_connection is robot._classic_walk_connection is None
    packets.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['mcf', 'normal'])
@pytest.mark.parametrize('entry', ['navigation', 'direct', 'joystick'])
async def test_real_controller_reply_uses_compatible_motion_calls(mode, entry):
    """Replay 19:20: MCF is valid and must never be switched to normal."""
    from unitree_webrtc_connect.constants import RTC_TOPIC, SPORT_CMD, SPORT_CMD_MCF
    robot, rpc, packets = robot_at_stand()
    del robot.read_motion_mode
    robot._native_motion_connection = robot._classic_walk_connection = None
    robot._native_motion_mode = None

    async def response(topic, options):
        payload = None
        if topic == RTC_TOPIC['MOTION_SWITCHER']:
            assert options['api_id'] == 1001, 'Valid native mode must not be switched'
            payload = json.dumps({'name': mode})
        elif options['api_id'] == 2049:
            assert mode == 'mcf', 'ClassicWalk belongs to the MCF catalog'
            assert SPORT_CMD_MCF['ClassicWalk'] == options['api_id']
        else:
            assert options['api_id'] in {SPORT_CMD['Move'], SPORT_CMD['StopMove']}
        return {'data': {'header': {'status': {'code': 0}}, 'data': payload}}

    rpc.side_effect = response
    if entry == 'navigation':
        await robot.prepare_motion()
        robot.move_velocity(.2, 0, 0)
    elif entry == 'direct':
        result = await robot.send_command('Move', {'x': .2})
        assert result['result'] == 'accepted'
    else:
        result = await robot.send_command('EnterMoveControl')
        assert result['result'] == 'accepted'
        robot.manual_velocity(.2, 0, 0, can_continue=lambda: True)
    assert robot._native_motion_mode == mode
    assert sum(call.args[0] == RTC_TOPIC['MOTION_SWITCHER'] for call in rpc.await_args_list) == 1
    assert sum(call.args[1]['api_id'] == 2049 for call in rpc.await_args_list) == int(mode == 'mcf')
    robot.move_velocity(0, 0, 0)
    assert packets.call_args.kwargs['data']['header']['identity']['api_id'] == 1003
