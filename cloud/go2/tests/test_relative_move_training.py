"""Measured behavior motion crosses the real training gate, without hardware."""

from cloud.go2 import movement as motion_module
import asyncio
import math
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud.go2.tests.test_relative_move import movement  # noqa: F401
from cloud.go2.tools.executor import execute_action as real_execute_action


@pytest.fixture
def taught_move(movement, monkeypatch, tmp_path):
    from cloud.agents.common.training import service
    from cloud.agents.common.training.board import prepare_manual
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.go2 import service as robot_service
    from cloud.go2.card import _build_go2_card
    from cloud.go2.navigation import navigator as nav_module
    from cloud.go2.tools import executor
    from cloud.observability import logging_config

    for variable in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                     'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))
    (tmp_path / 'logs').mkdir()
    monkeypatch.setattr(logging_config, '_event_log_dir', tmp_path / 'logs')
    card = _build_go2_card()
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    monkeypatch.setattr(service, '_targets', lambda *_args: {'go2': card})
    monkeypatch.setattr(service, 'load_runtime', lambda *_args: True)
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(executor, 'execute_action', real_execute_action)
    monkeypatch.setattr(executor, 'go2', movement.robot)
    monkeypatch.setattr(executor, 'control_lease', motion_module.control_lease)
    monkeypatch.setattr(executor, '_audit', lambda _name, _context, result, *_args: result)
    handoff = AsyncMock()
    monkeypatch.setattr(robot_service, 'prepare_user_interaction', handoff)
    monkeypatch.setattr(robot_service, 'drive', SimpleNamespace(resume_after_user=Mock()))
    from cloud.api import activity
    from cloud.peers import gateway
    monkeypatch.setattr(activity, 'user_intervention', AsyncMock())
    monkeypatch.setattr(gateway, 'cancel_pending', Mock())

    robot = movement.robot
    robot.body_state = 'standing'
    robot._move_control_active = True
    robot._command_lock = asyncio.Lock()
    robot._validate_velocity = lambda **_kwargs: None
    robot.state_snapshot = lambda: {'body_state': robot.body_state,
        'body_telemetry_fresh': True, 'connected': True, 'activity_state': 'active'}

    async def send(command, params=None):
        if command == 'Move':
            robot.move_velocity(*(params.get(axis, 0.) for axis in ('x', 'y', 'z')))
            return {'result': 'accepted'}
        if command == 'Sit':
            robot.body_state = 'sitting'
        return {'result': 'ok', 'confirmation_scope': 'physical'}
    robot.send_command = AsyncMock(side_effect=send)
    context = replace(movement.context, actor='admin', persist=True)

    def prepare(actions):
        steps = []
        for action, params in actions:
            edge = next(edge for edge in catalog['transitions']
                        if edge['action'] == action and edge['src'] == 'standing')
            steps.append({'transition_ids': [edge['id']], 'defaults': params})
        return prepare_manual({'name': '完整表演', 'capability_hash': catalog['hash'],
            'definition': {'steps': steps, 'origins': ['user_delegated']}}, card, context)

    return SimpleNamespace(movement=movement, robot=robot, context=context,
                           prepare=prepare, handoff=handoff, card=card, catalog=catalog)


@pytest.mark.asyncio
@pytest.mark.parametrize('saved', [False, True])
async def test_full_performance_continues_after_turns(taught_move, saved):
    from cloud.agents.common.training import service
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.go2.tools.executor import execute_tool
    f = taught_move
    angles = [180] * 4
    f.movement.nav._run_to = AsyncMock(side_effect=AssertionError('basic motion started navigation'))
    f.movement.nav._plan_path = Mock(side_effect=AssertionError('basic motion planned a route'))
    actions = [('Stretch', {})] + [
        ('MOVE', {'direction': 'turn_left', 'angle_deg': angle}) for angle in angles] + [
        ('Dance1', {}), ('Content', {}), ('Sit', {})]
    prepared = f.prepare(actions)
    if saved:
        from cloud.agents.common.training.authoring import authored_definition
        session = {'actor': 'admin', 'persist': True, 'session_id': f.context.session_id,
                   'space_id': 'main', 'expires_at': f.context.expires_at,
                   'training_source': service.UserText(f.context.session_id, '记住完整表演')}
        proposal = service.propose({'unit_id': 'go2', 'capability_hash': f.catalog['hash'], 'behaviors': [{
            'key': 'show', 'operation': 'create', 'name': '完整表演',
            'definition': authored_definition(prepared['record']['definition'])}]}, session)
        record = service.confirm(proposal['proposal_id'], 0, session)['behaviors'][0]
        prepared.update(record=record, training_ref=record['teaching_id'], transient=False)

    async def execute(action, params, context, request_id):
        return await execute_tool('go2_move' if action == 'MOVE' else 'go2_sport',
            params if action == 'MOVE' else {'cmd': action}, context=context, request_id=request_id)

    result = await run_training_workflow(prepared, f.context, run_id='full-performance',
        snapshot=f.robot.state_snapshot, execute=execute)
    assert result['result'] == 'ok', result
    assert result['step_count'] == result['total_steps'] == len(actions)
    assert [step['action'] for step in result['steps']] == [action for action, _ in actions]
    assert all(abs(step['result']['angle_deg'] - angle) < 3
               and step['result']['stop']['result'] == 'ok'
               for step, angle in zip(result['steps'][1:], angles))
    assert [call.args[0] for call in f.robot.send_command.await_args_list] == (
        ['Stretch'] + ['EnterMoveControl', 'Move'] * len(angles) + ['Dance1', 'Content', 'Sit'])
    assert f.robot.body_state == 'sitting'
    assert sum(yaw * .1 for _, _, yaw in f.movement.commands) == pytest.approx(4 * math.pi, abs=.2)
    # One handoff per requested step, never inside its native preparation.
    assert f.handoff.await_count == len(actions)
    f.movement.nav._run_to.assert_not_awaited()
    f.movement.nav._plan_path.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('converges', [True, False])
async def test_performance_braking_overshoot_keeps_one_turn_and_ordered_receipts(taught_move, converges):
    """Replay the 13:40 right-180 turn settling at 185.71 degrees."""
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.go2.tools.executor import execute_tool
    f = taught_move
    params = {'direction': 'turn_right', 'angle_deg': 180}
    prepared = f.prepare([('Stretch', {}), ('MOVE', params), ('Dance1', {}), ('Sit', {})])
    first_heading = f.robot.odom['heading']
    original_move = f.robot.move_velocity
    braking = {'moving': False, 'stops': [], 'first_correction': None}

    def move(vx, vy, yaw, **kwargs):
        if yaw:
            braking['moving'] = True
            if yaw > 0 and braking['first_correction'] is None:
                braking['first_correction'] = f.movement.nav.last_stop_diagnostics.copy()
        elif braking['moving']:
            braking['moving'] = False
            if not braking['stops'] or not converges:
                heading = first_heading - math.radians(185.71)
                f.robot.odom['heading'] = math.atan2(math.sin(heading), math.cos(heading))
                f.robot.odom['x'] += .15
            braking['stops'].append(f.robot.odom['heading'])
        return original_move(vx, vy, yaw, **kwargs)

    f.robot.move_velocity = move
    async def execute(action, params, context, request_id):
        return await execute_tool('go2_move' if action == 'MOVE' else 'go2_sport',
            params if action == 'MOVE' else {'cmd': action}, context=context, request_id=request_id)

    result = await run_training_workflow(prepared, f.context, run_id='braking-performance',
        snapshot=f.robot.state_snapshot, execute=execute)
    commands = [call.args[0] for call in f.robot.send_command.await_args_list]
    assert commands.count('Move') == commands.count('EnterMoveControl') == 1
    assert braking['first_correction']['reason'] == 'confirmed'
    assert braking['first_correction']['samples'] == 3
    assert braking['first_correction']['still'] is True
    assert f.movement.commands[-1] == (0, 0, 0)
    if converges:
        assert result['result'] == 'ok', result
        assert result['step_count'] == result['total_steps'] == 4
        assert commands == ['Stretch', 'EnterMoveControl', 'Move', 'Dance1', 'Sit']
        receipt = result['steps'][1]['result']
        assert receipt['angle_deg'] == pytest.approx(180, abs=math.degrees(.05))
        assert receipt['confirmation'] == 'odometry_and_stop'
    else:
        assert result['result'] == 'blocked', result
        assert result['reason'] == 'arrival_unconfirmed'
        assert commands == ['Stretch', 'EnterMoveControl', 'Move']
        assert result['last_step_result']['angle_deg'] == pytest.approx(185.71, abs=.01)
        assert result['last_step_result']['stop']['result'] == 'ok'


@pytest.mark.asyncio
async def test_native_preparation_rechecks_current_behavior_at_both_dispatches(taught_move):
    from cloud.go2.tools.executor import _training_preflight, relative_move_context
    f = taught_move
    params = {'direction': 'turn_left', 'angle_deg': 180}
    prepared = f.prepare([('MOVE', params)])
    context = replace(f.context, training_ref=prepared['training_ref'], training_revision=1,
        training_step_index=0, training_run_id='turn', manual_behavior=prepared)
    with relative_move_context(context, params):
        ready = await _training_preflight('EnterMoveControl', {}, context)
        assert ready['allowed']
        # Changing the bound definition must still fail at the first packet.
        prepared['record']['definition']['steps'][0]['defaults']['angle_deg'] = 90
        changed = await _training_preflight('Move', {'z': .1}, context)
        assert changed['reasons'] == [{'code': 'training_parameters_changed'}]
        with pytest.raises(ValueError, match='relative_move_velocity_mismatch'):
            await _training_preflight('Move', {'x': .1}, context)
    unscoped = await _training_preflight('EnterMoveControl', {}, context)
    assert not unscoped['allowed']
    f.robot.send_command.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('direction', ['forward', 'backward', 'left', 'right'])
async def test_taught_translation_uses_its_saved_goal_at_native_boundary(taught_move, direction):
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.go2.tools.executor import execute_tool
    f = taught_move
    prepared = f.prepare([('MOVE', {'direction': direction, 'distance_m': .3, 'speed': .2})])

    async def execute(_action, params, context, request_id):
        return await execute_tool('go2_move', params, context=context, request_id=request_id)

    result = await run_training_workflow(prepared, f.context, run_id='translation',
        snapshot=f.robot.state_snapshot, execute=execute)
    assert result['result'] == 'ok', result
    receipt = result['steps'][0]['result']
    assert receipt['distance_m'] == pytest.approx(.3, abs=.05)
    assert receipt['stop']['result'] == 'ok'
    f.handoff.assert_awaited_once()
