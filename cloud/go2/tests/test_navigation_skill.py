"""The public navigation boundary owns its internal strategies and stop proof."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud.go2.control import ControlLease
from cloud.go2.navigation import skill, scope
from cloud.space.execution import ExecutionContext


@pytest.fixture
def navigation(monkeypatch, tmp_path):
    from cloud.agents.go2.workflows import search
    from cloud.go2.navigation import target_approach
    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    lease = ControlLease(ttl_s=30)
    context = ExecutionContext('navigation-test', 'visitor', False, expires_at=int(time.time() + 60))
    robot = SimpleNamespace(is_connected=True, _odom_session_id='odom-test')
    navigator = SimpleNamespace(stop_and_confirm=AsyncMock(return_value={'result': 'ok'}),
        go_to=AsyncMock(return_value={'status': 'succeeded', 'task_id': 'physical-task'}),
        go_to_coordinate=AsyncMock(return_value={'status': 'succeeded', 'task_id': 'physical-task'}))
    monkeypatch.setattr(skill, 'go2', robot)
    monkeypatch.setattr(skill, 'navigator', navigator)
    monkeypatch.setattr(skill, 'control_lease', lease)
    monkeypatch.setattr('cloud.go2.control.control_lease', lease)
    monkeypatch.setattr(skill, 'navigation_preflight', AsyncMock())
    monkeypatch.setattr('cloud.observability.emit_agent_event', lambda *_a, **_k: None)
    metric = AsyncMock(return_value={'result': 'blocked', 'reason': 'object_returns_unavailable',
        'navigation': {'task_id': 'completed-metric-task', 'status': 'succeeded'}, 'observation_moves': []})
    monkeypatch.setattr(target_approach, 'navigate_to_visible_target', metric)
    calls = []
    async def visual_search(target, *, context, task_id, deadline):
        calls.append((target, context, task_id, deadline, search.current_search_request(), scope.current_navigation_goal(context)))
        assert navigator.stop_and_confirm.await_count
        return {'result': 'ok', 'task_id': task_id, 'outcome': 'nearby', 'found': True,
            'stop': {'result': 'ok'}, 'approach': {'confirmation': 'visual_nearby'}, 'target_location': None}
    monkeypatch.setattr(search, 'run_search', visual_search)
    return SimpleNamespace(context=context, navigator=navigator, metric=metric, calls=calls, lease=lease)


async def test_metric_failure_runs_internal_search_with_original_identity_and_receipt(navigation):
    h = navigation
    deadline = time.time() + 30
    goal = {'target_type': 'visual', 'target': '小球'}
    with scope.navigation_request('original-navigation', deadline):
        result = await skill.navigate(goal, context=h.context)
    target, context, task_id, budget, search_request, preserved = h.calls[0]
    assert (target, context, task_id, budget) == ('小球', h.context, 'original-navigation', deadline)
    assert search_request == ('original-navigation', deadline) and preserved == goal
    assert result['task_id'] == task_id and result['arrived'] is True
    assert result['initial_navigation']['navigation']['task_id'] == 'completed-metric-task'
    assert result['fallback'] == {'strategy': 'visual_search', 'reason': 'object_returns_unavailable', 'task_id': task_id}
    assert result['target_location'] is None
    from cloud.go2.tools.registry import target_navigation_complete
    assert result['confirmation'] == 'visual_nearby'
    assert target_navigation_complete(result, '小球')
    assert h.lease.snapshot() is None


async def test_unknown_metric_work_never_starts_search(navigation):
    h = navigation
    h.metric.return_value['navigation']['status'] = 'executing'
    result = await skill.navigate({'target_type': 'visual', 'target': '小球'}, context=h.context)
    assert h.calls == [] and result['arrived'] is False
    assert result['result'] == 'accepted' and h.lease.snapshot() is not None
    assert result['navigation']['status'] == 'executing'


async def test_named_destination_needs_confirmed_stop_and_holds_original_lease_when_unknown(navigation):
    h = navigation
    h.navigator.stop_and_confirm.return_value = {'result': 'accepted', 'reason': 'stop_unconfirmed'}
    result = await skill.navigate({'target_type': 'location', 'target': '门口'}, context=h.context)
    assert result['result'] == 'accepted' and result['arrived'] is False
    assert result['navigation']['task_id'] == 'physical-task'
    owner = h.lease.snapshot()
    assert owner is not None and not h.lease.release(h.context.session_id, generation=owner.generation)


async def test_navigation_scope_survives_child_tasks_but_expires_with_owning_call(navigation):
    h = navigation
    ready, done = asyncio.Event(), asyncio.Event()
    async def child():
        assert scope.current_navigation_goal(h.context) == {'target_type': 'visual', 'target': '小球'}
        ready.set()
        await done.wait()
        with pytest.raises(ValueError, match='navigation_scope_unavailable'):
            scope.check_navigation_motion()
    with scope.navigation_context(h.context, {'target_type': 'visual', 'target': '小球'}):
        scope.bind_navigation_lease(h.context, h.lease.acquire(h.context))
        task = asyncio.create_task(child())
        await ready.wait()
    done.set()
    await task


async def test_navigation_exception_is_stopped_queryable_and_never_replayed(navigation):
    h = navigation
    h.navigator.go_to.side_effect = RuntimeError('adapter failed')
    goal = {'target_type': 'location', 'target': '门口'}
    with scope.navigation_request('failed-navigation', time.time() + 30, request_id='original-call'):
        result = await skill.navigate(goal, context=h.context)
        replay = await skill.navigate(goal, context=h.context)
    assert result['result'] == 'error' and result['stop']['result'] == 'ok'
    assert result['request_id'] == 'original-call'
    assert scope.navigation_result(h.context, 'failed-navigation') == result
    assert replay == {**result, 'replayed': True}
    assert h.navigator.go_to.await_count == 1 and h.lease.snapshot() is None


def test_internal_search_inherits_cargo_reference_and_parent_budget():
    from cloud.agents.go2.workflows.search import search_request, current_search_options, current_search_request
    reference = {'target': '箱子', 'odom_session_id': 'original-map', 'target_hint': {'center': [1, 2]}}
    with search_request('delivery', 100., require_cargo_measurement=True,
                        max_advance_m=2., target_reference=reference):
        with search_request('navigation', 200., max_advance_m=3.):
            assert current_search_request() == ('navigation', 100.)
            assert current_search_options() == {'require_cargo_measurement': True,
                'max_advance_m': 2., 'target_reference': reference}
    assert current_search_options()['require_cargo_measurement'] is False
