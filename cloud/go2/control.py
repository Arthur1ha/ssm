"""In-process Go2 movement lease and session-owned task lifecycle."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from dataclasses import dataclass

from cloud.space.execution import ExecutionContext


class LeaseConflict(RuntimeError):
    def __init__(self, owner_session_id: str, expires_at: float) -> None:
        super().__init__("Go2 is currently controlled by another visitor")
        self.owner_session_id = owner_session_id
        self.expires_at = expires_at


@dataclass(frozen=True)
class LeaseSnapshot:
    owner_session_id: str
    owner_actor: str
    expires_at: float
    generation: int = 0


class ControlLease:
    def __init__(self, ttl_s: float | None = None) -> None:
        self._ttl_override = ttl_s
        self._owner_session_id = ""
        self._owner_actor = ""
        self._expires_at = 0.0
        self._generation = 0
        self._training_run_id = ''
        self._handoff_generation: int | None = None
        self._lock = threading.RLock()

    @property
    def ttl_s(self) -> float:
        raw = self._ttl_override if self._ttl_override is not None else os.getenv("GO2_VISITOR_LEASE_TTL_S", "30")
        try:
            return max(1.0, float(raw))
        except (TypeError, ValueError):
            return 30.0

    def _expire_unlocked(self, now: float) -> None:
        if (self._owner_session_id and self._expires_at <= now
                and self._handoff_generation != self._generation):
            self._owner_session_id = ""
            self._owner_actor = ""
            self._expires_at = 0.0
            self._training_run_id = ''

    def acquire(self, context: ExecutionContext, now: float | None = None) -> LeaseSnapshot:
        now = time.time() if now is None else now
        with self._lock:
            self._expire_unlocked(now)
            if self._handoff_generation == self._generation:
                raise LeaseConflict(self._owner_session_id, self._expires_at)
            same_owner = self._owner_session_id == context.session_id
            admin_preempts = context.actor == "admin"
            if self._owner_session_id and not same_owner and not admin_preempts:
                raise LeaseConflict(self._owner_session_id, self._expires_at)
            self._owner_session_id = context.session_id
            self._owner_actor = context.actor
            self._expires_at = now + self.ttl_s
            # Internal navigation/relative-motion preparation belongs to the
            # same ordered behavior lease. A different behavior or ordinary
            # command still gets a new generation, including for this owner.
            if not (same_owner and context.training_run_id
                    and self._training_run_id == context.training_run_id):
                self._generation += 1
            self._training_run_id = context.training_run_id or ''
            return self._snapshot_unlocked()

    def heartbeat(self, context: ExecutionContext, now: float | None = None) -> LeaseSnapshot:
        now = time.time() if now is None else now
        with self._lock:
            self._expire_unlocked(now)
            if (self._owner_session_id != context.session_id
                    or self._handoff_generation == self._generation):
                raise LeaseConflict(self._owner_session_id, self._expires_at)
            self._expires_at = now + self.ttl_s
            return self._snapshot_unlocked()

    def heartbeat_session(self, session_id: str, now: float | None = None, *,
                          generation: int | None = None) -> LeaseSnapshot:
        """Renew only an already-held lease for a running session-owned task."""
        now = time.time() if now is None else now
        with self._lock:
            self._expire_unlocked(now)
            if (not session_id or self._owner_session_id != session_id
                    or self._handoff_generation == self._generation
                    or generation is not None and generation != self._generation):
                raise LeaseConflict(self._owner_session_id, self._expires_at)
            self._expires_at = now + self.ttl_s
            return self._snapshot_unlocked()

    def hold_for_handoff(self, expected: LeaseSnapshot) -> bool:
        """A timer cannot stand in for proof that the previous motion stopped."""
        with self._lock:
            if (self._owner_session_id, self._generation) != (expected.owner_session_id, expected.generation):
                return False
            self._handoff_generation = expected.generation
            return True

    def release(self, session_id: str, *, generation: int | None = None,
                stop_confirmed: bool = False) -> bool:
        with self._lock:
            self._expire_unlocked(time.time())
            if (self._owner_session_id != session_id
                    or generation is not None and generation != self._generation):
                return False
            if self._handoff_generation == self._generation and not stop_confirmed:
                return False
            self._owner_session_id = ""
            self._owner_actor = ""
            self._expires_at = 0.0
            self._handoff_generation = None
            self._training_run_id = ''
            return True

    def snapshot(self) -> LeaseSnapshot | None:
        with self._lock:
            self._expire_unlocked(time.time())
            return self._snapshot_unlocked() if self._owner_session_id else None

    def allows(self, session_id: str, generation: int) -> bool:
        with self._lock:
            self._expire_unlocked(time.time())
            return (self._owner_session_id == session_id and self._generation == generation
                    and self._handoff_generation != generation)

    def _snapshot_unlocked(self) -> LeaseSnapshot:
        return LeaseSnapshot(self._owner_session_id, self._owner_actor, self._expires_at,
                             self._generation)


class SessionTasks:
    def __init__(self) -> None:
        self._tasks: dict[str, set[asyncio.Task]] = {}

    def track(self, session_id: str, task: asyncio.Task) -> asyncio.Task:
        tasks = self._tasks.setdefault(session_id, set())
        tasks.add(task)

        def _done(done: asyncio.Task) -> None:
            owned = self._tasks.get(session_id)
            if owned is not None:
                owned.discard(done)
                if not owned:
                    self._tasks.pop(session_id, None)

        task.add_done_callback(_done)
        return task

    def cancel(self, session_id: str) -> int:
        tasks = self.owned(session_id)
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        return len(tasks)

    def owned(self, session_id: str) -> tuple[asyncio.Task, ...]:
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        return tuple(task for task in self._tasks.get(session_id, ())
                     if not task.done() and task is not current)


control_lease = ControlLease()
session_tasks = SessionTasks()
