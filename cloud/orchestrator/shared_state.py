# shared_state.py — Thread-safe store for MQTT and the coordinator task loop

import threading
import time
from copy import deepcopy

from cloud.cards.registry import CardRegistry


class SharedState:
    def __init__(self, registry: CardRegistry | None = None):
        self._registry = registry or CardRegistry()
        self._lock = threading.Lock()
        self._events = {}
        self._decision_active = False
        self._sessions = {}

    def on_agent_msg(self, unit_id: str, msg_type: str, payload: dict,
                     *, received_at: float | None = None):
        if msg_type == "event":
            snapshot = dict(payload)
            snapshot.pop("_received_at", None)
            if received_at is not None:
                snapshot["_received_at"] = received_at
            with self._lock:
                self._events[unit_id] = snapshot

    def set_decision_active(self, active: bool):
        with self._lock:
            self._decision_active = active

    # ── Read helpers ──────────────────────────────────────────

    def actuator_snapshot(self) -> dict:
        """Read live, accepted physical facts for the shared lamp dispatch preflight."""
        return {uid: {"state": card["state"]} for uid, card in self._registry.get_all_cards().items()
                if card.get("agent_type") == "actuator" and card.get("state")}

    def sensor_snapshot(self) -> dict:
        observed = self._registry.sensor_states()
        with self._lock:
            for uid, event in self._events.items():
                observed.setdefault(uid, {})["event"] = deepcopy(event)
        return observed

    def is_phone_active(self) -> bool:
        with self._lock:
            return self._decision_active

    def register_session(self, context: dict):
        """Remember only server-validated session metadata."""
        session_id = context["session_id"]
        with self._lock:
            self._sessions[session_id] = {
                "session_id": session_id,
                "actor": context["actor"],
                "persist": bool(context["persist"]),
                "space_id": context["space_id"],
                "expires_at": context.get("expires_at"),
            }

    def get_session(self, session_id: str) -> dict | None:
        with self._lock:
            value = self._sessions.get(session_id)
            return dict(value) if value else None

    def expired_session_ids(self, now: float | None = None) -> list[str]:
        current_time = time.time() if now is None else now
        with self._lock:
            return [
                session_id for session_id, context in self._sessions.items()
                if context.get("expires_at") is not None
                and context["expires_at"] <= current_time
            ]

    def clear_session(self, session_id: str):
        """Remove only one session's ephemeral task/results metadata."""
        with self._lock:
            self._sessions.pop(session_id, None)
