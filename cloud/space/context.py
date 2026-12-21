"""Small shared space view assembled from each process's existing MQTT state."""

from __future__ import annotations

import math
import time
from typing import Any

from cloud.cards.registry import CardRegistry, get_registry
from cloud.peers.view import list_peers
from cloud.space.constraints import ConstraintStore, get_constraint_store
from cloud.space.activity import (get_activity_store, activity_game_context,
                                  activity_decision_context, shared_context_events)
from cloud.space.freshness import state_observed_at, state_validity
from cloud.space.registry import card_device_id, get_space_registry

_VALUES = ("connection_state", "life_state", "body_state",
           "body_confirmation", "control_mode", "autonomy_mode", "epoch", "revision",
           "state_schema_version", "ism", "connected", "battery_soc", "brightness",
           "r", "g", "b", "count", "value", "level", "detected", "presence")
_MAX_UNITS = 24


def _summarize(unit_id: str, entry: Any, now: float, *, card: dict | None = None) -> dict[str, Any]:
    state = entry.get("state") if isinstance(entry, dict) else None
    if not isinstance(state, dict):
        return {"source": unit_id, "status": "unknown"}
    validity = state_validity(state, now, online=card.get("online") if card else None,
        connection_confirmed=bool(card and (card.get("state") or {}).get("_received_at")
                                  and (card.get("state") or {}).get("_connection_confirmed", True)))
    if validity["status"] != "current":
        return {"source": unit_id, **validity}
    values = {key: state[key] for key in _VALUES if key in state and
              ((state[key] is None and key == "life_state") or
               isinstance(state[key], (str, bool, int)) or
               (isinstance(state[key], float) and math.isfinite(state[key])))}
    return {"source": unit_id, **validity, "values": values}


def cached_observations(state, *, cards: dict, device_ids: set[str], now: float,
                        include_members: bool = True) -> list[dict]:
    """Use the registry's accepted state for members. Never rank a raw copy above it."""
    selected = {}
    for bucket in ("sensor", "actuator"):
        snapshot = getattr(state, bucket + "_snapshot", lambda: {})()
        if not isinstance(snapshot, dict):
            continue
        for uid, entry in snapshot.items():
            if not isinstance(uid, str) or not isinstance(entry, dict):
                continue
            card = cards.get(uid)
            if card is not None:
                if not include_members or "state" in card or card_device_id(card) not in device_ids:
                    continue
            else:
                parent_id, _, suffix = uid.rpartition("_")
                if uid not in device_ids and not (suffix and parent_id in device_ids):
                    continue
            raw = entry.get("state")
            observed = state_observed_at(raw, now) if isinstance(raw, dict) else None
            rank = (observed or -1, bucket == "actuator")
            if uid not in selected or rank > selected[uid][0]:
                selected[uid] = (rank, entry)
    entries = {uid: row[1] for uid, row in selected.items()}
    if include_members:
        for uid, card in cards.items():
            if card_device_id(card) in device_ids and card.get("state"):
                entries[uid] = card
    return [_summarize(uid, entries[uid], now, card=cards.get(uid))
            for uid in sorted(entries)[:_MAX_UNITS]]


def get_space_context(
    unit_id: str, *, state: Any,
    registry: CardRegistry | None = None,
    constraints: ConstraintStore | None = None,
    now: float | None = None,
    include_self: bool = True,
) -> dict[str, Any]:
    """Return peers, recent physical state, and effective user requirements.

    ``state`` is the caller process's existing ESP32State or SharedState.
    No device data is copied into another long-lived registry.
    """
    instant = time.time() if now is None else now
    peer_cards = registry or get_registry()
    requirements = constraints or get_constraint_store()
    runtime = (peer_cards.get_runtime_snapshot()
               if callable(getattr(peer_cards, "get_runtime_snapshot", None)) else ({}, {}))
    peers = list_peers(peer_cards, initiator_unit_id=unit_id, include_self=include_self,
                       now=instant, runtime_snapshot=runtime)
    for peer in peers:
        # Full invocation schemas are available from the explicit discovery tools.
        peer["skills"] = [{key: skill[key] for key in ("id", "name", "tags") if key in skill}
                          for skill in peer["skills"]]
    environment = cached_observations(state, cards=runtime[0],
        device_ids=set(get_space_registry().get_space()["device_ids"]), now=instant, include_members=False)
    activity_store = get_activity_store()
    current = activity_store.current(space_id="main")
    activity = None
    if current and current.get("status") in {"starting", "active", "partial"}:
        activity = {key: current[key] for key in
                    ("activity_id", "space_id", "context", "started_at", "revision", "status")
                    if key in current}
    discoveries = (activity_store.recent_discoveries(unit_id, now=instant)
                   if activity and callable(getattr(activity_store, "recent_discoveries", None)) else [])
    context = {"peers": peers, "environment": environment,
               "constraints": requirements.list_for(unit_id, now=instant),
               "activity": activity, "recent_discoveries": discoveries}
    # Interaction history informs willingness to talk/play; it is never fresh
    # observation evidence or confirmation of current physical state.
    events = (activity_store.events(activity["activity_id"])
              if activity and callable(getattr(activity_store, "events", None)) else [])
    if activity is not None:
        activity.update({key: current[key] for key in ("request_consumed", "phase", "game") if key in current}
                        if "phase" in current else activity_game_context(events))
        activity = activity_decision_context(activity)
        context["activity"] = activity
    context["interaction_history"] = {
        "kind": "history",
        "events": [{key: row[key] for key in (
            "event_id", "event_type", "ts", "unit_id", "target_unit_id", "text",
            "message_id", "reply_to", "reply_kind", "interaction_kind", "game_id",
            "status", "result", "task_id", "game_instance_id", "run_id") if key in row}
            for row in shared_context_events(events, closed_instances=(current or {}).get("closed_game_instances", []))
            if row.get("activity_id") == activity["activity_id"]
            and row.get("event_type") in {"message", "question", "task_result"}][-12:]
    }
    from cloud.space.decisions import decision_evidence
    context["decision_evidence"] = decision_evidence(context, now=instant)
    return context
