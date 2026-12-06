"""One navigation skill owns destination resolution, approach and stop proof.

Visual localization and the existing search Graph are internal strategies of
this invocation. Neither strategy dispatches another public tool or goal.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
import math
import time
from uuid import uuid4
from cloud.agents.common.runner import invoke_blocking

from cloud.go2.connection import go2
from cloud.go2.control import control_lease, LeaseConflict
from cloud.go2.navigation.contract import NAVIGATION_TIMEOUT_S, validate_navigation_goal
from cloud.go2.navigation.navigator import navigator
from cloud.go2.navigation.scope import (
    bind_navigation_lease, block_navigation, check_navigation_lease, current_navigation_request,
    navigation_context, navigation_lease_generation, navigation_preflight,
    current_navigation_request_id, navigation_effect_identity, navigation_receipts,
)
from cloud.space.execution import current_context, use_context


_VISUAL_RECOVERABLE = frozenset({
    'target_not_visible', 'localization_unavailable', 'map_unavailable',
    'object_returns_unavailable', 'target_lidar_disagreement',
    'position_uncertainty_excessive', 'ground_ray_unreliable',
    'ground_intersection_unreliable', 'pose_invalid', 'pose_3d_unavailable',
    'sensor_sample_unavailable', 'measured_floor_unavailable',
    'target_ground_unverified', 'target_outside_local_map', 'calibration_unavailable',
})


async def _stop(context):
    try:
        check_navigation_lease(context)
    except ValueError as exc:
        return {'result': 'accepted', 'reason': str(exc)}
    expected = control_lease.snapshot()
    if expected is None or expected.generation != navigation_lease_generation(context):
        return {'result': 'accepted', 'reason': 'control_lease_changed'}
    try:
        result = await asyncio.wait_for(navigator.stop_and_confirm(
            owner_session_id=context.session_id, lease_generation=expected.generation), timeout=5.)
    except Exception:
        result = {'result': 'accepted', 'reason': 'stop_unconfirmed'}
    if result.get('result') != 'ok':
        control_lease.hold_for_handoff(expected)
    return result


async def _guarded(operation, context, deadline):
    """Keep slow perception/search owned until completion or physical cleanup."""
    task = asyncio.create_task(operation)
    try:
        while not task.done():
            await navigation_preflight(context)
            if time.time() >= deadline:
                raise TimeoutError('navigation_deadline_exceeded')
            await asyncio.wait({task}, timeout=min(.2, max(.001, deadline - time.time())))
        return task.result()
    except (ValueError, TimeoutError) as exc:
        block_navigation(context, str(exc))
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        stopped = await _stop(context)
        receipt = (task.result() if not task.cancelled() and task.exception() is None else None)
        return {'result': ('accepted' if stopped.get('result') != 'ok' else
                           'timeout' if isinstance(exc, TimeoutError) else 'blocked'),
                'reason': 'stop_unconfirmed' if stopped.get('result') != 'ok' else str(exc),
                'stop': stopped, **({'navigation_receipt': receipt} if receipt else {})}
    except asyncio.CancelledError:
        block_navigation(context, 'cancelled')
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop(context)
        raise
    except Exception as exc:
        block_navigation(context, 'navigation_failed')
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        stopped = await _stop(context)
        return {'result': 'error' if stopped.get('result') == 'ok' else 'accepted',
                'reason': 'navigation_failed' if stopped.get('result') == 'ok' else 'stop_unconfirmed',
                'error_type': type(exc).__name__, 'stop': stopped,
                'motion_receipts': navigation_receipts(context)}
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _identity(context):
    from cloud.agents.common.effects import current_effect
    effect = current_effect()
    parts = list(effect[1]) if effect else [context.session_id, uuid4().hex]
    return 'navigation_' + sha256('\0'.join(parts).encode()).hexdigest()[:32]


def _project(result, goal, task_id):
    result = dict(result) if isinstance(result, dict) else {'result': 'error', 'reason': 'invalid_navigation_result'}
    kind = goal['target_type']
    if kind == 'visual':
        metric = result.get('confirmation') == 'odom_stopped_and_visual_recheck'
        approach_confirmation = (result.get('approach') or {}).get('confirmation')
        nearby = (result.get('result') == 'ok' and result.get('outcome') == 'nearby'
            and result.get('found') is True and (result.get('stop') or {}).get('result') == 'ok'
            and approach_confirmation in {
                'visual_nearby', 'visual_nearby_and_cargo_localized', 'visual_nearby_and_cargo_estimated'})
        if nearby:
            result['confirmation'] = approach_confirmation
        arrived = result.get('result') == 'ok' and (metric or nearby)
        if 'arrived' in result:
            arrived = bool(result['arrived']) and arrived
    else:
        arrived = (result.get('result') == 'ok'
            and (result.get('navigation') or {}).get('status') == 'succeeded'
            and (result.get('stop') or {}).get('result') == 'ok')
    return {**result, 'target_type': kind, 'target': goal.get('target') if kind != 'coordinate' else
            {'x': goal['x'], 'y': goal['y']}, 'task_id': task_id, 'arrived': arrived}


async def _visual(goal, context, task_id, deadline):
    from cloud.agents.go2.workflows.search import run_search, search_request, current_search_options
    from cloud.go2.navigation.target_approach import navigate_to_visible_target
    from cloud.observability import emit_agent_event
    target = goal['target']
    session = getattr(go2, '_odom_session_id', None)
    search_options = current_search_options()
    options = {'allow_reobservation': False}
    advance_limit = goal.get('max_advance_m', search_options['max_advance_m'])
    if advance_limit is not None and search_options['max_advance_m'] is not None:
        advance_limit = min(advance_limit, search_options['max_advance_m'])
    if advance_limit is not None:
        options['max_advance_m'] = advance_limit
    result = await navigate_to_visible_target(target, **options)
    if (not isinstance(result, dict) or result.get('result') not in {'blocked', 'error'}
            or result.get('reason') not in _VISUAL_RECOVERABLE):
        return result
    receipts = list(result.get('observation_moves') or [])
    if result.get('navigation'):
        receipts.append(result['navigation'])
    if any(row.get('status', row.get('result')) not in {'succeeded', 'failed', 'blocked', 'ok', 'error'}
           for row in receipts):
        stopped = await _stop(context)
        return {**result, 'result': 'accepted', 'cause': result.get('reason'),
                'reason': 'navigation_unconfirmed', 'stop': stopped}
    await navigation_preflight(context)
    if session is None or session != getattr(go2, '_odom_session_id', None):
        return {**result, 'reason': 'odom_session_mismatch'}
    stopped = await _stop(context)
    if stopped.get('result') != 'ok':
        return {'result': 'accepted', 'reason': 'stop_unconfirmed', 'stop': stopped,
                'initial_navigation': result}
    await navigation_preflight(context)
    if session != getattr(go2, '_odom_session_id', None):
        return {**result, 'reason': 'odom_session_mismatch', 'stop': stopped}
    remaining = advance_limit
    if remaining is not None:
        distances = [row.get('travelled_distance_m', row.get('distance_m')) for row in receipts]
        if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in distances):
            return result
        remaining -= sum(distances)
        if remaining <= 0:
            return result
    if time.time() >= deadline:
        return {**result, 'reason': 'navigation_deadline_exceeded', 'stop': stopped}
    emit_agent_event('navigation.fallback', tool='go2_navigate', phase='visual_search',
        reason=result['reason'], task_id=task_id, target=target, deadline=deadline)
    reference = dict(search_options['target_reference'] or {})
    reference.setdefault('target', target)
    reference.setdefault('odom_session_id', session)
    for key in ('target_location', 'target_hint'):
        if result.get(key) is not None:
            reference.setdefault(key, result[key])
    with search_request(task_id, deadline, max_advance_m=remaining, target_reference=reference):
        searched = await run_search(target, context=context, task_id=task_id, deadline=deadline)
    return {**searched, 'initial_navigation': result,
            'fallback': {'strategy': 'visual_search', 'reason': result['reason'], 'task_id': task_id},
            **({'max_advance_m': goal['max_advance_m']} if 'max_advance_m' in goal else {})}


async def _destination(goal, context):
    if goal['target_type'] == 'location':
        receipt = await navigator.go_to(goal['target'], owner_session_id=context.session_id)
    else:
        receipt = await navigator.go_to_coordinate(goal['x'], goal['y'], owner_session_id=context.session_id)
    # Navigation's terminal state and fresh stop evidence have separate meaning.
    stopped = await _stop(context)
    status = receipt.get('status')
    return {'result': ('accepted' if stopped.get('result') != 'ok' else
                       'ok' if status == 'succeeded' else
                       'error' if status == 'failed' else status or 'blocked'),
            'reason': 'stop_unconfirmed' if stopped.get('result') != 'ok' else receipt.get('reason'),
            'navigation': receipt, 'stop': stopped,
            **{key: receipt[key] for key in ('message', 'last_trusted_pose', 'actual_goal') if key in receipt}}


async def _navigate(goal, context, task_id, deadline):
    """Await one complete goal; the caller owns its original effect identity."""
    if not go2.is_connected:
        return _project({'result': 'blocked', 'reason': 'disconnected'}, goal, task_id)
    if (goal['target_type'] == 'coordinate' and 'localization_session_id' in goal
            and goal['localization_session_id'] != getattr(go2, '_odom_session_id', None)):
        return _project({'result': 'blocked', 'reason': 'localization_session_changed'}, goal, task_id)
    with use_context(context), navigation_context(context, goal):
        lease = control_lease.acquire(context)
        bind_navigation_lease(context, lease)
        try:
            await navigation_preflight(context)
            operation = (_visual(goal, context, task_id, deadline) if goal['target_type'] == 'visual'
                         else _destination(goal, context))
            result = await _guarded(operation, context, deadline)
            if not isinstance(result, dict):
                result = {'result': 'error', 'reason': 'invalid_navigation_result'}
            if result.get('result') not in {'accepted', 'executing', 'unknown'}:
                stop = result.get('stop') or {}
                if stop.get('result') != 'ok':
                    stopped = await _stop(context)
                    result = {**result, **({'standoff': stop} if stop else {}), 'stop': stopped}
                    if stopped.get('result') != 'ok':
                        result = {**result, 'cause': result.get('reason'),
                                  'result': 'accepted', 'reason': 'stop_unconfirmed'}
            if result.get('result') in {'accepted', 'executing', 'unknown'}:
                control_lease.hold_for_handoff(lease)
            elif (result.get('stop') or {}).get('result') == 'ok':
                control_lease.release(context.session_id, generation=lease.generation, stop_confirmed=True)
            return _project({**result, 'motion_receipts': navigation_receipts(context)}, goal, task_id)
        except ValueError as exc:
            block_navigation(context, str(exc))
            stopped = await _stop(context)
            if stopped.get('result') == 'ok':
                control_lease.release(context.session_id, generation=lease.generation, stop_confirmed=True)
            return _project({'result': 'blocked' if stopped.get('result') == 'ok' else 'accepted',
                'reason': str(exc) if stopped.get('result') == 'ok' else 'stop_unconfirmed',
                'stop': stopped, 'motion_receipts': navigation_receipts(context)}, goal, task_id)
        except asyncio.CancelledError:
            block_navigation(context, 'cancelled')
            stopped = await _stop(context)
            if stopped.get('result') == 'ok':
                control_lease.release(context.session_id, generation=lease.generation, stop_confirmed=True)
            else:
                control_lease.hold_for_handoff(lease)
            error = asyncio.CancelledError()
            error.navigation_result = _project({'result': 'cancelled' if stopped.get('result') == 'ok' else 'accepted',
                'reason': 'cancelled' if stopped.get('result') == 'ok' else 'stop_unconfirmed',
                'stop': stopped, 'motion_receipts': navigation_receipts(context)}, goal, task_id)
            raise error
        except Exception as exc:
            block_navigation(context, 'navigation_failed')
            stopped = await _stop(context)
            if stopped.get('result') == 'ok':
                control_lease.release(context.session_id, generation=lease.generation, stop_confirmed=True)
            else:
                control_lease.hold_for_handoff(lease)
            return _project({'result': 'error' if stopped.get('result') == 'ok' else 'accepted',
                'reason': 'navigation_failed' if stopped.get('result') == 'ok' else 'stop_unconfirmed',
                'error_type': type(exc).__name__, 'stop': stopped,
                'motion_receipts': navigation_receipts(context)}, goal, task_id)


async def navigate(params, *, context=None):
    """Reserve the original request in the existing effect ledger; never replay motion."""
    from cloud.agents.common.effects import FileEffectLedger
    from cloud.agents.go2.workflows.search import current_search_request
    context = context or current_context()
    goal = validate_navigation_goal(params, require_localization_session=context.uses_training)
    request = current_navigation_request() or current_search_request()
    task_id = request[0] if request else _identity(context)
    request_id = current_navigation_request_id()
    parent = current_search_request()
    metadata = {**({'request_id': request_id} if request_id else {}),
                **({'search_id': parent[0]} if parent else {})}
    deadline = min(time.time() + NAVIGATION_TIMEOUT_S, context.expires_at or math.inf,
                   request[1] if request else math.inf)
    ledger = FileEffectLedger()
    identity = navigation_effect_identity(context, task_id)
    reserved = await invoke_blocking(ledger.reserve, *identity, 'go2_navigate', goal)
    if reserved['reservation'] != 'new':
        return {**_project(reserved.get('result') or {'result': 'unknown',
            'reason': 'navigation_result_unconfirmed'}, goal, task_id), **metadata, 'replayed': True}
    try:
        result = await _navigate(goal, context, task_id, deadline)
    except LeaseConflict:
        result = _project({'result': 'blocked', 'reason': 'control_lease_conflict'}, goal, task_id)
    except asyncio.CancelledError as exc:
        receipt = {**getattr(exc, 'navigation_result', _project({'result': 'unknown',
            'reason': 'navigation_cancelled_unconfirmed'}, goal, task_id)), **metadata}
        await invoke_blocking(ledger.mark_result, *identity, receipt)
        raise
    result = {**result, **metadata}
    await invoke_blocking(ledger.mark_result, *identity, result)
    return result
