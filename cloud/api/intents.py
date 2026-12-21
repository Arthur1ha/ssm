"""Authenticated command gateway and per-session SSE event bridge."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict, deque
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, model_validator

from cloud.api.auth import require_csrf, require_session, session_is_active
from cloud.api.policy import audit_event, ensure_go2_action, ensure_instant_action
from cloud.cards.registry import get_registry
from cloud.mqtt_signing import MqttSignatureError, sign_message
from cloud.space.registry import DEFAULT_SPACE_ID, card_device_id, get_space_registry
from cloud.observability import current_event_context, emit_agent_event

logger = logging.getLogger(__name__)
device_chat_logger = logging.getLogger("cloud.esp32.chat")
router = APIRouter(tags=["gateway"])

_mqtt_client = None
_velocity_goal_scopes: dict[tuple[str, str], tuple[int, float]] = {}
def record_lamp_task_result(task_id: str, result: dict[str, Any]) -> bool:
    """Only an existing durable reservation can own a device receipt."""
    from cloud.esp32.physical_tasks import record_result
    unit_id = os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")
    return record_result(task_id, unit_id, result)


def init_mqtt(client) -> None:
    global _mqtt_client
    _mqtt_client = client


def _service_token() -> str:
    token = os.getenv("SSM_INTERNAL_SERVICE_TOKEN", "")
    if len(token) < 16:
        raise HTTPException(status_code=503, detail="SSM_INTERNAL_SERVICE_TOKEN is not configured")
    return token


def _context(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": session["session_id"],
        "actor": session["actor"],
        "persist": session.get("persist", session["actor"] == "admin"),
        "space_id": DEFAULT_SPACE_ID,
        "issued_at": session["issued_at"],
        "expires_at": session["expires_at"],
        "goal_revision": session.get("goal_revision", 0),
    }


def _mqtt_publish(topic: str, payload: dict[str, Any], *, qos: int = 1) -> None:
    if _mqtt_client is None:
        raise HTTPException(status_code=503, detail="internal message bus is unavailable")
    try:
        info = _mqtt_client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)
        rc = getattr(info, "rc", 0)
        if rc != 0:
            raise RuntimeError(f"MQTT publish rc={rc}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="internal message bus publish failed") from exc


def _mqtt_publish_signed(topic: str, payload: dict[str, Any], *, qos: int = 1) -> None:
    """Publish an authenticated control message without exposing a reusable token."""
    try:
        signed = sign_message(topic, payload)
    except MqttSignatureError as exc:
        raise HTTPException(
            status_code=503, detail="MQTT control-plane signing is not configured"
        ) from exc
    _mqtt_publish(topic, signed, qos=qos)


def _internal_headers(session: dict[str, Any]) -> dict[str, str]:
    context = _context(session)
    return {
        "Content-Type": "application/json",
        "X-SSM-Service-Token": _service_token(),
        "X-SSM-Session-Id": context["session_id"],
        "X-SSM-Actor": context["actor"],
        "X-SSM-Persist": "true" if context["persist"] else "false",
        "X-SSM-Space-Id": context["space_id"],
        "X-SSM-Origin-Kind": "user_delegated",
        "X-SSM-Expires-At": str(context["expires_at"]),
        "X-SSM-Goal-Revision": str(context["goal_revision"]),
    }


async def begin_user_goal(session: dict[str, Any], run_id: str = "", *,
                          resume_run=None, prepare: bool = True) -> dict[str, Any]:
    """Bind a new authenticated external target, or continue its exact run.

    Activity user_revision invalidates activity starts; goal_revision cancels
    superseded Graph/tool work. Internal calls never advance either target.
    """
    from cloud.space.user_goals import get_goal_registry
    from cloud.space.execution import ExecutionContext
    registry = get_goal_registry()
    current = registry.current()
    if resume_run is not None:
        revision = resume_run.goal_revision
        if not revision or not registry.is_current(revision):
            raise HTTPException(status_code=409, detail="user_goal_superseded")
        return {**session, "goal_revision": revision}
    if run_id and current.get("session_id") == session["session_id"] and current.get("run_id") == run_id:
        return {**session, "goal_revision": current["revision"]}
    from cloud.space.user_goals import GoalSuperseded
    try:
        revision = registry.advance(session["session_id"], run_id)
    except GoalSuperseded as exc:
        raise HTTPException(status_code=409, detail="user_goal_superseded") from exc
    trusted = {**session, "goal_revision": revision}
    if prepare:
        from cloud.go2.service import prepare_user_goal
        context = ExecutionContext(session["session_id"], session["actor"],
            session["actor"] == "admin", DEFAULT_SPACE_ID, "user_delegated",
            int(session["expires_at"]), goal_revision=revision)
        receipt = await prepare_user_goal(context)
        if not registry.is_current(revision):
            raise HTTPException(status_code=409, detail="user_goal_superseded")
        # A stop awaiting device evidence blocks that device's next movement,
        # not a new conversation or work for the lamp. Its adapter keeps the
        # old lease/hold and validates it again at the physical boundary.
        trusted["go2_handoff"] = receipt
    return trusted


def _sync_internal_request(
    path: str,
    method: str,
    session: dict[str, Any],
    body: dict[str, Any] | None = None,
) -> Any:
    base = os.getenv("SSM_INTERNAL_API_BASE_URL", "http://127.0.0.1:8082").rstrip("/")
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base + path,
        data=data,
        headers=_internal_headers(session),
        method=method,
    )
    try:
        # The API callback must stay on the internal route even when the host
        # exports HTTP_PROXY for outbound traffic. Go2 may need up to 20 s to
        # confirm a motion command, so allow that response to complete.
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct_opener.open(request, timeout=25) as response:  # noqa: S310 - configured internal base
            raw = response.read()
            return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("detail", "internal device request rejected")
        except Exception:
            detail = "internal device request rejected"
        raise HTTPException(status_code=exc.code, detail=detail) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="internal device service unavailable") from exc


async def _internal_request(
    path: str,
    method: str,
    session: dict[str, Any],
    body: dict[str, Any] | None = None,
) -> Any:
    return await asyncio.to_thread(_sync_internal_request, path, method, session, body)


class TrainingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    unit_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    transition_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    teaching_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    proposal_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")

    @model_validator(mode='after')
    def selected_object_or_transition(self):
        if self.teaching_id is None and self.transition_id is None:
            raise ValueError('selection_requires_teaching_or_transition')
        return self


def validate_training_selection(selection, session, *, unit_id=None):
    if selection is None:
        return None
    from cloud.agents.common.training import service
    from cloud.agents.common.training.policy import definition_transition_ids
    try:
        selected = TrainingSelection.model_validate(selection).model_dump(exclude_none=True)
        if unit_id and selected['unit_id'] != unit_id:
            raise ValueError('selection_unit_mismatch')
        viewer = {**session, 'space_id': session.get('space_id', DEFAULT_SPACE_ID)}
        snapshot = service.snapshot(selected['unit_id'], viewer)
        transition_id = selected.get('transition_id')
        # A behavior is selectable even when it only calls other behaviors.
        # If present, transition_id remains a Card transition identity, never
        # a graph edge or a transition borrowed from a referenced child.
        if transition_id is not None and not any(
                e['id'] == transition_id and e['trainable'] for e in snapshot['catalog']['transitions']):
            raise ValueError('invalid_selection_transition')
        if selected.get('proposal_id'):
            # A proposal reserves identities before any behavior is saved. Bind
            # the selected member to this session's complete bundle first;
            # looking in records would reject every newly authored behavior.
            proposal = service.get_proposal(selected['proposal_id'], viewer)
            if (proposal['unit_id'] != selected['unit_id']
                    or proposal['capability_hash'] != snapshot['catalog']['hash']
                    or proposal.get('status') != 'pending' or proposal.get('confirmation_allowed') is not True
                    or any(proposal.get(flag) for flag in ('confirmed', 'cancelled', 'superseded', 'expired'))):
                raise ValueError('invalid_selection_proposal')
            members = [row['after'] for row in proposal['behaviors']
                       if row['operation'] != 'remove' and row.get('after')
                       and row['after']['unit_id'] == selected['unit_id']
                       and row['after']['space_id'] == viewer['space_id']
                       and row['after']['capability_hash'] == snapshot['catalog']['hash']
                       and row['after']['desired_status'] == 'enabled'
                       and row['after']['revision'] == row['expected_revision'] + 1
                       and (transition_id is None or transition_id in definition_transition_ids(row['after']['definition']))
                       and (not selected.get('teaching_id') or row['after']['teaching_id'] == selected['teaching_id'])]
            if len(members) != 1:
                raise ValueError('invalid_selection_proposal_member')
            selected['teaching_id'] = members[0]['teaching_id']
        elif selected.get('teaching_id') and not any(
            record['teaching_id'] == selected['teaching_id']
            and record['desired_status'] == 'enabled'
            and record['unit_id'] == selected['unit_id'] and record['space_id'] == viewer['space_id']
            and record['capability_hash'] == snapshot['catalog']['hash']
            and (transition_id is None or transition_id in definition_transition_ids(record['definition']))
            for record in snapshot['records']):
            raise ValueError('invalid_selection_teaching')
        return selected
    except Exception as exc:
        raise HTTPException(status_code=422, detail='invalid_training_selection') from exc


def validate_behavior_input(value, session, *, unit_id, editing=False):
    if value is None:
        return None
    from cloud.agents.common.training import service
    from cloud.agents.common.training.board import validate_draft, saved_run
    try:
        card = service._target(unit_id, session.get('space_id', DEFAULT_SPACE_ID))
        return (validate_draft(value, card, actor=session['actor']) if editing else
                saved_run(value, card, space_id=session.get('space_id', DEFAULT_SPACE_ID))[0])
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, detail=('invalid_behavior_draft: ' if editing else 'invalid_saved_behavior: ') + str(exc)) from exc


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(..., min_length=1, max_length=4000)
    request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    intent_hint: str | None = Field(None, max_length=80)
    device_hint: str | None = Field(None, max_length=120)
    resume_run_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    selection: TrainingSelection | None = None


class StopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,100}$")
    goal_revision: int | None = Field(None, strict=True, gt=0)


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(..., min_length=1, max_length=80)
    params: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,100}$")
    trace_id: str | None = Field(None, max_length=128)
    deadline: float | None = None


class _EventChannel(queue.Queue):
    """A thread-safe producer queue with a cancellable async SSE reader."""

    def __init__(self) -> None:
        super().__init__(maxsize=100)
        self._wake_lock = threading.Lock()
        self._waiter = None

    @staticmethod
    def _wake(waiter) -> None:
        if not waiter.done():
            waiter.set_result(None)

    def put(self, item, block=True, timeout=None) -> None:
        super().put(item, block=block, timeout=timeout)
        with self._wake_lock:
            pending = self._waiter
        if pending is not None:
            loop, waiter = pending
            # An in-flight MQTT callback can outlive its disconnected reader.
            try:
                loop.call_soon_threadsafe(self._wake, waiter)
            except RuntimeError:
                if not loop.is_closed():
                    raise

    async def get_async(self):
        loop = asyncio.get_running_loop()
        while True:
            with self._wake_lock:
                try:
                    return self.get_nowait()
                except queue.Empty:
                    waiter = loop.create_future()
                    self._waiter = (loop, waiter)
            try:
                await waiter
            finally:
                with self._wake_lock:
                    if self._waiter == (loop, waiter):
                        self._waiter = None


class _EventBroker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: dict[str, set[_EventChannel]] = defaultdict(set)
        self._buffers: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=100))
        self._seen: dict[str, set[str]] = defaultdict(set)
        self._sessions: dict[str, dict[str, Any]] = {}

    def subscribe(self, session: dict[str, Any] | str, last_event_id: str = "") -> _EventChannel:
        legacy = isinstance(session, str)
        if isinstance(session, str):
            session = {"session_id": session, "space_id": DEFAULT_SPACE_ID,
                       "actor": "admin", "expires_at": time.time() + 60}
        session_id = session["session_id"]
        channel = _EventChannel()
        with self._lock:
            self._sessions[session_id] = dict(session)
            buffered = [] if legacy else list(self._buffers[session_id])
            if last_event_id:
                marker = next((i for i, item in enumerate(buffered)
                               if item.get("event_id") == last_event_id), -1)
                buffered = buffered[marker + 1:] if marker >= 0 else buffered
            for item in buffered:
                channel.put_nowait(item)
            self._queues[session_id].add(channel)
        return channel

    def unsubscribe(self, session_id: str, channel: _EventChannel) -> None:
        with self._lock:
            channels = self._queues.get(session_id)
            if channels:
                channels.discard(channel)
                if not channels:
                    self._queues.pop(session_id, None)

    def emit(self, session_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            event_id = event.get("event_id")
            if event_id in self._seen[session_id]:
                return
            if event_id:
                if len(self._seen[session_id]) >= 200:
                    self._seen[session_id] = {item.get("event_id") for item in self._buffers[session_id]}
                self._seen[session_id].add(event_id)
            self._buffers[session_id].append(dict(event))
            channels = list(self._queues.get(session_id, ()))
        for channel in channels:
            try:
                channel.put_nowait(event)
            except queue.Full:
                try:
                    channel.get_nowait()
                    channel.put_nowait(event)
                except queue.Empty:
                    pass

    def broadcast(self, event: dict[str, Any]) -> None:
        """Broadcast shared physical-device state to active authenticated SSE clients."""
        with self._lock:
            channels = [channel for group in self._queues.values() for channel in group]
        for channel in channels:
            try:
                channel.put_nowait(dict(event))
            except queue.Full:
                try:
                    channel.get_nowait()
                    channel.put_nowait(dict(event))
                except queue.Empty:
                    pass

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._buffers.pop(session_id, None)
            self._seen.pop(session_id, None)
            self._sessions.pop(session_id, None)

    def emit_space(self, space_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            sessions = [sid for sid, session in self._sessions.items()
                        if session.get("space_id") == space_id and session_is_active(session)]
        for sid in sessions:
            self.emit(sid, event)


_events = _EventBroker()
_cleanup_tasks: dict[str, asyncio.Task] = {}
_ended_sessions: dict[str, float] = {}
_TYPED_UI_EVENTS = frozenset({"agent_progress", "agent_reply", "reply_error", "run_stage", "activity"})


def _sse_event_name(event: dict[str, Any]) -> str:
    """Typed UI events keep their type; stage is a subtype in the payload."""
    event_type = event.get("type")
    if event_type in _TYPED_UI_EVENTS:
        return event_type
    return str(event.get("stage") or event_type or "message")


def publish_agent_event(event_type: str, *, agent_id: str, status: str,
                        session_id: str = "", space_id: str = DEFAULT_SPACE_ID,
                        scope: str = "session", run_id: str = "", trace_id: str = "",
                        parent_run_id: str = "", step_id: str = "", source: str = "device_chat",
                        text: str = "", event_id: str = "", emotion: object = "neutral",
                        **facts: Any) -> dict[str, Any]:
    """Publish trusted facts; models supply text and normalized avatar emotion only."""
    if event_type not in {"agent_reply", "agent_progress", "run_stage", "reply_error"}:
        raise ValueError("invalid_event_type")
    if agent_id not in {"cloud_orchestrator", "esp32_desk_led", "go2"}:
        raise ValueError("invalid_agent_id")
    if scope not in {"session", "space"} or (scope == "session" and not session_id):
        raise ValueError("invalid_event_scope")
    if event_type == "agent_reply" and not text.strip():
        return {}
    from cloud.peers.games.scope import current_game_scope, game_scope_available
    game = current_game_scope()
    if game is not None:
        if event_type in {"agent_reply", "reply_error"} and not game_scope_available():
            return {}
        facts = {**facts, "activity_id": game.activity_id,
                 "game_instance_id": game.invitation_id, "context_scope": "process"}
    from cloud.space.user_goals import get_goal_registry
    goal_revision = facts.get("goal_revision", 0)
    if event_type in {"agent_reply", "reply_error"} and not get_goal_registry().is_current(goal_revision):
        return {}
    stable_key = ":".join((event_type, scope, session_id or space_id, run_id,
                           agent_id, step_id, str(facts.get("reply_kind", "final")),
                           str(facts.get("stage", "")), str(facts.get("sequence", ""))))
    event = {"type": event_type, "event_id": event_id or "evt_" + uuid.uuid5(uuid.NAMESPACE_URL, stable_key).hex,
             "agent_id": agent_id, "status": status, "session_id": session_id or None,
             "space_id": space_id, "scope": scope, "run_id": run_id or None,
             "trace_id": trace_id or None, "parent_run_id": parent_run_id or None,
             "step_id": step_id or None, "source": source,
             "text": text.strip(), "ts": time.time()}
    if goal_revision:
        event["goal_revision"] = goal_revision
    if event_type == "agent_reply":
        from cloud.agents.common.emotions import normalize_emotion
        event["emotion"] = normalize_emotion(emotion)
    from cloud.agents.common.progress_facts import public_process_facts
    process = public_process_facts({**facts, **event, "ts": facts.get("ts", event["ts"])})
    # Explicit passthroughs needed by existing media/control consumers. Every
    # other detail goes through the shared bounded facts projection.
    for key in ("stage", "reply_kind", "activity_id", "question_id", "media_ref", "mode", "target"):
        item = facts.get(key)
        if isinstance(item, str) and len(item) <= 600:
            event[key] = item
    event.update(process)
    history_process = {key: value for key, value in process.items()
                       if key not in {"activity_id", "unit_id", "text"}}
    event.setdefault("source_event_id", event["event_id"])
    if (event_type == "agent_progress" and scope == "space"
            and source == "object_search" and agent_id == "go2"):
        from cloud.space.activity import get_activity_store
        from cloud.go2.router import get_activity_mode_owner
        activity_id = event.get("activity_id")
        activity = get_activity_store().current(space_id)
        # Bind to the originating execution context, never to whichever
        # activity happens to be current when a delayed search update arrives.
        if (activity_id and activity and activity.get("activity_id") == activity_id
                and get_activity_mode_owner() == activity_id):
            get_activity_store().record_event(activity_id, "search_progress", unit_id=agent_id,
                text=event["text"], **{**history_process, "status": status,
                    "task_id": facts.get("task_id") or run_id, "stage": facts.get("stage"),
                    "media_ref": facts.get("media_ref"), "source": source,
                    "source_event_id": event["event_id"]})
    if scope == "space" and source == "autonomous" and agent_id in {"go2", "esp32_desk_led"}:
        from cloud.space.activity import get_activity_store
        activity = get_activity_store().current(space_id)
        activity_id = activity.get("activity_id") if activity else None
        if activity_id:
            if agent_id == "go2":
                from cloud.go2.router import get_activity_mode_owner
            else:
                from cloud.esp32.router import get_activity_mode_owner
            if (get_activity_mode_owner() == activity_id
                    and (not facts.get("activity_id") or facts["activity_id"] == activity_id)):
                event["activity_id"] = activity_id
                if event_type == "agent_reply":
                    get_activity_store().record_event(activity_id, "message", unit_id=agent_id,
                        text=event["text"], **{**history_process, "status": status,
                            "emotion": event["emotion"], "media_ref": facts.get("media_ref"),
                            "source_event_id": event["event_id"]})
                elif (event_type == "agent_progress"
                      and facts.get("stage") in {"planned", "decision", "executing", "dispatching", "observed"}
                      and process.get("tool")):
                    stage = facts["stage"]
                    kind = ("action" if stage in {"planned", "decision"} else
                            "action_progress" if stage in {"executing", "dispatching"} else
                            "action_result" if status in {"ok", "accepted", "error", "blocked", "cancelled",
                                                           "timeout", "rejected", "unknown"}
                            else "action_progress")
                    from cloud.esp32.physical_tasks import stable_task_id
                    physical_task = (stable_task_id(agent_id, run_id, step_id)
                                     if agent_id == "esp32_desk_led" and run_id and step_id
                                     else facts.get("task_id") or step_id or run_id)
                    get_activity_store().record_event(activity_id, kind, unit_id=agent_id,
                        text=event["text"], **{**history_process, "status": status,
                            "action": process["tool"], "task_id": physical_task,
                            "stage": stage, "media_ref": facts.get("media_ref"),
                            "decision_observation": facts.get("decision_observation"),
                            "source_event_id": event["event_id"]})
    if scope == "space":
        _events.emit_space(space_id, event)
    else:
        _events.emit(session_id, event)
    return event


def schedule_session_cleanup(session: dict[str, Any]) -> None:
    """Ensure stateless-cookie sessions still get server-side TTL cleanup.

    This watcher matters when a browser disappears without closing its SSE
    connection cleanly: Go2 tasks and short-term context must not outlive the
    signed session merely because no later HTTP request arrives.
    """
    session_id = str(session["session_id"])
    previous = _cleanup_tasks.get(session_id)
    if previous is not None and not previous.done():
        return

    async def watch() -> None:
        try:
            while session_is_active(session):
                remaining = float(session.get("expires_at", 0)) - time.time()
                await asyncio.sleep(max(0.1, min(15.0, remaining)))
            await end_session(session, reason="expired_or_revoked")
        except asyncio.CancelledError:
            return
        finally:
            if _cleanup_tasks.get(session_id) is asyncio.current_task():
                _cleanup_tasks.pop(session_id, None)

    _cleanup_tasks[session_id] = asyncio.create_task(
        watch(), name=f"session-cleanup-{session_id}"
    )


def _cancel_cleanup_task(session_id: str) -> None:
    task = _cleanup_tasks.pop(session_id, None)
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()


def broadcast_device_status(unit_id: str) -> bool:
    """Publish only current configured unit facts, never the MQTT service flag."""
    configured = set(get_space_registry().get_space()["device_ids"])
    cards = get_registry().get_all_cards()
    members = [card for uid, card in cards.items()
               if card_device_id(card) in configured and unit_id in (uid, card_device_id(card))]
    if not members and unit_id in configured:
        members = [{"unit_id": unit_id, "online": False}]
    for member in members:
        _events.broadcast({"type": "device", "unit_id": member["unit_id"],
                           "event_id": "evt_" + uuid.uuid4().hex, "online": member["online"]})
    return bool(members)


def handle_mqtt_message(topic: str, raw: bytes | str) -> bool:
    """Bridge private feedback and current-space device events to SSE."""
    parts = topic.split("/")
    try:
        payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError):
        payload = raw.decode(errors="replace") if isinstance(raw, bytes) else raw

    if len(parts) == 3 and parts[:2] == ["ssm", "feedback"]:
        session_id = parts[2]
        if not isinstance(payload, dict):
            return True
        if payload.get("type") in {"agent_reply", "agent_progress", "run_stage", "reply_error"}:
            kind = payload["type"]
            from cloud.agents.common.progress_facts import public_process_facts
            trusted = public_process_facts(payload)
            agent_id = payload.get("agent_id")
            source = "orchestrator"
            if agent_id != "cloud_orchestrator":
                # Delegated role replies are published by the authenticated
                # orchestrator feedback producer. Limit attribution to known,
                # discovered members; this payload cannot assign scope.
                if (agent_id not in {"go2", "esp32_desk_led"}
                        or payload.get("source") != "delegated_skill"
                        or kind not in {"agent_reply", "reply_error"}):
                    return True
                card = get_registry().get_card(agent_id)
                configured = set(get_space_registry().get_space()["device_ids"])
                if (not card or not ({agent_id, card_device_id(card)} & configured)):
                    return True
                source = "delegated_skill"
            # Scope/actor come from this authenticated bus entry, never the
            # model-supplied payload. Preserve source identity and timestamp.
            fields = {key: value for key, value in trusted.items()
                      if key not in {"agent_id", "status", "source", "text", "emotion",
                                     "scope", "session_id", "space_id", "type"}}
            publish_agent_event(kind, session_id=session_id, scope="session",
                agent_id=agent_id, status=payload.get("status") or "unknown",
                source=source, text=str(payload.get("text") or "")[:4000],
                emotion=payload.get("emotion"), **fields)
            return True
        payload["session_id"] = session_id
        payload.setdefault("event_id", "evt_" + uuid.uuid4().hex)
        _events.emit(session_id, payload)
        return True

    if len(parts) == 4 and parts[:2] == ["ssm", "agents"]:
        unit_id, message_type = parts[2], parts[3]
        if message_type == "status":
            return broadcast_device_status(unit_id)
        configured = set(get_space_registry().get_space()["device_ids"])
        registry = get_registry()
        card = registry.get_card(unit_id)
        device_id = card_device_id(card or {"unit_id": unit_id})
        if device_id not in configured and unit_id not in configured:
            return False
        event: dict[str, Any] = {
            "type": "device", "unit_id": unit_id,
            "event_id": "evt_" + uuid.uuid4().hex,
        }
        if message_type in {"card", "manifest"}:
            from cloud.api.devices import _card_response
            event["card"] = _card_response(card) if card else None
            event["online"] = bool(card and card.get("online"))
        elif message_type == "state":
            if card:
                from cloud.esp32.presentation import project_card
                event.update(state=project_card(card).get("state", {}), online=card["online"])
            else:
                event["state"] = payload if isinstance(payload, dict) else {"value": payload}
        elif message_type == "event":
            event["event"] = payload if isinstance(payload, dict) else {"value": payload}
        else:
            return False
        _events.broadcast(event)
        return True
    return False


@router.post("/api/intents", status_code=status.HTTP_202_ACCEPTED)
async def create_intent(
    req: IntentRequest,
    session: dict[str, Any] = Depends(require_csrf),
):
    selection = validate_training_selection(req.selection, session)
    event_id = req.request_id or "evt_" + uuid.uuid4().hex
    trace_id = "tr_" + uuid.uuid4().hex
    resume_run_id = req.resume_run_id
    graph_run = None
    if resume_run_id:
        from cloud.agents.common.views import load_run
        graph_run = load_run(resume_run_id, session["session_id"], "cloud_orchestrator")
        if graph_run is not None and graph_run.trace_id:
            trace_id = graph_run.trace_id
        if graph_run is None:
            raise HTTPException(status_code=404, detail="run not found")
        if graph_run.status != "needs_clarification":
            raise HTTPException(status_code=409, detail="run_not_resumable")
    session = await begin_user_goal(session, resume_run_id or event_id, resume_run=graph_run)
    from cloud.space.user_goals import GoalSuperseded, get_goal_registry
    from cloud.agents.steward.state import intent_deadline
    deadline = min(graph_run.deadline, session["expires_at"]) if graph_run else intent_deadline(session["expires_at"])
    if deadline <= time.time():
        raise HTTPException(409, detail="run_expired")
    intent = {"event_id": event_id, "trace_id": trace_id, "run_id": resume_run_id or event_id,
              "deadline": deadline, "goal_revision": session["goal_revision"]}
    try:
        get_goal_registry().bind_request(session["session_id"], event_id, session["goal_revision"],
                                         intent=intent)
    except GoalSuperseded as exc:
        raise HTTPException(409, detail="user_goal_superseded") from exc
    except ValueError as exc:
        raise HTTPException(409, detail="intent_already_submitted") from exc
    from cloud.api.activity import user_intervention
    user_revision = await user_intervention(event_id)
    payload: dict[str, Any] = {
        "text": req.text,
        "deadline": deadline,
        "context": _context(session),
        "event_id": event_id,
        "trace_id": trace_id,
        "user_revision": user_revision,
        "goal_revision": session["goal_revision"],
    }
    if selection:
        payload["selection"] = selection
    if req.intent_hint:
        payload["intent_hint"] = req.intent_hint
    if req.device_hint:
        payload["device_hint"] = req.device_hint
    if resume_run_id:
        payload["resume_run_id"] = resume_run_id
    emit_agent_event("task.received", trace_id=trace_id,
                     session_id=session["session_id"], agent_id="orchestrator",
                     origin_kind="user_delegated", input=req.text,
                     entry="/api/intents", event_id=event_id)
    _mqtt_publish_signed(f"ssm/intent/{session['session_id']}", payload)
    return {**intent, "accepted": True, "server_time": time.time(),
            "session_id": session["session_id"], "user_revision": user_revision}


@router.get("/api/intents/{request_id}")
def get_intent(request_id: str, response: Response, session: dict = Depends(require_session)):
    """Read a single submission. Never resume a Graph or dispatch a second task."""
    from cloud.space.user_goals import get_goal_registry
    registry = get_goal_registry()
    response.headers["Cache-Control"] = "no-store"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
        raise HTTPException(400, detail="invalid request_id")
    intent = registry.intent(session["session_id"], request_id)
    if not intent:
        raise HTTPException(404, detail="intent_not_found")
    now = time.time()
    if not registry.is_current(intent["goal_revision"]):
        return {"result": "superseded", "event_id": request_id}
    reply = intent.get("reply")
    if reply and reply["status"] == "needs_clarification" and now >= intent["deadline"]:
        return {"result": "expired", "event_id": request_id}
    return {**intent, "server_time": now,
            "result": "finished" if reply else "unknown" if now >= intent["deadline"] else "pending"}


_stop_tasks: dict[tuple[str, int], asyncio.Task] = {}


@router.post("/api/intents/stop")
async def stop_intent(req: StopRequest, session: dict[str, Any] = Depends(require_csrf)):
    from cloud.space.user_goals import get_goal_registry
    if not req.request_id and req.goal_revision is None:
        raise HTTPException(422, detail="request_id or goal_revision required")
    registry = get_goal_registry()
    receipt = registry.stop(session["session_id"], req.request_id or "", req.goal_revision)
    revision = receipt.get("stop_revision")
    if revision is None:
        return receipt
    key = (session["session_id"], revision)
    task = _stop_tasks.get(key)
    if task is None and not receipt.get("duplicate"):
        async def cleanup():
            from cloud.api.activity import user_intervention
            from cloud.api.stop_devices import stop_goal_devices
            from cloud.space.execution import ExecutionContext
            context = ExecutionContext(session["session_id"], session["actor"],
                session["actor"] == "admin", DEFAULT_SPACE_ID, "user_delegated",
                int(session["expires_at"]), goal_revision=revision)
            try:
                # A delayed stop must not tear down a newer activity or goal.
                registry.check(revision)
                activity_error = False
                try:
                    await user_intervention(goal_revision=revision)
                except Exception:
                    logger.exception("Goal activity cleanup failed")
                    activity_error = True
                result = await stop_goal_devices(context, receipt["goal_revision"])
                if activity_error:
                    result = {**result, "physical_stop": "unknown", "error": "activity_stop_unconfirmed"}
            except asyncio.CancelledError:
                result = {"physical_stop": "unknown", "error": "stop_superseded"}
            except Exception:
                logger.exception("Goal stop cleanup failed")
                result = {"physical_stop": "unknown", "error": "stop_unconfirmed"}
            registry.finish_stop(session["session_id"], receipt, result)
            return {**receipt, **result}
        task = asyncio.create_task(cleanup())
        _stop_tasks[key] = task
        task.add_done_callback(lambda done: _stop_tasks.pop(key, None))
    return await asyncio.shield(task) if task is not None else receipt


def _configured_card(unit_id: str) -> dict[str, Any] | None:
    configured = set(get_space_registry().get_space()["device_ids"])
    card = get_registry().get_card(unit_id)
    if card and card_device_id(card) in configured:
        return card
    return None


def _require_online_unit(unit_id: str) -> dict:
    card = _configured_card(unit_id)
    if card is None:
        raise HTTPException(status_code=404, detail="unit is not available in the current space")
    if card.get("online") is not True:
        raise HTTPException(status_code=409, detail="device_offline")
    return card


def _dispatch_mqtt_task(
    unit_id: str, action: str, params: dict[str, Any], session: dict[str, Any],
    *, source: str | None = None, task_id: str | None = None,
) -> str:
    ensure_instant_action(action.upper())
    card = _configured_card(unit_id)
    if card is None:
        raise HTTPException(status_code=404, detail="unit is not available in the current space")
    if not card.get("online", False):
        raise HTTPException(status_code=503, detail="unit is offline")
    if unit_id == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
        from cloud.esp32.tool_registry import (
            valid_lamp_params, fsm_allows,
        )
        from cloud.api.main import _esp32_state
        current = (_esp32_state.actuator_snapshot().get(unit_id, {}).get("state") or {})
        current_ism = str(current.get("ism") or (card.get("state") or {}).get("ism") or "")
        if not valid_lamp_params(action, params, card=card):
            raise HTTPException(status_code=400, detail="invalid lamp action parameters")
        if not fsm_allows(card, current_ism, action, params):
            raise HTTPException(status_code=409, detail="lamp action is unavailable in the current FSM state")
    if (card.get("transport") or {}).get("kind") != "mqtt":
        raise HTTPException(status_code=400, detail="unsupported device transport")
    allowed = {
        str((skill.get("invoke") or {}).get("action") or "")
        for skill in card.get("skills", [])
    }
    from cloud.cards.state_machine import transitions
    allowed.update(str(edge.get("action") or "") for edge in transitions(card.get("state_machine") or {}))
    if allowed and action not in allowed:
        raise HTTPException(status_code=403, detail="action is not declared by this unit")
    task_id = task_id or "task_" + uuid.uuid4().hex
    if not re.fullmatch(r"task_[A-Fa-f0-9]{32}", task_id):
        raise ValueError("invalid_physical_task_id")
    # execute_physical owns the durable reservation for every entry point.
    payload = {
        "task_id": task_id,
        "session_id": session["session_id"],
        "action": action,
        "params": params,
        "actor": session["actor"],
        "persist": session.get("persist", session["actor"] == "admin"),
        "space_id": DEFAULT_SPACE_ID,
        "ts": int(time.time()),
    }
    correlation = current_event_context()
    payload.update({key: correlation[key] for key in ("trace_id", "run_id") if key in correlation})
    if source:
        payload["source"] = source
    emit_agent_event("device.command", task_id=task_id, target_unit_id=unit_id,
                     action=action, params=params, transport="mqtt",
                     status="pending_publish")
    if unit_id == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
        # Mark before publish: the MQTT callback can receive a result before
        # publish returns. A failed/uncertain send is not physical completion.
        _esp32_state.mark_task_pending(task_id)
    _mqtt_publish(f"ssm/task/{unit_id}/{task_id}", payload)
    return task_id


def _valid_lamp_params(action: str, params: Any) -> bool:
    from cloud.esp32.tool_registry import valid_lamp_params
    return valid_lamp_params(action, params)


def _run_lamp_chat(agent, unit_id: str, message: str, session: dict[str, Any],
                   run_id: str | None = None, resume: bool = False, selection=None) -> dict[str, Any]:
    """Adapt an authenticated device-page session to the lamp Planner → Executor."""
    from cloud.space.execution import ExecutionContext

    context = ExecutionContext(
        session["session_id"], session["actor"], session["actor"] == "admin",
        DEFAULT_SPACE_ID, "user_delegated", int(session["expires_at"]),
        goal_revision=session.get("goal_revision", 0),
        behavior_draft=session.get('_behavior_draft'),
    )
    if session.get('_manual_behavior_input'):
        from cloud.agents.common.training.board import prepare_saved
        from dataclasses import replace
        context = replace(context, manual_behavior=prepare_saved(
            session['_manual_behavior_input'], _configured_card(unit_id), context, request_id=run_id))
    def dispatch(uid, action, params, _context, source, *, task_id=None):
        return _dispatch_mqtt_task(uid, action, params, session, source=source,
                                   task_id=task_id)

    return agent.run_user_loop(message, unit_id, context, dispatch,
                         run_id=run_id, resume=resume, selection=selection)


async def execute_lamp_chat(unit_id: str, message: str, session: dict[str, Any],
                            *, run_id: str | None = None, resume: bool = False, selection=None,
                            behavior_draft=None) -> dict[str, Any]:
    """理解灯的对话，并在即时命令时等待 ESP32 的执行结果。"""
    if not message.strip():
        raise HTTPException(status_code=400, detail="chat requires message")
    if run_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise HTTPException(status_code=400, detail="invalid run_id")
    selection = validate_training_selection(selection, session, unit_id=unit_id)
    if behavior_draft is not None:
        session = {**session, '_behavior_draft': validate_behavior_input(
            behavior_draft, session, unit_id=unit_id, editing=True)}
    card = _require_online_unit(unit_id)
    if unit_id != os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
        raise HTTPException(status_code=404, detail="unit is not available in the current space")
    from cloud.esp32.service import get_agent

    agent = get_agent()
    if agent is None:
        raise HTTPException(status_code=503, detail="ESP32 agent is unavailable")
    run_id = run_id or "lamp_" + uuid.uuid4().hex
    previous = None
    if resume:
        from cloud.agents.common.views import load_run
        previous = load_run(run_id, session["session_id"], unit_id)
        if previous is None:
            raise HTTPException(status_code=404, detail="run not found")
    if session.get('_manual_behavior_input', {}).get('resume_graph_run_id'):
        from cloud.agents.common.training.board import saved_continuation
        from types import SimpleNamespace
        try:
            state = saved_continuation(session['_manual_behavior_input'], card, session)
            previous = SimpleNamespace(goal_revision=state['context']['goal_revision'])
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
    session = await begin_user_goal(session, run_id, resume_run=previous)
    device_chat_logger.info(
        "[DeviceChat/User] unit=%s session=%s text=%s",
        unit_id, session["session_id"], json.dumps(message, ensure_ascii=False),
    )
    try:
        result = await run_in_threadpool(_run_lamp_chat, agent, unit_id, message, session, run_id, resume, selection)
    except Exception:
        device_chat_logger.exception(
            "[DeviceChat/Error] unit=%s session=%s", unit_id, session["session_id"],
        )
        raise
    device_chat_logger.info(
        "[DeviceChat/Reply] unit=%s session=%s result=%s text=%s task=%s",
        unit_id, session["session_id"], result.get("result", "ok"),
        json.dumps(result.get("reply", ""), ensure_ascii=False),
        result.get("task_id") or result.get("request_id") or "-",
    )
    return {**result, "goal_revision": session["goal_revision"]}


async def _dispatch_go2(action: str, params: dict[str, Any], session: dict[str, Any],
                        *, request_id: str | None = None, trace_id: str | None = None,
                        deadline: float | None = None) -> Any:
    correlation = {key: value for key, value in {"request_id": request_id,
                   "trace_id": trace_id, "deadline": deadline}.items() if value is not None}
    from cloud.go2.state import LIFE_ACTIONS
    normalized = action.lower()
    admin_routes = {
        "tag_location": ("/api/go2/navigation/locations", "POST", {"name": str(params.get("name") or "").strip()}),
        "set_home": ("/api/go2/navigation/home", "PUT", {}),
    }
    if normalized in admin_routes:
        if session["actor"] != "admin":
            raise HTTPException(status_code=403, detail="administrator permission required")
        path, method, body = admin_routes[normalized]
        if normalized == "tag_location" and not body["name"]:
            raise HTTPException(status_code=400, detail="tag_location requires name")
        if normalized == "set_personality" and not body["prompt"]:
            raise HTTPException(status_code=400, detail="set_personality requires prompt")
        return await _internal_request(path, method, session, body)
    if normalized == "delete_location":
        if session["actor"] != "admin":
            raise HTTPException(status_code=403, detail="administrator permission required")
        key = "name"
        value = str(params.get(key) or "").strip()
        if not value:
            raise HTTPException(status_code=400, detail=f"{normalized} requires {key}")
        encoded = urllib.parse.quote(value, safe="")
        return await _internal_request(f"/api/go2/navigation/locations/{encoded}", "DELETE", session)
    if normalized in {"life", *LIFE_ACTIONS}:
        operation = params.get("action") if normalized == "life" else normalized
        if not isinstance(operation, str) or operation not in LIFE_ACTIONS:
            raise HTTPException(status_code=400, detail="unsupported Go2 life action")
        allowed = {"action"} if normalized == "life" else set()
        if set(params) - allowed:
            raise HTTPException(status_code=400, detail="unsupported Go2 life parameters")
        if operation == "start_explore" and session["actor"] != "admin":
            raise HTTPException(status_code=403, detail="only an administrator may start exploration")
        ensure_go2_action("LIFE")
        session = await begin_user_goal(session, request_id or "life_" + uuid.uuid4().hex)
        return await _internal_request("/api/go2/life", "POST", session, {"action": operation, **({"request_id": request_id} if request_id else {})})
    if normalized == "velocity":
        ensure_go2_action("VELOCITY")
        from cloud.space.user_goals import get_goal_registry
        controller = params.get("controller_id")
        sequence = params.get("sequence")
        if (not isinstance(controller, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", controller)
                or type(sequence) is not int or sequence < 1):
            raise HTTPException(status_code=400, detail="velocity requires controller_id and sequence")
        now = time.time()
        for key, (_, expires_at) in tuple(_velocity_goal_scopes.items()):
            if expires_at <= now:
                _velocity_goal_scopes.pop(key, None)
        key = (session["session_id"], controller)
        scope = _velocity_goal_scopes.get(key)
        if scope is None:
            if not any(params.get(axis, 0) for axis in ("vx", "vy", "vyaw")):
                if len(_velocity_goal_scopes) >= 4096:
                    raise HTTPException(status_code=429, detail="too many controllers")
                # A stop may overtake its first movement request. Retire the
                # identity without admitting a goal so that late frame is inert.
                _velocity_goal_scopes[key] = (0, float(session["expires_at"]))
                return {"result": "accepted", "ignored": True, "reason": "unknown_controller_stop"}
            if sequence > 1:
                raise HTTPException(status_code=409, detail="controller_not_current")
            if len(_velocity_goal_scopes) >= 4096:
                raise HTTPException(status_code=429, detail="too many controllers")
            session = await begin_user_goal(session, "velocity:" + controller, prepare=False)
            scope = (session["goal_revision"], float(session["expires_at"]))
            _velocity_goal_scopes[key] = scope
        revision = scope[0]
        if revision == 0:
            return {"result": "accepted", "ignored": True, "reason": "velocity_controller_closed"}
        if not get_goal_registry().is_current(revision):
            raise HTTPException(status_code=409, detail="user_goal_superseded")
        _velocity_goal_scopes[key] = (revision, float(session["expires_at"]))
        session = {**session, "goal_revision": revision}
        return await _internal_request("/api/go2/velocity", "POST", session, params)
    if normalized == "connect":
        return await _internal_request("/api/go2/connection", "POST", session, {})
    if normalized == "disconnect":
        if session["actor"] != "admin":
            raise HTTPException(status_code=403, detail="only an administrator may disconnect Go2")
        return await _internal_request("/api/go2/connection", "DELETE", session)
    if normalized == "set_mode":
        if session["actor"] != "admin":
            raise HTTPException(status_code=403, detail="only an administrator may change autonomy mode")
        if params.get("axis") != "autonomy" or params.get("value") not in ("manual", "free_explore"):
            raise HTTPException(status_code=400, detail="set_mode requires axis=autonomy and value=manual|free_explore")
        session = await begin_user_goal(session, request_id or "mode_" + uuid.uuid4().hex)
        return await _internal_request("/api/go2/autonomy", "PUT", session, {"mode": params["value"]})
    if normalized in {"chat", "run_behavior"}:
        from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
        behavior = (validate_behavior_input(params, session, unit_id='go2')
                    if normalized == 'run_behavior' else None)
        draft = validate_behavior_input(params.get('behavior_draft'), session, unit_id='go2', editing=True)
        message = ('执行已保存行为：' + behavior['teaching_id'] if behavior
                   else str(params.get("message") or ""))
        if not message.strip():
            raise HTTPException(status_code=400, detail="chat requires message")
        task_id = str(request_id or params.get("task_id") or ("go2_" + uuid.uuid4().hex))
        if len(task_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
            raise HTTPException(status_code=400, detail="invalid task_id")
        card = _require_online_unit("go2")
        previous = None
        if behavior and behavior.get('resume_graph_run_id'):
            from cloud.agents.common.training.board import saved_continuation
            from types import SimpleNamespace
            try:
                state = saved_continuation(behavior, card, session)
                previous = SimpleNamespace(goal_revision=state['context']['goal_revision'])
            except ValueError as exc:
                raise HTTPException(409, detail=str(exc)) from exc
        session = await begin_user_goal(session, task_id, resume_run=previous)
        result = await _internal_request("/api/go2/chat", "POST", session, {
            "message": message, "task_id": task_id,
            "selection": validate_training_selection(params.get("selection"), session, unit_id="go2"),
            'manual_behavior': behavior, 'behavior_draft': draft,
            "deadline": min(float(session["expires_at"]), deadline or time.time() + SEARCH_SERVER_TIMEOUT_S,
                            time.time() + SEARCH_SERVER_TIMEOUT_S),
        })
        return {**result, "goal_revision": session["goal_revision"]}

    canonical = action.upper() if action.upper() in {"SPORT", "NAVIGATE", "RECOGNIZE_PERSON"} else action
    ensure_go2_action(canonical)
    if canonical != "NAVIGATE":
        session = await begin_user_goal(session, request_id or "cmd_" + uuid.uuid4().hex)
    if canonical == "SPORT":
        return await _internal_request("/api/go2/commands", "POST", session, {"cmd": params.get("cmd", ""), "params": params.get("params", {}),
                                       **({"prepare_standing": params["prepare_standing"]} if "prepare_standing" in params else {}), **correlation})
    if canonical == "NAVIGATE":
        from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
        from cloud.go2.tools.executor import validate_params
        from cloud.go2.tools.registry import get_tool_spec
        from cloud.go2.navigation.contract import validate_navigation_goal
        navigation = dict(params)
        expected_map = navigation.pop('expected_localization_session_id', None)
        if "localization_session_id" in navigation:
            raise HTTPException(status_code=400, detail="localization_session_id is read-only")
        if navigation.get("target_type") == "coordinate":
            from cloud.go2.connection import go2
            if not isinstance(expected_map, str) or not expected_map or len(expected_map) > 128:
                raise HTTPException(status_code=400, detail="coordinate navigation requires expected_localization_session_id")
            current_map = go2.state_snapshot().get("localization_session_id")
            if current_map != expected_map:
                raise HTTPException(status_code=409, detail="localization_session_changed")
            navigation["localization_session_id"] = current_map
        elif expected_map is not None:
            raise HTTPException(status_code=400, detail="map expectation is only valid for coordinate navigation")
        try:
            validate_navigation_goal(navigation, require_localization_session=True)
            validate_params(get_tool_spec("go2_navigate").params_schema, navigation)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        task_id = str(request_id or "go2_" + uuid.uuid4().hex)
        session = await begin_user_goal(session, task_id)
        result = await _internal_request("/api/go2/chat", "POST", session, {
            "message": "按指定目标导航，只有真实到达并停稳后才能报告完成：" + json.dumps(navigation, ensure_ascii=False),
            "skill_id": "go2_navigate",
            "params": navigation,
            "task_id": task_id,
            "deadline": min(float(session["expires_at"]), deadline or time.time() + SEARCH_SERVER_TIMEOUT_S,
                            time.time() + SEARCH_SERVER_TIMEOUT_S),
        })
        return {**result, "goal_revision": session["goal_revision"]}
    if canonical == "RECOGNIZE_PERSON":
        return await _internal_request("/api/go2/identity/recognize", "POST", session, {})
    return await _internal_request("/api/go2/commands", "POST", session, {"action": action, "params": params, **correlation})


@router.post("/api/commands/{unit_id}")
async def create_command(
    unit_id: str,
    req: CommandRequest,
    response: Response,
    session: dict[str, Any] = Depends(require_csrf),
):
    if "/" in unit_id or not unit_id.strip():
        raise HTTPException(status_code=400, detail="invalid unit id")
    async def take_over():
        from cloud.api.activity import user_intervention
        await user_intervention()
        from cloud.peers.gateway import cancel_pending
        cancel_pending(origin_kind="agent_autonomous", reason="user_takeover")
    if unit_id == "go2":
        try:
            result = await _dispatch_go2(req.action, req.params, session,
                                         **{key: value for key, value in {
                                             "request_id": req.request_id, "trace_id": req.trace_id,
                                             "deadline": req.deadline}.items() if value is not None})
        except HTTPException as exc:
            if exc.status_code in {400, 403, 409}:
                audit_event("command_rejected", session, unit_id=unit_id, action=req.action, status=exc.status_code)
            raise
        if req.action.lower() in {
            "tag_location", "delete_location", "set_home", "set_personality",
        }:
            audit_event("go2_asset_updated", session, action=req.action)
        if isinstance(result, dict) and result.get("result") == "executing":
            response.status_code = status.HTTP_202_ACCEPTED
        return {"ok": True, "result": result,
                **({"goal_revision": result["goal_revision"]} if isinstance(result, dict) and "goal_revision" in result else {})}

    if req.action.lower() == "set_mode":
        if unit_id != os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led") or _configured_card(unit_id) is None:
            raise HTTPException(status_code=404, detail="lamp agent is not available for this unit")
        if session["actor"] != "admin":
            audit_event("command_rejected", session, unit_id=unit_id, action=req.action, status=403)
            raise HTTPException(status_code=403, detail="only an administrator may change autonomy mode")
        if req.params.get("axis") != "autonomy" or not req.params.get("value"):
            raise HTTPException(status_code=400, detail="set_mode requires axis=autonomy and value")
        from cloud.esp32.service import get_agent

        agent = get_agent()
        if agent is None:
            raise HTTPException(status_code=503, detail="ESP32 agent is unavailable")
        if str(req.params["value"]) not in {"manual", "reactive"}:
            raise HTTPException(status_code=400, detail="invalid lamp autonomy mode")
        # Changing autonomous lighting is configuration, not a new physical
        # goal or a takeover of an already confirmed response.
        try:
            agent.set_autonomy_mode(str(req.params["value"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "result": {"result": "ok", "mode": agent.get_autonomy_mode()}}

    if req.action.lower() in {"chat", "run_behavior"}:
        manual = req.action.lower() == 'run_behavior'
        behavior = validate_behavior_input(req.params, session, unit_id=unit_id) if manual else None
        if manual:
            session = {**session, '_manual_behavior_input': behavior}
        message = '执行已保存行为：' + behavior['teaching_id'] if manual else str(req.params.get("message") or "")
        result = await execute_lamp_chat(unit_id, message, session,
                                         run_id=req.request_id if manual else req.params.get("run_id"),
                                         resume=req.params.get("resume") is True,
                                         selection=req.params.get("selection"),
                                         behavior_draft=req.params.get('behavior_draft'))
        return {"ok": True, "result": result,
                **({"goal_revision": result["goal_revision"]} if "goal_revision" in result else {})}

    from cloud.api.main import _esp32_state
    from cloud.esp32.tool_executor import execute_physical
    from cloud.esp32.physical_tasks import stable_task_id
    from cloud.space.execution import ExecutionContext
    card = _configured_card(unit_id)
    if card is None:
        raise HTTPException(status_code=404, detail="unit is not available in the current space")
    session = await begin_user_goal(session, req.request_id or "lamp_" + uuid.uuid4().hex)
    context = ExecutionContext(session["session_id"], session["actor"],
                               session["actor"] == "admin", DEFAULT_SPACE_ID,
                               "user_delegated", session["expires_at"],
                               goal_revision=session.get("goal_revision", 0), direct_control=True)
    loop = asyncio.get_running_loop()
    def dispatch(uid, action, params, _context, source, *, task_id):
        # execute_physical has validated and reserved this first dispatch.
        # The worker yields to the API loop for activity cancellation; a retry
        # returns its record before entering this callback.
        asyncio.run_coroutine_threadsafe(take_over(), loop).result()
        if _context.expires_at <= time.time():
            raise ValueError("expired_context")
        return _dispatch_mqtt_task(uid, action, params, session, source=source, task_id=task_id)
    task_id = (stable_task_id(unit_id, session["session_id"], req.request_id)
               if req.request_id else None)
    result = await run_in_threadpool(
        execute_physical, state=_esp32_state, unit_id=unit_id, action=req.action,
        params=req.params, context=context, dispatch=dispatch, wait=False,
        source="device_page", task_id=task_id, card=card)
    if result.get("result") in {"blocked", "rejected", "error"}:
        raise HTTPException(status_code=409 if result["result"] == "blocked" else 400, detail=result)
    response.status_code = (status.HTTP_202_ACCEPTED if result["result"] in {"accepted", "executing", "unknown"}
                            else status.HTTP_200_OK)
    return {"accepted": result["result"] == "accepted", "status": "dispatched" if result["result"] == "accepted" else result["result"],
            "task_id": result.get("task_id"), "result": result["result"]}



@router.get("/api/commands/{unit_id}/runs/{run_id}")
async def get_lamp_chat_run(unit_id: str, run_id: str,
                            session: dict[str, Any] = Depends(require_session)):
    if unit_id != os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
        raise HTTPException(status_code=404, detail="lamp run not found")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise HTTPException(status_code=400, detail="invalid run_id")
    from cloud.agents.common.views import load_run
    run = load_run(run_id, session["session_id"], "esp32_desk_led")
    if run is None:
        raise HTTPException(status_code=404, detail="lamp run not found")
    if run.status == "cancelled":
        return {"run_id": run.run_id, "result": "cancelled", "reply": "",
                "question": None, "steps": run.steps, "goal_revision": run.goal_revision}
    if not run.reply_ready:
        return {"run_id": run.run_id, "trace_id": run.trace_id or run.run_id,
                "deadline": run.deadline, "server_time": time.time(), "result": "executing", "reply": "", "question": None,
                "steps": run.steps, "goal_revision": run.goal_revision}
    event_id = run.reply_event_id or None
    if event_id is None:
        from cloud.agents.lamp.graph import stable_reply_event_id
        event_id = stable_reply_event_id(run, run.status)
    return {"run_id": run.run_id, "trace_id": run.trace_id or run.run_id,
            "result": run.status, "reply": run.response,
            "emotion": run.emotion,
            "event_id": event_id,
            "question": run.question or None, "steps": run.steps, "goal_revision": run.goal_revision}

@router.get("/api/commands/go2/requests/{request_id}")
async def get_go2_direct_command(request_id: str, session: dict[str, Any] = Depends(require_session)):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request_id):
        raise HTTPException(status_code=400, detail="invalid request_id")
    return await _internal_request(f"/api/go2/commands/{request_id}", "GET", session)


@router.get("/api/commands/go2/tasks/{task_id}")
async def get_go2_command_task(task_id: str, session: dict[str, Any] = Depends(require_session)):
    if len(task_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise HTTPException(status_code=400, detail="invalid task_id")
    result = await _internal_request(f"/api/go2/tasks/{task_id}", "GET", session)
    if isinstance(result, dict) and result.get("result") == "executing" and result.get("deadline"):
        return {**result, "server_time": time.time()}
    return result


@router.post("/api/commands/go2/tasks/{task_id}/resume")
async def resume_go2_command_task(task_id: str, req: CommandRequest,
                                  session: dict[str, Any] = Depends(require_csrf)):
    if len(task_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise HTTPException(status_code=400, detail="invalid task_id")
    message = str(req.params.get("message") or "")
    if req.action.lower() != "chat" or not message.strip():
        raise HTTPException(status_code=400, detail="chat requires message")
    from cloud.agents.common.views import load_run
    previous = load_run(task_id, session["session_id"], "go2")
    if previous is None:
        raise HTTPException(status_code=404, detail="run not found")
    _require_online_unit("go2")
    session = await begin_user_goal(session, task_id, resume_run=previous)
    from cloud.api.activity import user_intervention
    await user_intervention()
    result = await _internal_request(f"/api/go2/tasks/{task_id}/resume", "POST", session,
                                   {"message": message,
                                    "selection": validate_training_selection(req.params.get("selection"), session, unit_id="go2"),
                                    'behavior_draft': validate_behavior_input(req.params.get('behavior_draft'),
                                        session, unit_id='go2', editing=True)})
    return {**result, "goal_revision": session["goal_revision"]}


@router.get("/api/commands/{unit_id}/tasks/{task_id}")
async def get_lamp_command_task(unit_id: str, task_id: str,
                                session: dict[str, Any] = Depends(require_session)):
    """Query the original lamp physical ID without publishing a second command."""
    if unit_id != os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
        raise HTTPException(status_code=404, detail="lamp task not found")
    if not re.fullmatch(r"task_[A-Fa-f0-9]{32}", task_id):
        raise HTTPException(status_code=400, detail="invalid task_id")
    from cloud.esp32.physical_tasks import get as get_physical_task
    durable = get_physical_task(task_id, unit_id=unit_id,
                                session_id=session["session_id"])
    if durable is None:
        raise HTTPException(status_code=404, detail="lamp task not found")
    return durable


@router.post("/api/commands/go2/tasks/{task_id}/cancel")
async def cancel_go2_command_task(task_id: str, session: dict[str, Any] = Depends(require_csrf)):
    if len(task_id) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise HTTPException(status_code=400, detail="invalid task_id")
    from cloud.api.activity import user_intervention
    await user_intervention()
    return await _internal_request(f"/api/go2/tasks/{task_id}/cancel", "POST", session, {})


@router.get("/api/events")
async def session_events(request: Request, session: dict[str, Any] = Depends(require_session)):
    session_id = session["session_id"]
    channel = _events.subscribe(session, request.headers.get("last-event-id", ""))

    async def generate():
        try:
            yield "event: ready\ndata: {}\n\n"
            while session_is_active(session):
                try:
                    event = await asyncio.wait_for(channel.get_async(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                event_id = str(event.get("event_id") or "evt_" + uuid.uuid4().hex)
                event_name = _sse_event_name(event)
                yield f"id: {event_id}\nevent: {event_name}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            _events.unsubscribe(session_id, channel)
            if not session_is_active(session):
                await end_session(session, reason="expired_or_revoked")

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def end_session(session: dict[str, Any], reason: str) -> None:
    session_id = str(session["session_id"])
    now = time.time()
    for stale_id, ended_at in tuple(_ended_sessions.items()):
        if ended_at < now - 86400:
            _ended_sessions.pop(stale_id, None)
    if session_id in _ended_sessions:
        return
    _ended_sessions[session_id] = now
    _cancel_cleanup_task(session_id)
    from cloud.peers.gateway import cancel_pending
    cancel_pending(session_id=session_id, reason="session_ended")
    context = _context(session)
    payload = {"context": context, "reason": reason}
    if _mqtt_client is not None:
        try:
            _mqtt_publish_signed(f"ssm/session/{session['session_id']}/ended", payload)
        except HTTPException:
            logger.warning("Failed to publish session cleanup for %s", session["session_id"])
    try:
        # Go2 lives in this FastAPI process. Calling its idempotent resource
        # cleanup directly avoids a loopback HTTP dependency during expiry.
        from cloud.go2.router import cleanup_session_resources

        await cleanup_session_resources(session_id)
    except Exception:
        logger.warning("Failed to clean Go2 session %s", session_id)
    _events.emit(session_id, {"type": "session_ended", "reason": reason})
    _events.clear(session_id)
    audit_event("session_ended", session, reason=reason)
