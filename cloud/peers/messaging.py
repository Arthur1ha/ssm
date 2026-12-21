"""Short, authenticated, single-space messages between cloud agents.

The MQTT callback only validates and records messages. Agent decisions run in a
small worker pool, so a slow model never blocks MQTT status or task results.
Messages are runtime state, not durable commands: an expired message is never
replayed as a physical action after a restart.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from cloud.mqtt_signing import MqttSignatureError, NonceReplayGuard, sign_message, verify_message
from cloud.cards.registry import device_online
from cloud.space.registry import card_device_id, is_space_agent

_TOPIC = re.compile(r"ssm/agents/([A-Za-z0-9_-]{1,64})/message")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_CONTENT = 1000
_MAX_PENDING = 256
_MAX_ROUNDS = 8
_TERMINAL = {"ok", "blocked", "error", "cancelled", "rejected", "unknown"}
_REPLY_KINDS = {"reply", "accepted", "declined", "question"}


class AgentMessenger:
    """One instance per MQTT process; local_unit_ids identify its agent inboxes."""

    def __init__(
        self, mqtt_client: Any, registry: Any, space_registry: Any,
        local_unit_ids: set[str], on_message: Callable[[dict], None],
        *, task_result_lookup: Callable[[str], dict | None] | None = None,
        on_visible_message: Callable[[dict], None] | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._mqtt = mqtt_client
        self._registry = registry
        self._space = space_registry
        self._local_ids = set(local_unit_ids)
        self._on_message = on_message
        self._on_visible_message = on_visible_message
        self._task_result_lookup = task_result_lookup
        self._now = now
        self._lock = threading.RLock()
        self._replay = NonceReplayGuard()
        self._outgoing: dict[str, dict] = {}
        self._inbound: dict[str, dict] = {}
        self._seen: dict[str, float] = {}
        self._workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ssm-message")

    def close(self) -> None:
        self._workers.shutdown(wait=False, cancel_futures=True)

    def _allowed(self, sender: str, target: str, receipt: bool = False) -> bool:
        if (not isinstance(sender, str) or not isinstance(target, str)
                or sender == target or not _ID.fullmatch(sender) or not _ID.fullmatch(target)):
            return False
        cards, status_times = self._registry.get_runtime_snapshot()
        configured = set(self._space.get_space()["device_ids"])
        for uid in (sender, target):
            card = cards.get(uid)
            if not card or not is_space_agent(card, configured):
                return False
            device_id = card_device_id(card)
            # A signed, correlated receipt can outlive the physical connection.
            if not receipt and (not device_online(card, self._now())
                                or (uid not in status_times and device_id not in status_times)):
                return False
        return True

    def _trim(self, now: float) -> None:
        for message_id, seen_at in tuple(self._seen.items()):
            if seen_at < now - 600:
                self._seen.pop(message_id, None)
        for table in (self._outgoing, self._inbound):
            for message_id, item in tuple(table.items()):
                if item["deadline"] < now - 600:
                    table.pop(message_id, None)
            while len(table) > _MAX_PENDING:
                table.pop(next(iter(table)))

    @staticmethod
    def _game_closed(row: dict) -> bool:
        instance = row.get("game_instance_id")
        if not instance:
            return False
        from cloud.space.activity import get_activity_store
        return not get_activity_store().game_allows(row.get("activity_id"), instance)

    def close_game(self, instance: str, *, result: dict | None = None, task_id: str | None = None) -> None:
        """Release only this journal-closed game's transient message slots."""
        with self._lock:
            status = (result or {}).get("result")
            original = self._inbound.get(instance)
            if status in _TERMINAL and original is not None and original.get("state") != status:
                # Outbound invitations execute through the acceptance message.
                # Settle the original invitation too before releasing slots;
                # its delayed relay must not turn a real success into cancel.
                self._send_update(instance, kind="result", result=status,
                                  task_id=task_id or original.get("task_id"),
                                  reason=(result or {}).get("reason"))
            for table in (self._outgoing, self._inbound):
                for row in table.values():
                    if row.get("message_id") == instance and status in _TERMINAL:
                        row["state"] = status
                        row["result"] = {"result": status, "reason": (result or {}).get("reason")}
                        if task_id:
                            row["task_id"] = task_id
                    elif row.get("game_instance_id") == instance and row.get("state") not in _TERMINAL:
                        row["state"] = "cancelled"

    def _game_pair_pending(self, sender: str, target: str, *, exclude: str | None = None) -> bool:
        """Reuse existing message reservations to serialize crossed invitations."""
        pair = {sender, target}
        now = self._now()
        return any(row.get("interaction_kind") == "game_invite"
                   and not self._game_closed(row)
                   and row.get("message_id") != exclude
                   and {row.get("sender"), row.get("target")} == pair
                   and row.get("deadline", 0) > now
                   and row.get("state") in {"waiting_reply", "waiting_start", "waiting_result"}
                   for row in self._outgoing.values())

    def has_pending_game(self, unit_id: str) -> bool:
        """Let an idle device await a reply instead of starting new exploration."""
        with self._lock:
            self._trim(self._now())
            return any(unit_id in {row.get("sender"), row.get("target")}
                       and not self._game_closed(row)
                       and row.get("interaction_kind") == "game_invite"
                       and row.get("deadline", 0) > self._now()
                       and row.get("state") in {"waiting_reply", "waiting_start", "waiting_result"}
                       for row in self._outgoing.values())

    def has_pending_conversation(self, unit_id: str, target: str | None = None,
                                 *, exclude: str | None = None) -> bool:
        """Reserve a pair while a real message is queued or awaits its reply.

        Replies and results stay on the same rows; expiry releases the pair.
        This gates new topics, never progress/results or the current reply.
        """
        with self._lock:
            from cloud.space.activity import get_activity_store
            activity_id = (get_activity_store().current() or {}).get("activity_id")
            now = self._now()
            self._trim(now)
            for table, pending in ((self._outgoing, {"waiting_reply", "waiting_start", "waiting_result"}),
                                   (self._inbound, {"queued", "waiting_result"})):
                for row in table.values():
                    pair = {row.get("sender"), row.get("target")}
                    if (unit_id in pair and (target is None or target in pair)
                            and not self._game_closed(row)
                            and row.get("message_id") != exclude
                            and row.get("activity_id") == activity_id
                            and row.get("deadline", 0) > now and row.get("state") in pending):
                        return True
            return False

    def get_received_task_id(self, message_id: str) -> str | None:
        """Read the receiver's existing reservation for terminal/error paths."""
        with self._lock:
            return (self._inbound.get(message_id) or {}).get("task_id")

    def get_received_result(self, message_id: str) -> dict | None:
        with self._lock:
            result = (self._inbound.get(message_id) or {}).get("result")
            return dict(result) if isinstance(result, dict) else None

    def _message_ttl(self, payload: dict) -> int:
        """A registered game's lifetime also covers its correlated replies.

        Ordinary messages retain the existing limit. A reply cannot choose a
        game lifetime: it must reference this messenger's actual message rows.
        """
        from cloud.peers.games import get_game
        row = payload
        for _ in range(3):
            if row.get("interaction_kind") == "game_invite":
                game = get_game(row.get("game_id"))
                return min(900, max(300, game.invitation_ttl_s)) if game else 300
            reference = row.get("reply_to") or row.get("message_id")
            if not isinstance(reference, str):
                break
            previous = self._outgoing.get(reference) or self._inbound.get(reference)
            if not previous or previous is row:
                break
            row = previous
        return 300

    def _publish(self, payload: dict) -> bool:
        topic = f"ssm/agents/{payload['target']}/message"
        try:
            signed = sign_message(topic, payload)
            info = self._mqtt.publish(topic, json.dumps(signed, ensure_ascii=False), qos=1)
            return getattr(info, "rc", 0) == 0
        except (MqttSignatureError, ValueError, TypeError, OSError):
            return False

    def _decision_context(self, sender: str) -> dict:
        from cloud.api.main import _esp32_state
        from cloud.space.context import get_space_context
        return get_space_context(sender, state=_esp32_state,
                                 registry=self._registry)

    def _resolve_decision(self, sender: str, reason, refs) -> dict:
        from cloud.space.decisions import resolve_decision
        return resolve_decision(self._decision_context(sender), reason, refs)

    def send_message(
        self, sender: str, target: str, content: str, reply_to: str | None = None,
        *, conversation_id: str | None = None, deadline: float | None = None,
        reply_kind: str = "reply", interaction_kind: str = "message",
        game_id: str | None = None,
        activity_id: str | None = None,
        decision_reason: str | None = None,
        evidence_refs: list[str] | None = None,
        expect_reply: bool = True,
        emotion: str = "neutral",
    ) -> dict:
        now = self._now()
        if (deadline is not None and (isinstance(deadline, bool)
                or not isinstance(deadline, (int, float)) or not math.isfinite(deadline))):
            return {"result": "blocked", "error": "invalid_deadline"}
        if type(expect_reply) is not bool:
            return {"result": "blocked", "error": "invalid_reply_expectation"}
        from cloud.peers.turns import current_peer_turn, peer_turn_available
        if not peer_turn_available():
            return {"result": "blocked", "error": "peer_context_superseded"}
        turn = current_peer_turn(self, sender, target)
        if turn is not None:
            if turn.sent:
                return {"result": "blocked", "error": "peer_turn_already_replied"}
            if interaction_kind == "message":
                if reply_to not in (None, turn.message["message_id"]):
                    return {"result": "blocked", "error": "peer_turn_reply_mismatch"}
                reply_to = turn.message["message_id"]
                deadline = min(turn.message["deadline"],
                               turn.message["deadline"] if deadline is None else deadline)
        if sender not in self._local_ids:
            return {"result": "blocked", "error": "sender_not_local"}
        if not isinstance(content, str) or not content.strip() or len(content) > _MAX_CONTENT:
            return {"result": "blocked", "error": "invalid_content"}
        if reply_kind not in _REPLY_KINDS:
            return {"result": "blocked", "error": "invalid_reply_kind"}
        if (not isinstance(interaction_kind, str)
                or interaction_kind not in {"message", "game_invite"}
                or (interaction_kind == "message" and game_id is not None)
                or (interaction_kind == "game_invite" and
                    (reply_to is not None or reply_kind != "reply"))):
            return {"result": "blocked", "error": "invalid_interaction"}
        if not self._allowed(sender, target):
            return {"result": "blocked", "error": "target_offline_or_outside_space"}
        with self._lock:
            ttl = self._message_ttl({"interaction_kind": interaction_kind,
                                    "game_id": game_id, "reply_to": reply_to})
        default_ttl = ttl if interaction_kind == "game_invite" else 60
        expires = min(now + ttl, deadline if deadline is not None else now + default_ttl)
        if expires <= now:
            return {"result": "blocked", "error": "message_expired"}
        with self._lock:
            self._trim(now)
            parent = self._inbound.get(reply_to) if reply_to else None
            if reply_to and (parent is None or parent["sender"] != target
                             or parent["target"] != sender or parent["deadline"] <= now):
                return {"result": "blocked", "error": "invalid_reply_to"}
            if parent is not None:
                from cloud.peers.inbound import message_activity_allows
                if not message_activity_allows(parent):
                    return {"result": "blocked", "error": "activity_ended"}
                if activity_id is not None and activity_id != parent.get("activity_id"):
                    return {"result": "blocked", "error": "activity_reply_mismatch"}
                expires = min(expires, parent["deadline"])
            if (not reply_to and interaction_kind == "message"
                    and self.has_pending_conversation(sender, target)):
                return {"result": "blocked", "error": "peer_conversation_pending"}
            if parent:
                conversation_id = parent["conversation_id"]
                round_number = parent["round"] + 1
            else:
                round_number = 1
            if round_number > _MAX_ROUNDS:
                return {"result": "blocked", "error": "conversation_limit"}
            if conversation_id is not None and (not isinstance(conversation_id, str)
                                                or not _ID.fullmatch(conversation_id)):
                return {"result": "blocked", "error": "invalid_conversation_id"}
            message_id = uuid.uuid4().hex
            payload = {
                "kind": "message", "message_id": message_id,
                "conversation_id": conversation_id or message_id,
                "reply_to": reply_to, "reply_kind": reply_kind,
                "sender": sender, "target": target, "content": content.strip(),
                "deadline": expires, "round": round_number,
            }
            from cloud.peers.games.scope import current_game_scope
            scope = current_game_scope()
            instance = (message_id if interaction_kind == "game_invite" else
                        parent.get("game_instance_id") if parent else
                        scope.invitation_id if scope is not None else None)
            if instance:
                payload["game_instance_id"] = instance
            from cloud.agents.common.emotions import normalize_emotion
            payload["emotion"] = normalize_emotion(emotion)
            from cloud.space.activity import get_activity_store
            activity = get_activity_store().current()
            current_activity_id = activity.get("activity_id") if activity else None
            if parent is not None:
                # A reply belongs to its original conversation, even when a
                # different activity has since begun (or none was attached).
                if parent.get("activity_id"):
                    payload["activity_id"] = parent["activity_id"]
            elif activity_id is not None:
                if (sender != "cloud_orchestrator" or not isinstance(activity_id, str)
                        or not _ID.fullmatch(activity_id)):
                    return {"result": "blocked", "error": "activity_not_current"}
                payload["activity_id"] = activity_id
            elif current_activity_id:
                payload["activity_id"] = current_activity_id
            if instance and self._game_closed(payload):
                return {"result": "blocked", "error": "game_ended"}
            if interaction_kind == "game_invite":
                from cloud.peers.games import game_is_playable, get_game
                if not game_is_playable(payload.get("activity_id"), sender, target, game_id):
                    return {"result": "blocked", "error": "game_unavailable"}
                game = get_game(game_id)
                if game.requires_idle:
                    from cloud.peers.games.base import game_invitation_ready
                    if self._game_pair_pending(sender, target):
                        return {"result": "blocked", "error": "game_invitation_pending"}
                    if self.has_pending_conversation(sender, target):
                        if turn is not None:
                            turn.deferred_game = game_id
                        return {"result": "blocked", "error": "peer_conversation_pending"}
                    if not game_invitation_ready(payload.get("activity_id"), sender, target):
                        if turn is not None:
                            turn.deferred_game = game_id
                        return {"result": "blocked", "error": "game_participants_busy"}
                if game.valid_invitation and not game.valid_invitation(payload["content"]):
                    payload["content"] = game.invitation
                payload["interaction_kind"] = interaction_kind
                payload["game_id"] = game_id
            if interaction_kind == "game_invite" or decision_reason is not None or evidence_refs is not None:
                try:
                    payload["decision_basis"] = self._resolve_decision(sender, decision_reason, evidence_refs)
                except ValueError as exc:
                    return {"result": "rejected", "error": str(exc)}
            if not peer_turn_available():
                return {"result": "blocked", "error": "peer_context_superseded"}
            if not self._publish(payload):
                return {"result": "error", "error": "mqtt_publish_failed"}
            self._outgoing[message_id] = {**payload, "state": "waiting_reply" if expect_reply else "answered", "received": False,
                                          "task_id": None, "result": None, "updated_at": now}
            if parent is not None:
                parent["state"] = "answered"
            if turn is not None:
                turn.sent = True
            activity_event = None
            if payload.get("activity_id") and "cloud_orchestrator" not in self._local_ids:
                from cloud.space.activity import get_activity_store
                activity_event = get_activity_store().record_event(
                    payload["activity_id"], "message", unit_id=sender,
                    text=payload["content"], target_unit_id=target, emotion=payload["emotion"],
                    message_id=message_id, source_event_id="peer:message:" + message_id,
                    fact_kind="observation", result_kind="message",
                    conversation_id=payload["conversation_id"],
                    reply_to=reply_to, reply_kind=reply_kind,
                    interaction_kind=interaction_kind, game_id=game_id,
                    game_instance_id=payload.get("game_instance_id"), context_scope="shared",
                    **({"decision_basis": payload["decision_basis"]}
                       if "decision_basis" in payload else {}))
            if activity_event is None and self._on_visible_message is not None:
                self._on_visible_message(dict(payload))
        return {"result": "accepted", "message_id": message_id,
                "conversation_id": payload["conversation_id"],
                "state": "waiting_reply" if expect_reply else "answered"}

    def _send_update(self, message_id: str, *, kind: str, task_id: str | None = None,
                     result: str | None = None, reason: str | None = None) -> dict:
        now = self._now()
        with self._lock:
            original = self._inbound.get(message_id)
            if original is None or (original["deadline"] <= now and
                (kind != "result" or not original.get("task_id") or
                 original["deadline"] < now - 600)):
                return {"result": "blocked", "error": "message_missing_or_expired"}
            if kind == "progress" and (not isinstance(task_id, str) or not _ID.fullmatch(task_id)):
                return {"result": "blocked", "error": "invalid_task_id"}
            if kind == "result" and result not in _TERMINAL:
                return {"result": "blocked", "error": "invalid_result"}
            if kind == "result" and original.get("task_id") and task_id != original["task_id"]:
                return {"result": "blocked", "error": "task_id_mismatch"}
            payload = {
                "kind": kind, "message_id": message_id,
                "conversation_id": original["conversation_id"],
                "sender": original["target"], "target": original["sender"],
                "deadline": max(original["deadline"], now + 60),
            }
            if task_id:
                payload["task_id"] = task_id
            if original.get("game_instance_id"):
                payload["game_instance_id"] = original["game_instance_id"]
            if result:
                payload["result"] = result
            if reason:
                payload["reason"] = str(reason)[:200]
            if not self._publish(payload):
                return {"result": "error", "error": "mqtt_publish_failed"}
            if kind == "progress":
                original["task_id"] = task_id
                original["state"] = "waiting_result"
            elif kind == "result":
                original["state"] = result
                original["result"] = {"result": result, "reason": reason}
        return {"result": "accepted", "message_id": message_id}

    def send_progress(self, message_id: str, task_id: str) -> dict:
        """Report the receiving agent's accepted task ID, never the dispatch ID."""
        return self._send_update(message_id, kind="progress", task_id=task_id)

    def send_result(self, message_id: str, result: str, *, task_id: str | None = None,
                    reason: str | None = None) -> dict:
        return self._send_update(message_id, kind="result", task_id=task_id,
                                 result=result, reason=reason)

    def get_status(self, message_id: str) -> dict | None:
        now = self._now()
        with self._lock:
            item = self._outgoing.get(message_id)
            if item is None:
                return None
            if item["deadline"] <= now and item["state"] in {
                "waiting_reply", "waiting_start", "waiting_result"
            }:
                if item["state"] == "waiting_reply":
                    item["state"] = "unanswered"
                elif item["state"] == "waiting_start":
                    item["state"] = "unconfirmed_start"
                else:
                    task_id = item["task_id"]
                    known = self._task_result_lookup(task_id) if self._task_result_lookup and task_id else None
                    item["state"] = (known or {}).get("result", "unknown")
                    item["result"] = known
                item["updated_at"] = now
            return {key: item.get(key) for key in (
                "message_id", "conversation_id", "sender", "target", "state", "received",
                "task_id", "result", "deadline", "updated_at",
                "interaction_kind", "game_id", "activity_id", "decision_basis",
                "reply_to", "reply_kind", "content", "game_instance_id")}

    def handle_message(self, topic: str, raw: bytes | str) -> bool:
        """Return whether this topic is an agent message, even if rejected."""
        match = _TOPIC.fullmatch(topic)
        if match is None:
            return False
        target = match.group(1)
        if target not in self._local_ids:
            return True
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            if len(raw) > 12000:
                return True
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return True
            payload = verify_message(topic, payload, replay_guard=self._replay)
        except (UnicodeError, ValueError, TypeError, MqttSignatureError):
            return True
        now = self._now()
        kind = payload.get("kind")
        sender = payload.get("sender")
        message_id = payload.get("message_id")
        conversation_id = payload.get("conversation_id")
        deadline = payload.get("deadline")
        if (kind not in {"message", "received", "progress", "result"}
                or not isinstance(sender, str) or not _ID.fullmatch(sender)
                or payload.get("target") != target
                or not isinstance(message_id, str) or not _ID.fullmatch(message_id)
                or not isinstance(conversation_id, str) or not _ID.fullmatch(conversation_id)
                or isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                or not now < deadline <= now + 900
                or not self._allowed(target, sender, kind != "message")):
            return True
        with self._lock:
            self._trim(now)
            if deadline > now + self._message_ttl(payload):
                return True
            if kind == "message":
                from cloud.agents.common.emotions import normalize_emotion
                payload["emotion"] = normalize_emotion(payload.get("emotion"))
                content = payload.get("content")
                reply_to = payload.get("reply_to")
                round_number = payload.get("round")
                interaction_kind = payload.get("interaction_kind", "message")
                game_id = payload.get("game_id")
                instance = payload.get("game_instance_id")
                if (not isinstance(content, str) or not content.strip() or len(content) > _MAX_CONTENT
                        or payload.get("reply_kind") not in _REPLY_KINDS
                        or type(round_number) is not int or not 1 <= round_number <= _MAX_ROUNDS
                        or (reply_to is not None and (not isinstance(reply_to, str) or not _ID.fullmatch(reply_to)))
                        or not isinstance(interaction_kind, str)
                        or interaction_kind not in {"message", "game_invite"}
                        or (interaction_kind == "message" and game_id is not None)
                        or (instance is not None and (not isinstance(instance, str) or not _ID.fullmatch(instance)))):
                    return True
                if interaction_kind == "game_invite":
                    if instance not in {None, message_id}:
                        return True
                    payload["game_instance_id"] = message_id
                    from cloud.peers.games import activity_allows, get_game
                    game = get_game(game_id)
                    if (reply_to is not None or payload.get("reply_kind") != "reply"
                            or game is None or not game.allows_pair(sender, target)
                            or not activity_allows(payload.get("activity_id"), sender, target)):
                        return True
                    if game.requires_idle:
                        from cloud.peers.games.base import game_invitation_ready
                        if (self._game_pair_pending(sender, target, exclude=message_id)
                                or not game_invitation_ready(payload.get("activity_id"), sender, target)):
                            return True
                if interaction_kind == "game_invite" or "decision_basis" in payload:
                    basis = payload.get("decision_basis")
                    if (not isinstance(basis, dict) or not isinstance(basis.get("evidence"), list)
                            or not all(isinstance(item, dict) for item in basis["evidence"])):
                        return True
                    try:
                        # Validate against current facts, while preserving the
                        # signed evidence the sender actually used to decide.
                        self._resolve_decision(
                            sender, basis.get("reason"), [item.get("ref") for item in basis["evidence"]])
                    except ValueError:
                        return True
                if message_id in self._seen:
                    return True
                if reply_to:
                    prior = self._outgoing.get(reply_to)
                    if (prior is None or prior["target"] != sender
                            or prior["conversation_id"] != conversation_id
                            or prior.get("activity_id") != payload.get("activity_id")
                            or round_number != prior["round"] + 1):
                        return True
                    expected_instance = prior.get("game_instance_id")
                    if instance not in {None, expected_instance}:
                        return True
                    if expected_instance:
                        payload["game_instance_id"] = expected_instance
                    if prior["state"] not in _TERMINAL:
                        prior["state"] = {"accepted": "waiting_start", "declined": "rejected"}.get(
                            payload["reply_kind"], "answered")
                    prior["updated_at"] = now
                elif round_number != 1 or conversation_id != message_id:
                    return True
                if self._game_closed(payload):
                    return True
                self._seen[message_id] = now
                payload['_received_at'] = now
                from cloud.space.user_goals import get_goal_registry
                payload['_goal_revision'] = get_goal_registry().current()['revision']
                self._inbound[message_id] = {**payload, "state": "queued"}
                activity_event = None
                if (payload.get("activity_id") and "cloud_orchestrator" not in self._local_ids
                        and sender not in self._local_ids):
                    from cloud.space.activity import get_activity_store
                    activity_event = get_activity_store().record_event(
                        payload["activity_id"], "message", unit_id=sender,
                        text=content.strip(), target_unit_id=target, emotion=payload["emotion"],
                        message_id=message_id, source_event_id="peer:message:" + message_id,
                        fact_kind="observation", result_kind="message",
                        conversation_id=conversation_id,
                        reply_to=reply_to, reply_kind=payload["reply_kind"],
                        interaction_kind=interaction_kind, game_id=game_id,
                        game_instance_id=payload.get("game_instance_id"), context_scope="shared",
                        **({"decision_basis": payload["decision_basis"]}
                           if "decision_basis" in payload else {}))
                if (sender not in self._local_ids and activity_event is None
                        and self._on_visible_message is not None):
                    self._on_visible_message(dict(payload))
                self._publish({"kind": "received", "message_id": message_id,
                               "conversation_id": conversation_id, "sender": target,
                               "target": sender, "deadline": deadline})
                self._workers.submit(self._on_message, dict(payload))
                return True
            prior = self._outgoing.get(message_id)
            if (prior is None or prior["target"] != sender
                    or prior["conversation_id"] != conversation_id):
                return True
            if kind == "received":
                prior["received"] = True
                if prior.get("activity_id") and "cloud_orchestrator" not in self._local_ids:
                    from cloud.space.activity import get_activity_store
                    get_activity_store().record_event(prior["activity_id"], "response",
                        unit_id=sender, message_id=message_id,
                        conversation_id=conversation_id, fact_kind="result", result_kind="message",
                        status="received", public_result={"delivery_status": "received"},
                        source_event_id="peer:received:" + message_id)
            elif kind == "progress":
                task_id = payload.get("task_id")
                if not isinstance(task_id, str) or not _ID.fullmatch(task_id):
                    return True
                if prior["state"] not in {"waiting_reply", "waiting_start", "waiting_result"}:
                    return True
                if prior["task_id"] not in (None, task_id):
                    return True
                prior["task_id"], prior["state"] = task_id, "waiting_result"
                if prior.get("activity_id") and "cloud_orchestrator" not in self._local_ids:
                    from cloud.space.activity import get_activity_store
                    get_activity_store().record_event(
                        prior["activity_id"], "action_progress", unit_id=sender,
                        text="", task_id=task_id, fact_kind="call", result_kind="message",
                        source_event_id="peer:progress:" + message_id + ":" + task_id,
                        message_id=message_id, status="executing")
            else:
                result = payload.get("result")
                task_id = payload.get("task_id")
                if result not in _TERMINAL or (task_id is not None and
                    (not isinstance(task_id, str) or not _ID.fullmatch(task_id))):
                    return True
                if prior["task_id"] not in (None, task_id):
                    return True
                prior["task_id"], prior["state"], prior["result"] = (
                    task_id or prior["task_id"], result, {"result": result, "reason": payload.get("reason")})
                if prior.get("activity_id") and "cloud_orchestrator" not in self._local_ids:
                    from cloud.space.activity import get_activity_store
                    get_activity_store().record_event(
                        prior["activity_id"], "action_result" if (task_id or prior["task_id"]) else "response",
                        unit_id=sender,
                        text=str(payload.get("reason") or result),
                        task_id=task_id or prior["task_id"],
                        message_id=message_id, status=result, fact_kind="result", result_kind="message",
                        source_event_id="peer:result:" + message_id + ":" + result)
                    # A transport result settles this message, not the whole
                    # game. Its owner closes after cleanup and final replies.
            prior["updated_at"] = now
            if kind in {"progress", "result"}:
                self._workers.submit(self._on_message, dict(payload))
        return True
