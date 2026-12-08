"""Semantic observations cannot authorize a late physical send after lock wait."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock

import pytest

from cloud.go2.connection import Go2Connection
from cloud.go2.dispatch_guard import semantic_observation_scope, validate_semantic_dispatch
from cloud.space.execution import ExecutionContext, use_context
from cloud.space.user_goals import get_goal_registry


@pytest.fixture
def trusted(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_USER_GOALS_DIR', str(tmp_path / 'goals'))
    return ExecutionContext('semantic-test', 'visitor', False, origin_kind='agent_autonomous',
                            goal_revision=1, expires_at=int(time.time() + 60),
                            training_graph_run_id='semantic-run')


def test_scope_is_server_bound_and_stop_does_not_consume_admission(trusted):
    facts = {'connected': True, 'epoch': 'connection-one'}
    allowed, calls = [True], []
    def check(context, snapshot):
        calls.append((context, dict(snapshot)))
        return allowed[0]
    with semantic_observation_scope('semantic-run', check), use_context(trusted):
        validate_semantic_dispatch('StopMove', facts, admit=True)
        validate_semantic_dispatch('LIFE', facts, params={'action': 'stop_explore'}, admit=True)
        assert calls == []
        validate_semantic_dispatch('Hello', facts)
        allowed[0] = False
        with pytest.raises(ValueError, match='semantic_observation_expired'):
            validate_semantic_dispatch('Hello', facts, admit=True)
        allowed[0] = True
        validate_semantic_dispatch('Hello', facts, admit=True)
        before = len(calls)
        # The already-started finite chain does not require continued presence.
        allowed[0] = False
        validate_semantic_dispatch('Sit', facts)
        assert len(calls) == before
        with use_context(replace(trusted, training_graph_run_id='another-run')):
            with pytest.raises(ValueError, match='semantic_observation_expired'):
                validate_semantic_dispatch('Hello', facts)
        with pytest.raises(ValueError, match='semantic_observation_expired'):
            validate_semantic_dispatch('Sit', {**facts, 'epoch': 'replacement'})
    # Resetting the scope leaves other existing dispatch paths unchanged.
    validate_semantic_dispatch('Hello', {})


def test_nested_scope_cannot_override_ancestor_rejection(trusted):
    facts = {'connected': True, 'epoch': 'connection-one'}
    with semantic_observation_scope('semantic-run', lambda *_: False), use_context(trusted):
        with semantic_observation_scope('semantic-run', lambda *_: True):
            with pytest.raises(ValueError, match='semantic_observation_expired'):
                validate_semantic_dispatch('Hello', facts, admit=True)


@pytest.mark.parametrize('change', ['camera', 'connection', 'goal', 'expiry'])
async def test_final_command_lock_rechecks_semantic_scope(trusted, monkeypatch, change):
    robot = Go2Connection()
    robot.is_connected = True
    robot._conn = object()
    robot._odom_session_id = 'camera-one'
    snapshot = {'connected': True, 'epoch': 'connection-one'}
    monkeypatch.setattr(robot, 'state_snapshot', lambda: dict(snapshot))
    original_connection, original_camera = robot._conn, robot._odom_session_id
    now = [time.time()]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    publish = AsyncMock()
    monkeypatch.setattr(robot, '_publish_sport_request', publish)
    def current(_context, _snapshot):
        return robot._conn is original_connection and robot._odom_session_id == original_camera
    await robot._command_lock.acquire()
    with semantic_observation_scope('semantic-run', current), use_context(trusted):
        pending = asyncio.create_task(robot.send_command('Hello'))
        await asyncio.sleep(0)
        assert not pending.done()
        if change == 'camera':
            robot._odom_session_id = 'new-camera'
        elif change == 'connection':
            robot._conn = object()
            snapshot['epoch'] = 'replacement'
        elif change == 'goal':
            get_goal_registry().advance('new-owner')
        else:
            now[0] = trusted.expires_at + 1
        robot._command_lock.release()
        with pytest.raises(ValueError, match='semantic_observation_expired'):
            await pending
    publish.assert_not_awaited()
    assert robot.pending_action is None


async def test_stop_can_still_send_when_semantic_observation_is_invalid(trusted, monkeypatch):
    robot = Go2Connection()
    robot.is_connected = True
    robot._conn = SimpleNamespace()
    robot.runtime.body('standing', confirmation='observed')
    publish = AsyncMock(return_value={'data': {'header': {'status': {'code': 0}}}})
    monkeypatch.setattr(robot, '_publish_sport_request', publish)
    with semantic_observation_scope('semantic-run', lambda *_: False), use_context(trusted):
        result = await robot.send_command('StopMove')
    assert result['result'] == 'accepted'
    publish.assert_awaited_once()
