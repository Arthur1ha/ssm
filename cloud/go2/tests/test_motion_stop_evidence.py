"""Stop proofs are fresh observations bound to a particular motion owner."""

import asyncio
from dataclasses import replace
import math
import time
from types import SimpleNamespace

import pytest

from cloud.go2 import movement as module
from cloud.go2.control import ControlLease
from cloud.go2.tests.test_relative_move import movement
from cloud.space.execution import ExecutionContext, use_context


@pytest.fixture
def stopped(monkeypatch):
    clock = [100.]
    context = ExecutionContext('stop-proof', 'visitor', False, expires_at=time.time() + 60)
    robot = SimpleNamespace(_conn=object(), _odom_session_id='odom-session', _motion_epoch=1,
        _velocity_command_active=False, _last_zero_velocity_epoch=None, is_connected=True,
        odom_frame_id='odom', odom_received_at=clock[0],
        odom={'x': 0., 'y': 0., 'heading': 0., 'session_id': 'odom-session'}, pending_action=None)
    lease = ControlLease()
    lease.acquire(context)
    controller = module.MotionController()
    fault = SimpleNamespace(vx=0., yaw=0., refresh=True, delayed=0., ticks=0, on_tick=None,
                            sport_refresh=True, sport_age=0.)
    wire = []
    def move(vx, vy, yaw, **kwargs):
        active = any((vx, vy, yaw))
        if active or robot._last_zero_velocity_epoch != robot._motion_epoch:
            wire.append((vx, vy, yaw))
            robot._motion_epoch += 1
        robot._velocity_command_active = active
        robot._last_zero_velocity_epoch = None if active else robot._motion_epoch
        return {'result': 'accepted'}
    robot.move_velocity = move
    real_sleep = asyncio.sleep
    async def tick(delay):
        await real_sleep(0)
        clock[0] += delay
        fault.ticks += 1
        if fault.refresh:
            robot.odom = {**robot.odom, 'x': robot.odom['x'] + fault.vx * delay,
                          'heading': robot.odom['heading'] + fault.yaw * delay}
            robot.odom_received_at = clock[0] - fault.delayed
        if hasattr(robot, '_sport_state_observed_at') and fault.sport_refresh:
            robot._sport_state_observed_at = clock[0] - fault.sport_age
        if fault.on_tick:
            fault.on_tick()
    monkeypatch.setattr(module, 'go2', robot)
    monkeypatch.setattr(module, 'control_lease', lease)
    monkeypatch.setattr(module, 'runtime_for', lambda _: None)
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(module.asyncio, 'sleep', tick)
    monkeypatch.setattr(module, 'STOP_CONFIRMATION_S', .8)
    with use_context(context):
        yield SimpleNamespace(controller=controller, robot=robot, clock=clock, fault=fault,
                              wire=wire, context=context, lease=lease)


async def test_completed_motion_reuses_fresh_stop_for_outer_cleanup(stopped):
    f = stopped
    assert await f.controller._confirm_stopped((0., 0., False), 0.)
    ticks = f.fault.ticks
    result = await f.controller.stop_and_confirm(owner_session_id=f.context.session_id,
                                               lease_generation=f.lease.snapshot().generation)
    assert result['result'] == 'ok' and result['diagnostics']['reused']
    assert f.fault.ticks == ticks
    assert f.wire == [(0, 0, 0)]


@pytest.mark.parametrize('change', ['epoch', 'connection', 'session', 'lease', 'goal', 'stale', 'moving', 'pending'])
async def test_proof_cannot_cross_motion_or_authority_boundaries(stopped, change):
    f = stopped
    assert await f.controller._confirm_stopped(None, None)
    if change == 'epoch':
        f.robot._motion_epoch += 1
    elif change == 'connection':
        f.robot._conn = object()
    elif change == 'session':
        f.robot._odom_session_id = 'reconnected'
    elif change == 'lease':
        f.lease.acquire(f.context)
    elif change == 'goal':
        with use_context(replace(f.context, goal_revision=2)):
            assert not f.controller._usable_stop_evidence()
        return
    elif change == 'stale':
        f.clock[0] += .6
    elif change == 'moving':
        f.robot._velocity_command_active = True
    elif change == 'pending':
        f.robot.pending_action = {'command': 'StandDown'}
    assert not f.controller._usable_stop_evidence()


@pytest.mark.parametrize(('vx', 'yaw'), [(.15, 0.), (0., .2)])
async def test_small_pose_deltas_are_not_stationary_speeds(stopped, vx, yaw):
    f = stopped
    f.fault.vx, f.fault.yaw = vx, yaw
    assert not await f.controller._confirm_stopped(None, None)
    assert f.controller._stop_evidence is None
    assert not f.controller.last_stop_diagnostics['still']


@pytest.mark.parametrize('fault', ['duplicates', 'delayed'])
async def test_nonfresh_pose_cannot_form_stop_proof(stopped, fault):
    f = stopped
    if fault == 'duplicates':
        f.fault.refresh = False
    else:
        f.fault.delayed = .7
    assert not await f.controller._confirm_stopped(None, None)
    assert f.controller._stop_evidence is None


async def test_newer_odom_observation_invalidates_prior_stop_if_body_moves(stopped):
    f = stopped
    assert await f.controller._confirm_stopped(None, None)
    f.clock[0] += .1
    f.robot.odom_received_at = f.clock[0]
    f.robot.odom = {**f.robot.odom, 'x': .02}
    assert not f.controller._usable_stop_evidence()


@pytest.mark.parametrize(('velocity', 'yaw', 'age', 'expected'), [
    ([0., 0., 0.], 0., 0., True), ([.15, 0., 0.], 0., 0., False),
    ([0., 0., 0.], .2, 0., False), ([0., 0., 0.], 0., .7, False),
    ([0., 0., 0.], None, 0., False),
])
async def test_real_body_velocity_must_be_complete_fresh_and_stationary(stopped, velocity, yaw, age, expected):
    f = stopped
    f.robot._robot_state = {'velocity': velocity, 'yaw_speed': yaw}
    f.robot._sport_state_observed_at = f.clock[0] - age
    f.fault.sport_age = age
    confirmed = await f.controller._confirm_stopped(None, None)
    assert confirmed is expected
    assert f.controller.last_stop_diagnostics['velocity_source'] == 'sport'
    if expected:
        f.robot._robot_state['velocity'] = [.1, 0., 0.]
        assert not f.controller._usable_stop_evidence()


async def test_single_sport_sample_cannot_be_counted_against_multiple_odom_samples(stopped):
    f = stopped
    f.robot._robot_state = {'velocity': [0., 0., 0.], 'yaw_speed': 0.}
    f.robot._sport_state_observed_at = f.clock[0]
    f.fault.sport_refresh = False
    assert not await f.controller._confirm_stopped(None, None)
    assert f.controller._stop_evidence is None


async def test_settle_window_starts_at_first_new_stationary_velocity(stopped):
    f = stopped
    f.robot._robot_state = {'velocity': [0., 0., 0.], 'yaw_speed': 0.}
    f.robot._sport_state_observed_at = f.clock[0] - .4
    first = f.clock[0]
    f.fault.on_tick = lambda: setattr(f.robot, '_sport_state_observed_at', first + .05 * f.fault.ticks)
    assert await f.controller._confirm_stopped(None, None)
    assert f.fault.ticks >= 5


async def test_goal_revoked_in_registry_invalidates_proof_even_in_original_context(stopped, monkeypatch):
    from cloud.space import user_goals
    f = stopped
    revision = SimpleNamespace(current=True)
    monkeypatch.setattr(user_goals, 'get_goal_registry', lambda: SimpleNamespace(
        is_current=lambda _: revision.current))
    with use_context(replace(f.context, goal_revision=17)):
        assert await f.controller._confirm_stopped(None, None)
        assert f.controller._usable_stop_evidence()
        revision.current = False
        assert not f.controller._usable_stop_evidence()


async def test_cancel_active_task_discards_stop_proof_before_cleanup(stopped):
    f = stopped
    assert await f.controller._confirm_stopped(None, None)
    task = asyncio.create_task(asyncio.Event().wait())
    f.controller._task = task
    f.controller.stop()
    assert f.controller._stop_evidence is None
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_goal_check_remains_independent_of_reused_stationary_proof(stopped):
    f = stopped
    assert await f.controller._confirm_stopped(None, None)
    assert not await f.controller._confirm_stopped((1., 0., False), math.pi / 2)
    assert not f.controller.last_stop_diagnostics['near_goal']


async def test_owner_changes_during_confirmation_invalidate_entire_window(stopped):
    f = stopped
    f.fault.on_tick = lambda: f.lease.acquire(f.context)
    assert not await f.controller._confirm_stopped(None, None)
    assert f.controller.last_stop_diagnostics['reason'] == 'motion_or_control_changed'


async def test_cancelled_run_cannot_reuse_earlier_stop_proof(stopped):
    f = stopped
    assert await f.controller._confirm_stopped(None, None)
    task = asyncio.current_task()
    task.cancel()
    try:
        assert not f.controller._usable_stop_evidence()
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        task.uncancel()


@pytest.mark.parametrize('direction', ['forward', 'turn_left'])
async def test_relative_move_reuses_run_goal_stop_evidence(movement, direction):
    from cloud.go2.tools.tools import go2_move
    f = movement
    f.robot._conn = object()
    f.robot._motion_epoch = 0
    f.robot._last_zero_velocity_epoch = None
    f.robot._velocity_command_active = False
    original = f.robot.move_velocity
    def move(vx, vy, yaw, **kwargs):
        active = any((vx, vy, yaw))
        if active or f.robot._last_zero_velocity_epoch != f.robot._motion_epoch:
            f.robot._motion_epoch += 1
        f.robot._velocity_command_active = active
        f.robot._last_zero_velocity_epoch = None if active else f.robot._motion_epoch
        return original(vx, vy, yaw, **kwargs)
    f.robot.move_velocity = move
    with use_context(f.context):
        result = await go2_move(direction, **({'distance_m': .4} if direction == 'forward' else {'angle_deg': 30.}))
    assert result['result'] == 'ok', result
    assert result['stop']['diagnostics']['reused']


async def test_real_connection_writer_stops_once_and_preserves_proof_for_relative_cleanup(movement, monkeypatch):
    """Exercise actual wire output/epoch/FSM against simulated sensor packets."""
    from cloud.go2.connection import fsm, webrtc
    from cloud.go2.move_control_checks import robot_at_stand
    from cloud.go2.tools import executor
    from cloud.go2.tools.tools import go2_move

    f = movement
    robot, rpc, packets = robot_at_stand()
    monkeypatch.setattr(webrtc, 'time', module.time)
    monkeypatch.setattr(fsm, 'time', module.time)
    robot._sport_state_observed_at = f.clock[0]
    robot._odom_session_id = f.robot._odom_session_id
    latest = [0., 0., 0.]
    integrate = f.robot.move_velocity
    receive = asyncio.sleep

    class SimulatedSensors:
        def __getattr__(self, name):
            if name in {'_conn', '_motion_epoch', '_velocity_command_active', '_last_zero_velocity_epoch',
                        '_sport_state_observed_at', '_robot_state', 'pending_action', 'body_state',
                        'body_ready_reason', 'motion_preparation_required', 'prepare_motion',
                        '_move_control_active', 'stop_velocity'}:
                return getattr(robot, name)
            return getattr(f.robot, name)

        def move_velocity(self, vx, vy, yaw, **kwargs):
            result = robot.move_velocity(vx, vy, yaw, **kwargs)
            latest[:] = (vx, vy, yaw)
            integrate(vx, vy, yaw, **kwargs)
            return result

    simulated = SimulatedSensors()
    async def tick(delay):
        await receive(delay)
        robot._sport_state_observed_at = f.clock[0]
        robot._robot_state = {'velocity': [latest[0], latest[1], 0.], 'yaw_speed': latest[2]}
        robot._fsm_on_velocity(robot._robot_state['velocity'], latest[2])

    async def admitted(command, params=None, *, context):
        return await robot.send_command(command, params)

    monkeypatch.setattr(module, 'go2', simulated)
    monkeypatch.setattr(module.asyncio, 'sleep', tick)
    monkeypatch.setattr(executor, 'execute_action', admitted)
    with use_context(f.context):
        result = await go2_move('forward', distance_m=.4)
    assert result['result'] == 'ok', result
    assert result['stop']['diagnostics']['reused']
    assert result['stop']['diagnostics']['velocity_source'] == 'sport'
    assert robot.body_state == 'standing' and robot.body_confirmation == 'observed'
    wire_ids = [call.kwargs['data']['header']['identity']['api_id'] for call in packets.call_args_list]
    assert wire_ids.count(1008) > 1
    assert wire_ids.count(1003) == 1
    assert wire_ids[-1] == 1003
    assert robot._motion_epoch == robot._last_zero_velocity_epoch
    rpc.assert_not_awaited()  # One prepared straight segment needs no repeated gait selection.
