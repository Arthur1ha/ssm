"""Server-owned latest user target, shared by API and orchestration processes.

This is cancellation provenance, not an agent loop or a device-state source.
Only authenticated external entry points advance it; child tools inherit it.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from hashlib import sha256

from cloud.storage.json_files import locked_directory, read_record, write_record


class GoalSuperseded(asyncio.CancelledError):
    """A newer authenticated user target replaced this Graph run."""


class GoalRegistry:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.path = self.directory / "current.json"

    def current(self) -> dict:
        # The initial positive generation also binds autonomous work received
        # before the first user command; zero means deliberately unbound only.
        return read_record(self.path) or {"revision": 1}

    def advance(self, session_id: str, run_id: str = "") -> int:
        if not session_id:
            raise ValueError("trusted user session required")
        with locked_directory(self.directory):
            current = self.current()
            identity = sha256(f"{session_id}\0{run_id}".encode()).hexdigest()
            request = self.directory / "requests" / (identity + ".json")
            prior = read_record(request) if run_id else None
            if prior:
                if prior.get("stopped"):
                    raise GoalSuperseded("user_stop")
                if current["revision"] != prior["revision"]:
                    raise GoalSuperseded("request_already_superseded")
                return prior["revision"]
            revision = max(int(current["revision"]) + 1, int(time.time() * 1000))
            if run_id:
                write_record(request, {"schema_version": 1, "revision": revision})
            write_record(self.path, {"schema_version": 1, "revision": revision,
                                    "session_id": session_id, "run_id": run_id})
        return revision

    def request_path(self, session_id: str, request_id: str) -> Path:
        identity = sha256(f"{session_id}\0{request_id}".encode()).hexdigest()
        return self.directory / "requests" / (identity + ".json")

    def bind_request(self, session_id: str, request_id: str, revision: int, *,
                     intent: dict | None = None) -> None:
        """Bind a clarification request to its original server-owned target."""
        with locked_directory(self.directory):
            path = self.request_path(session_id, request_id)
            prior = read_record(path) or {}
            if prior.get("stopped"):
                raise GoalSuperseded("user_stop")
            if prior.get("revision") not in (None, revision):
                raise GoalSuperseded("request_already_superseded")
            self.check(revision)
            if intent and prior.get("intent"):
                raise ValueError("intent_already_submitted")
            write_record(path, {**prior, "schema_version": 1, "revision": revision,
                                **({"intent": intent} if intent else {})})

    def intent(self, session_id: str, request_id: str) -> dict | None:
        return (read_record(self.request_path(session_id, request_id)) or {}).get("intent")

    def record_reply(self, session_id: str, request_id: str, event: dict) -> None:
        """Attach only the public terminal event to this submission, including resumes."""
        with locked_directory(self.directory):
            path = self.request_path(session_id, request_id)
            row = read_record(path) or {}
            intent = row.get("intent")
            if (not intent or "reply" in intent or not self.is_current(row["revision"])
                    or any(intent[key] != event.get(key) for key in ("goal_revision", "trace_id", "run_id"))):
                return
            intent["reply"] = {key: event[key] for key in (
                "type", "event_id", "agent_id", "trace_id", "run_id", "status",
                "text", "emotion", "reply_kind", "goal_revision") if key in event}
            write_record(path, row)

    def stop(self, session_id: str, request_id: str = "", revision: int | None = None) -> dict:
        """Atomically revoke only the addressed goal; retire early requests too."""
        with locked_directory(self.directory):
            current = self.current()
            path = self.request_path(session_id, request_id) if request_id else None
            prior = read_record(path) if path else None
            if request_id and revision:
                bound = (prior or {}).get("revision", (prior or {}).get("goal_revision"))
                if bound is None and current.get("session_id") == session_id and current.get("run_id") == request_id:
                    bound = current["revision"]
                if bound != revision:
                    return {"result": "superseded", "goal_revision": revision,
                            "physical_stop": "not_required"}
            if revision:
                stopped = read_record(self.request_path(session_id, "stop:" + str(revision)))
                if stopped:
                    return {**stopped, "duplicate": True}
            if prior and prior.get("stopped"):
                return {**prior, "duplicate": True}
            target = revision or (prior or {}).get("revision")
            if not target and request_id:
                if current.get("session_id") == session_id and current.get("run_id") == request_id:
                    target = current["revision"]
                else:
                    receipt = {"schema_version": 1, "stopped": True, "result": "cancelled", "goal_revision": 0,
                               "physical_stop": "not_required"}
                    write_record(path, receipt)
                    return receipt
            if (target != current["revision"] or current.get("session_id") != session_id
                    or (prior and revision and prior.get("revision") != revision)
                    or (revision and request_id and not prior and current.get("run_id") != request_id)):
                return {"result": "superseded", "goal_revision": target or 0,
                        "physical_stop": "not_required"}
            request_id = request_id or current.get("run_id", "")
            path = self.request_path(session_id, request_id)
            next_revision = max(int(current["revision"]) + 1, int(time.time() * 1000))
            receipt = {"schema_version": 1, "stopped": True, "result": "cancelled", "revision": target,
                       "goal_revision": target, "stop_revision": next_revision,
                       "request_id": request_id, "physical_stop": "unknown"}
            write_record(path, receipt)
            write_record(self.request_path(session_id, "stop:" + str(target)), receipt)
            write_record(self.path, {"schema_version": 1, "revision": next_revision, "session_id": session_id,
                                    "run_id": "stop_" + request_id, "stopped_revision": target})
            return receipt

    def finish_stop(self, session_id: str, receipt: dict, result: dict) -> None:
        with locked_directory(self.directory):
            write_record(self.request_path(session_id, receipt["request_id"]),
                         {**receipt, **result})
            write_record(self.request_path(session_id, "stop:" + str(receipt["goal_revision"])),
                         {**receipt, **result})

    def is_current(self, revision: int) -> bool:
        # Unbound maintenance/autonomous callers retain their existing guards.
        return revision == 0 or self.current()["revision"] == revision

    def check(self, revision: int) -> None:
        if not self.is_current(revision):
            raise GoalSuperseded("newer_user_goal")


def get_goal_registry() -> GoalRegistry:
    # No import-time disk writes, and tests can use an isolated directory.
    return GoalRegistry(os.getenv("SSM_USER_GOALS_DIR", str(
        Path(__file__).parent / "data" / "user_goals")))


async def run_for_goal(awaitable, revision: int):
    """Cancel the existing LangGraph task even while its model/HTTP awaits.

    Synchronous adapters already use daemon threads via invoke_blocking. Their
    late receipts stay attached to the original effect identity; cancelling
    this await never waits for or replays that physical dispatch.
    """
    if not revision:
        return await awaitable
    registry = get_goal_registry()
    task = asyncio.create_task(awaitable)

    async def watch():
        while registry.is_current(revision):
            await asyncio.sleep(.05)
        raise GoalSuperseded("newer_user_goal")

    watcher = asyncio.create_task(watch())
    try:
        registry.check(revision)
        done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
        if watcher in done:
            await watcher
        try:
            result = await task
        except BaseException:
            # LangGraph distinguishes node-raised CancelledError from an
            # externally cancelled task and may wrap it as NodeCancelledError.
            # The server-owned version remains the authoritative reason.
            registry.check(revision)
            raise
        registry.check(revision)
        return result
    finally:
        for child in (task, watcher):
            if not child.done():
                child.cancel()
        await asyncio.gather(task, watcher, return_exceptions=True)
