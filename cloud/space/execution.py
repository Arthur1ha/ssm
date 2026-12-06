"""Trusted execution context for space services and device calls.

Only the API gateway/orchestrator knows the service token. Browser supplied
identity fields are never trusted as execution context.
"""

from __future__ import annotations

import contextlib
import contextvars
import hmac
import os
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request


@dataclass(frozen=True)
class ExecutionContext:
    session_id: str
    actor: str
    persist: bool
    space_id: str = "main"
    origin_kind: str = "user_delegated"
    expires_at: int = 0
    # Populated only by server-owned identity/event adapters, never model input.
    requester: dict | None = None
    trigger_ref: str | None = None
    trigger_revision: int | None = None
    trigger_transition_id: str | None = None
    trigger_mode_epoch: int | None = None
    # Bound by the local observation adapter, never by a model or browser.
    trigger_observation_id: str | None = None
    trigger_person_id: str | None = None
    # Set only after the event Graph matched an open semantic situation.
    trigger_situation_confirmed: bool = False
    # Server-owned source occurrence. Models and browsers cannot supply this.
    trigger_event: dict | None = None
    # Bound only by the workflow after the occurrence starts its ordered chain.
    trigger_event_admitted: bool = False
    # Bound by the apply_training adapter; executors recheck the saved revision.
    training_ref: str | None = None
    training_revision: int | None = None
    training_overrides: dict | None = None
    # Bound by the confirmed teaching workflow for one exact execution step.
    training_step_index: int | None = None
    trigger_step_index: int | None = None
    training_run_id: str | None = None
    # Server-owned position in one confirmed event-driven behavior Graph.
    training_transition_id: str | None = None
    training_graph_run_id: str | None = None
    training_graph_event: dict | None = None
    training_graph_start_event: dict | None = None
    training_graph_started: bool = False
    training_graph_visit: int | None = None
    # Server-owned root-to-parent call chain in the same Graph checkpoint.
    training_ancestors: list[dict] | None = None
    # Bound by the device's response Graph after a trusted occurrence is selected.
    # These are never accepted from browser payloads or internal HTTP headers.
    response_policy_id: str | None = None
    response_policy_revision: int | None = None
    # Chosen from the original policy's verified candidate, never model input.
    response_entry_node: str | None = None
    # Derived from committed, non-skipped receipts by the behavior workflow.
    # Skipping an already-satisfied state is not a first physical dispatch.
    response_action_started: bool = False
    # Issued by the authenticated user gateway, inherited by child tools.
    goal_revision: int = 0
    # Authenticated visual input. These carry no permission or identity facts.
    # manual_behavior is constructed by the server from a validated definition.
    behavior_draft: dict | None = None
    manual_behavior: dict | None = None
    # Set by native control endpoints only, never HTTP headers/model arguments.
    # Origin still describes authority; this distinguishes explicit controls
    # from user-delegated language/behavior execution with the same authority.
    direct_control: bool = False

    @property
    def uses_training(self) -> bool:
        if not self.direct_control:
            return True
        selected = (self.training_ref, self.training_revision, self.training_overrides,
                    self.training_step_index, self.training_run_id, self.trigger_ref,
                    self.trigger_revision, self.trigger_step_index, self.trigger_event,
                    self.manual_behavior, self.response_policy_id, self.response_policy_revision,
                    self.response_entry_node,
                    self.training_transition_id, self.training_graph_run_id, self.training_graph_event,
                    self.training_graph_start_event, self.training_graph_visit,
                    self.training_ancestors,
                    True if self.training_graph_started else None)
        if self.origin_kind != 'user_delegated' or any(value is not None for value in selected):
            raise ValueError('invalid_direct_control_context')
        return False


SYSTEM_CONTEXT = ExecutionContext("system", "admin", True, origin_kind="system")
_current_context: contextvars.ContextVar[ExecutionContext] = contextvars.ContextVar(
    "space_execution_context", default=SYSTEM_CONTEXT
)


def current_context() -> ExecutionContext:
    return _current_context.get()


@contextlib.contextmanager
def use_context(context: ExecutionContext):
    token = _current_context.set(context)
    try:
        yield context
    finally:
        _current_context.reset(token)


def can_persist() -> bool:
    return current_context().persist


def require_persist(action: str = "write persistent state") -> None:
    if not can_persist():
        raise PermissionError(f"visitor session cannot {action}")


def require_admin(action: str = "access administrator state") -> None:
    """Final in-process guard for tools that expose long-term private state."""
    if current_context().actor != "admin":
        raise PermissionError(f"visitor session cannot {action}")


async def require_service_context(
    x_ssm_service_token: str | None = Header(default=None),
    x_ssm_session_id: str | None = Header(default=None),
    x_ssm_actor: str | None = Header(default=None),
    x_ssm_persist: str | None = Header(default=None),
    x_ssm_space_id: str = Header(default="main"),
    x_ssm_origin_kind: str = Header(default="user_delegated"),
    x_ssm_expires_at: str | None = Header(default=None),
    x_ssm_goal_revision: str | None = Header(default=None),
) -> ExecutionContext:
    """Authenticate an internal call and normalize its trusted context."""
    expected = os.getenv("SSM_INTERNAL_SERVICE_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="SSM internal service token is not configured")
    if not x_ssm_service_token or not hmac.compare_digest(x_ssm_service_token, expected):
        raise HTTPException(status_code=401, detail="invalid internal service token")
    if not x_ssm_session_id or len(x_ssm_session_id) > 128:
        raise HTTPException(status_code=400, detail="invalid session context")
    if x_ssm_actor not in {"admin", "visitor"}:
        raise HTTPException(status_code=400, detail="invalid actor context")
    if x_ssm_space_id != "main":
        raise HTTPException(status_code=400, detail="invalid space context")
    # Direct in-process callers may omit newly added FastAPI Header arguments;
    # in that case Python passes the Header marker rather than its default.
    if not isinstance(x_ssm_origin_kind, str):
        x_ssm_origin_kind = "user_delegated"
    if not isinstance(x_ssm_expires_at, str):
        x_ssm_expires_at = None
    if x_ssm_origin_kind not in {"user_delegated", "agent_autonomous"}:
        raise HTTPException(status_code=400, detail="invalid origin context")
    try:
        expires_at = int(x_ssm_expires_at or 0)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid session expiry") from exc
    try:
        goal_revision = int(x_ssm_goal_revision) if isinstance(x_ssm_goal_revision, str) else 0
        if goal_revision < 0:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid goal revision") from exc
    if goal_revision:
        from cloud.space.user_goals import get_goal_registry
        if not get_goal_registry().is_current(goal_revision):
            raise HTTPException(status_code=409, detail="user_goal_superseded")

    requested_persist = str(x_ssm_persist or "").lower() in {"1", "true", "yes"}
    # Role is authoritative: a compromised/buggy caller cannot make a visitor
    # persistent merely by toggling one header.
    persist = x_ssm_actor == "admin" and requested_persist
    if x_ssm_origin_kind == "agent_autonomous":
        return ExecutionContext(x_ssm_session_id, "visitor", False, "main", "agent_autonomous", expires_at,
                                goal_revision=goal_revision)
    return ExecutionContext(x_ssm_session_id, x_ssm_actor, persist, "main", "user_delegated", expires_at,
                            goal_revision=goal_revision)


async def require_authenticated_read(request: Request):
    """Accept either a signed browser session or an authenticated service call."""
    if request.headers.get("X-SSM-Service-Token"):
        return await require_service_context(
            x_ssm_service_token=request.headers.get("X-SSM-Service-Token"),
            x_ssm_session_id=request.headers.get("X-SSM-Session-Id"),
            x_ssm_actor=request.headers.get("X-SSM-Actor"),
            x_ssm_persist=request.headers.get("X-SSM-Persist"),
            x_ssm_space_id=request.headers.get("X-SSM-Space-Id", "main"),
            x_ssm_origin_kind=request.headers.get("X-SSM-Origin-Kind", "user_delegated"),
            x_ssm_expires_at=request.headers.get("X-SSM-Expires-At"),
            x_ssm_goal_revision=request.headers.get("X-SSM-Goal-Revision"),
        )
    from cloud.api.auth import require_session
    return await require_session(request)


async def require_admin_read(request: Request):
    session = await require_authenticated_read(request)
    actor = session.actor if isinstance(session, ExecutionContext) else session.get("actor")
    if actor != "admin":
        raise HTTPException(status_code=403, detail="administrator permission required")
    return session

