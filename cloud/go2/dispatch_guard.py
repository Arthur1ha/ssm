"""Server-bound semantic observation checks at Go2's physical dispatch boundary.

The scope is process-local and inherited only by the original task. Neither
model arguments nor HTTP headers can create it. It adds no device capability.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import time
from typing import Callable

from cloud.space.execution import ExecutionContext, current_context


@dataclass
class _ObservationScope:
    run_id: str
    check: Callable[[ExecutionContext, dict], bool]
    admitted: bool = False
    epoch: str | None = None


_scopes: ContextVar[tuple[_ObservationScope, ...]] = ContextVar('go2_semantic_dispatch_scopes', default=())


@contextmanager
def semantic_observation_scope(run_id: str, check_callback: Callable[[ExecutionContext, dict], bool]):
    """Retain ancestor checks while an original Graph executes its first action.

Once physical dispatch is admitted, the finite action chain does not require
the person to remain visible. Goal, run and connection checks still apply.
"""
    if not isinstance(run_id, str) or not run_id or not callable(check_callback):
        raise ValueError('invalid_semantic_observation_scope')
    scope = _ObservationScope(run_id, check_callback)
    token = _scopes.set((*_scopes.get(), scope))
    try:
        yield
    finally:
        _scopes.reset(token)


def validate_semantic_dispatch(command: str, snapshot: dict, context: ExecutionContext | None = None,
                               params: dict | None = None, *, admit: bool = False) -> None:
    """Fail closed before sending a semantic choice; stopping remains available.

``admit`` is set only at the final physical send after all other validation.
Early executor checks cannot consume the observation admission themselves.
"""
    scopes = _scopes.get()
    if not scopes or command == 'StopMove' or command == 'LIFE' and (params or {}).get('action') == 'stop_explore':
        return
    context = context or current_context()
    from cloud.space.user_goals import get_goal_registry
    run_id = context.training_graph_run_id or context.training_run_id
    if (not isinstance(snapshot, dict) or snapshot.get('connected') is False
            or not snapshot.get('epoch')
            or context.expires_at and context.expires_at <= time.time()
            or not get_goal_registry().is_current(context.goal_revision)):
        raise ValueError('semantic_observation_expired')
    for scope in scopes:
        if run_id != scope.run_id or scope.admitted and scope.epoch != snapshot['epoch']:
            raise ValueError('semantic_observation_expired')
        if not scope.admitted:
            try:
                allowed = scope.check(context, snapshot) is True
            except Exception as exc:
                raise ValueError('semantic_observation_expired') from exc
            if not allowed:
                raise ValueError('semantic_observation_expired')
    if admit:
        for scope in scopes:
            scope.admitted, scope.epoch = True, snapshot['epoch']
