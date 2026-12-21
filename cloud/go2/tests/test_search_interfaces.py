"""Search transport/permissions/media checks; never connect a physical robot."""
import time

import pytest
from fastapi import HTTPException

from cloud.go2 import activity_media
from cloud.peers.policy import permits_skill


def test_search_media_is_temporary_bounded_and_expiring(monkeypatch, tmp_path):
    monkeypatch.setattr(activity_media, '_TEMP_IMAGES', activity_media.OrderedDict())
    monkeypatch.setattr(activity_media, '_MAX_IMAGES', 2)
    monkeypatch.setattr(activity_media.time, 'monotonic', lambda: 100.)
    for frame in ('a', 'b', 'c'):
        assert activity_media.save_temporary_snapshot('session', frame, b'image')
    assert activity_media.load_snapshot('session', 'a') is None
    assert activity_media.load_snapshot('session', 'c') == b'image'
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(activity_media.time, 'monotonic', lambda: 2000.)
    assert activity_media.load_snapshot('session', 'c') is None
    assert activity_media.save_temporary_snapshot('../bad', 'frame', b'image') is None


def test_navigation_keeps_delegation_and_peer_target_boundary():
    visual = {'target_type': 'visual', 'target': '猫头鹰'}
    assert permits_skill('go2', 'go2_navigate', visual, 'user_delegated', audience='steward')
    assert permits_skill('go2', 'go2_navigate', visual, 'user_delegated', audience='peer')
    assert not permits_skill('go2', 'go2_navigate', visual, 'agent_autonomous', audience='steward')
    location = {'target_type': 'location', 'target': '门口'}
    assert permits_skill('go2', 'go2_navigate', location, 'user_delegated', audience='steward')
    assert not permits_skill('go2', 'go2_navigate', location, 'user_delegated', audience='peer')


@pytest.mark.asyncio
@pytest.mark.parametrize('params', [
    {'target_type': 'visual', 'target': '猫头鹰'},
    {'target_type': 'location', 'target': '门口'},
    {'target_type': 'coordinate', 'x': 1., 'y': 2., 'expected_localization_session_id': 'current-map'},
])
async def test_navigation_command_keeps_target_kind_deadline_and_readonly_session(monkeypatch, params):
    from cloud.api import intents
    from cloud.go2.connection import go2
    calls = []
    async def dispatch(path, method, session, body):
        calls.append((path, method, body))
        return {'result': 'executing', 'task_id': body['task_id']}
    monkeypatch.setattr(intents, '_internal_request', dispatch)
    async def begin(session, *_args, **_kwargs):
        return {**session, 'goal_revision': 1}
    monkeypatch.setattr(intents, 'begin_user_goal', begin)
    monkeypatch.setattr(go2, 'state_snapshot', lambda: {'localization_session_id': 'current-map'})
    expires = time.time() + 80
    result = await intents._dispatch_go2('NAVIGATE', params,
                                        {'session_id': 'visitor', 'actor': 'visitor', 'expires_at': expires})
    assert result['result'] == 'executing'
    assert calls[0][0] == '/api/go2/chat'
    assert calls[0][2]['skill_id'] == 'go2_navigate'
    expected = {**{key: value for key, value in params.items() if key != 'expected_localization_session_id'},
                **({'localization_session_id': 'current-map'} if params['target_type'] == 'coordinate' else {})}
    assert calls[0][2]['params'] == expected
    assert calls[0][2]['deadline'] == expires
    earlier = time.time() + 20
    await intents._dispatch_go2('NAVIGATE', params,
                               {'session_id': 'visitor', 'actor': 'visitor', 'expires_at': expires},
                               deadline=earlier)
    assert calls[-1][2]['deadline'] == earlier


@pytest.mark.asyncio
@pytest.mark.parametrize('action,params', [
    ('FIND_OBJECT', {'target': '猫头鹰'}), ('VISUAL_NAVIGATE', {'target': '猫头鹰'}),
    ('NAVIGATE_COORDINATE', {'x': 1., 'y': 2.}),
    ('NAVIGATE', {'target_type': 'coordinate', 'x': 1., 'y': 2., 'localization_session_id': 'browser-map'}),
])
async def test_retired_actions_and_browser_localization_token_are_rejected_before_goal_changes(monkeypatch, action, params):
    from cloud.api import intents
    async def unexpected(*_args, **_kwargs):
        pytest.fail('invalid command must not begin a new user goal or dispatch')
    monkeypatch.setattr(intents, 'begin_user_goal', unexpected)
    monkeypatch.setattr(intents, '_internal_request', unexpected)
    with pytest.raises(HTTPException):
        await intents._dispatch_go2(action, params,
            {'session_id': 'visitor', 'actor': 'visitor', 'expires_at': time.time() + 60})


@pytest.mark.asyncio
async def test_coordinate_request_rejects_map_changed_after_browser_check(monkeypatch):
    from cloud.api import intents
    from cloud.go2.connection import go2
    async def unexpected(*_args, **_kwargs):
        pytest.fail('an old-map coordinate must not admit a goal or dispatch')
    monkeypatch.setattr(go2, 'state_snapshot', lambda: {'localization_session_id': 'new-map'})
    monkeypatch.setattr(intents, 'begin_user_goal', unexpected)
    monkeypatch.setattr(intents, '_internal_request', unexpected)
    with pytest.raises(HTTPException) as error:
        await intents._dispatch_go2('NAVIGATE', {'target_type': 'coordinate', 'x': 1., 'y': 2.,
            'expected_localization_session_id': 'old-map'},
            {'session_id': 'visitor', 'actor': 'visitor', 'expires_at': time.time() + 60})
    assert error.value.status_code == 409 and error.value.detail == 'localization_session_changed'


@pytest.mark.asyncio
async def test_natural_chat_has_search_budget_and_keeps_explicit_deadline(monkeypatch):
    from cloud.api import intents
    from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
    calls = []
    async def dispatch(path, method, session, body):
        calls.append(body)
        return {'result': 'executing'}
    monkeypatch.setattr(intents, '_internal_request', dispatch)
    monkeypatch.setattr(intents, '_configured_card', lambda uid: {'unit_id': uid, 'online': True})
    now = time.time()
    session = {'session_id': 'operator', 'actor': 'admin', 'expires_at': now + 600}
    await intents._dispatch_go2('chat', {'message': '去找下室内的白色猫头鹰'}, session)
    assert now + SEARCH_SERVER_TIMEOUT_S <= calls[-1]['deadline'] <= time.time() + SEARCH_SERVER_TIMEOUT_S
    await intents._dispatch_go2('chat', {'message': '找猫头鹰'}, session, deadline=now + 30)
    assert calls[-1]['deadline'] == now + 30


@pytest.mark.asyncio
@pytest.mark.parametrize('skill', [None, 'go2_navigate'])
async def test_router_natural_chat_admits_long_search_without_explicit_skill(monkeypatch, skill):
    from cloud.go2 import router, tasks
    from cloud.agents.go2 import graph
    from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
    from cloud.space.execution import ExecutionContext
    from types import SimpleNamespace
    captured = {}
    class Registry:
        def start(self, *args, **kwargs):
            captured['deadline'] = args[3]
            return SimpleNamespace(task=None)
        async def wait(self, record, window):
            return {'result': 'executing'}
    monkeypatch.setattr(tasks, 'chat_tasks', Registry())
    monkeypatch.setattr(router.session_tasks, 'track', lambda *args: None)
    now = time.time()
    result = await router.go2_chat(router.ChatRequest(message='找白色猫头鹰', task_id='natural-search',
                                                   skill_id=skill, params={'target_type': 'visual', 'target': '白色猫头鹰'}),
        ExecutionContext('operator', 'admin', False, expires_at=int(now + 600)))
    assert result.status_code == 202
    assert now + SEARCH_SERVER_TIMEOUT_S <= captured['deadline'] <= time.time() + SEARCH_SERVER_TIMEOUT_S


def test_manual_search_range_endpoints_are_removed():
    from cloud.go2 import router
    assert not any(route.path.endswith('/navigation/search-scope') for route in router.router.routes)


@pytest.mark.asyncio
async def test_task_stop_without_lease_still_requires_device_feedback(monkeypatch):
    from cloud.go2 import router
    from cloud.go2.navigation.navigator import navigator
    from cloud.space.execution import ExecutionContext
    monkeypatch.setattr(router.control_lease, 'snapshot', lambda: None)
    async def stop(**_):
        return {'result': 'accepted', 'reason': 'stop_unconfirmed'}
    monkeypatch.setattr(navigator, 'stop_and_confirm', stop)
    result = await router._stop_task_motion(ExecutionContext('visitor', 'visitor', False))
    assert result['result'] == 'accepted'


@pytest.mark.asyncio
async def test_map_diagnostic_planning_does_not_block_sensor_loop(monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace
    import numpy as np
    from cloud.go2 import router
    from cloud.go2.navigation import frontier
    from cloud.space.execution import SYSTEM_CONTEXT

    entered = threading.Event()
    release = threading.Event()
    grid = SimpleNamespace(measured_floor_z=0., has_free_space_evidence=True,
        cells=np.ones((2, 2)), obstacles=np.zeros((2, 2), dtype=bool),
        origin=[0.,0.], width=[2,2], resolution=.05, map_session='test',
        is_body_clear=lambda *args: True)
    robot = SimpleNamespace(voxel_raw={'data': {}}, occupancy_grid=grid,
        odom={'x': 0., 'y': 0., 'heading': 0.}, sensor_diagnostics={'pose': {'age_s': .01}})

    def slow_selection(*args, **kwargs):
        entered.set()
        if not release.wait(.8):
            raise AssertionError('event loop blocked while planning')
        return SimpleNamespace(target=SimpleNamespace(as_dict=lambda: {'x':1.,'y':0.}))

    monkeypatch.setattr(router, 'go2', robot)
    monkeypatch.setattr(frontier, 'select_observation_target', slow_selection)
    monkeypatch.setattr(frontier, 'raycast_directions', lambda *args: {})
    monkeypatch.setattr(frontier, 'reachable_summary', lambda *args: {})
    task = asyncio.create_task(router.go2_map_debug(SYSTEM_CONTEXT))
    try:
        for _ in range(50):
            if entered.is_set():
                break
            await asyncio.sleep(.01)
        assert entered.is_set()
        assert not task.done()
        release.set()
        result = await asyncio.wait_for(task, 1)
        assert result['grid']['observation_target'] == {'x':1.,'y':0.}
        assert result['diagnostics']['pose']['age_s'] == .01
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
