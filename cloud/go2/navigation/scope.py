"""Trusted identity of one navigation invocation across its internal stages."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
import time


_request = ContextVar('go2_navigation_request', default=None)
_scope = ContextVar('go2_navigation_scope', default=None)


@dataclass
class _NavigationScope:
    context: object
    goal: dict
    lease_generation: int | None = None
    active: bool = True
    blocked_reason: str | None = None
    started: bool = False
    receipts: list | None = None


@contextmanager
def navigation_request(task_id, deadline, *, request_id=None):
    token = _request.set((task_id, deadline, request_id))
    try:
        yield
    finally:
        _request.reset(token)


def current_navigation_request():
    value = _request.get()
    return value[:2] if value else None


def current_navigation_request_id():
    value = _request.get()
    return value[2] if value else None


def navigation_effect_identity(context, task_id):
    return ('go2', 'navigation:' + context.space_id + ':' + context.session_id, task_id, 'result')


def navigation_result(context, task_id):
    from cloud.agents.common.effects import FileEffectLedger
    record = FileEffectLedger().read(*navigation_effect_identity(context, task_id))
    if record is None:
        return None
    return {**(record.get('result') or {'result': 'unknown', 'reason': 'navigation_result_unconfirmed'}),
            'task_id': task_id}


@contextmanager
def navigation_context(context, params):
    scope = _NavigationScope(context, deepcopy(params))
    token = _scope.set(scope)
    try:
        yield
    finally:
        # Children inherit the same scope object. A late child loses admission
        # when its owning skill finishes, even if it retained its ContextVar.
        scope.active = False
        _scope.reset(token)


def current_navigation_context():
    scope = _scope.get()
    return scope.context if scope is not None else None


def current_navigation_goal(context):
    scope = _scope.get()
    if scope is None or not scope.active or context is not scope.context:
        return None
    return deepcopy(scope.goal)


def bind_navigation_lease(context, lease):
    scope = _scope.get()
    if scope is None or not scope.active or context is not scope.context:
        raise ValueError('navigation_scope_unavailable')
    if scope.lease_generation is not None:
        raise ValueError('navigation_lease_already_bound')
    scope.lease_generation = lease.generation


def navigation_lease_generation(context):
    scope = _scope.get()
    if scope is None or not scope.active or context is not scope.context:
        return None
    return scope.lease_generation


def check_navigation_lease(context):
    from cloud.go2.control import control_lease
    scope = _scope.get()
    if (scope is None or not scope.active or context is not scope.context
            or scope.lease_generation is None):
        raise ValueError('navigation_scope_unavailable')
    if not control_lease.allows(context.session_id, scope.lease_generation):
        raise ValueError('control_lease_changed')


def check_navigation_motion():
    """Nonblocking per-frame check; exact behavior I/O runs outside this loop."""
    scope = _scope.get()
    if scope is None:
        return
    check_navigation_lease(scope.context)
    if scope.blocked_reason:
        raise ValueError(scope.blocked_reason)
    if scope.context.expires_at and time.time() >= scope.context.expires_at:
        raise ValueError('execution_context_expired')


def block_navigation(context, reason):
    scope = _scope.get()
    if scope is not None and context is scope.context:
        scope.blocked_reason = reason


def navigation_started(context, goal):
    scope = _scope.get()
    return bool(scope is not None and scope.active and context is scope.context
                and scope.goal == goal and scope.started)


def mark_navigation_started(context):
    scope = _scope.get()
    if scope is not None and scope.active and context is scope.context:
        check_navigation_motion()
        scope.started = True


def record_navigation_receipt(receipt):
    scope = _scope.get()
    if scope is not None and scope.active:
        if scope.receipts is None:
            scope.receipts = []
        scope.receipts.append(deepcopy(receipt))


def navigation_receipts(context):
    scope = _scope.get()
    return deepcopy(scope.receipts or []) if scope is not None and context is scope.context else []


async def navigation_preflight(context):
    """Recheck the original goal and exact behavior before internal movement."""
    from cloud.go2.tools.executor import _training_preflight, validate_execution_context
    goal = current_navigation_goal(context)
    if goal is None:
        if _scope.get() is not None:
            raise ValueError('navigation_scope_unavailable')
        return
    try:
        validate_execution_context(context)
        check_navigation_motion()
        checked = await _training_preflight('NAVIGATE', goal, context)
        if not checked['allowed']:
            reasons = checked.get('reasons') or []
            raise ValueError(reasons[0].get('code', 'navigation_training_changed') if reasons else 'navigation_training_changed')
        # Validation can yield; never dispatch under the next lease.
        validate_execution_context(context)
        check_navigation_lease(context)
    except ValueError as exc:
        _scope.get().blocked_reason = str(exc)
        raise
