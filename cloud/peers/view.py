"""Project the retained card/status/state registry into a bounded peer view."""

from __future__ import annotations

import math
import time
from typing import Any

from cloud.cards.registry import CardRegistry, device_online
from cloud.space.registry import SpaceRegistry, card_device_id, get_space_registry, is_space_agent
from cloud.space.freshness import state_validity
from cloud.personality.names import display_name
from cloud.space.decisions import state_labels

_STATE_FIELDS = ("connection_state", "life_state", "body_state",
           "body_confirmation", "control_mode", "autonomy_mode", "epoch", "revision",
           "state_schema_version", "ism", "connected", "battery_soc", "brightness", "r", "g", "b", "count")


def _state_summary(state: Any, now: float, *, online: bool | None = None) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {"status": "unknown"}
    summary = state_validity(state, now, online=online)
    if summary["status"] != "current":
        return summary
    for key in _STATE_FIELDS:
        value = state.get(key)
        if ((key in state and value is None and key == "life_state")
                or isinstance(value, (str, bool, int)) or (isinstance(value, float) and math.isfinite(value))):
            summary[key] = value
    return summary


def list_peers(
    registry: CardRegistry,
    space_registry: SpaceRegistry | None = None,
    *,
    initiator_unit_id: str,
    include_self: bool = False,
    runtime_snapshot: tuple[dict, dict] | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """List public peers for one member of the configured space.

    Membership and the internal decision node are projected here; caller identity
    must be checked by the trusted request gateway before exposing this view.
    """
    instant = time.time() if now is None else now
    space = (space_registry or get_space_registry()).get_space()
    device_ids = set(space["device_ids"])
    cards, status_times = runtime_snapshot or registry.get_runtime_snapshot()
    initiator = cards.get(initiator_unit_id)
    if not initiator or not is_space_agent(initiator, device_ids):
        return []

    peers: list[dict[str, Any]] = []
    for unit_id, card in sorted(cards.items()):
        if not include_self and unit_id == initiator_unit_id:
            continue
        device_id = card_device_id(card)
        agent_type = card.get("agent_type")
        if not is_space_agent(card, device_ids):
            continue
        status_id = device_id if device_id in status_times else unit_id
        observed_at = status_times.get(status_id)
        online = observed_at is not None and device_online(card, instant)
        state_summary = _state_summary(card.get("state"), instant, online=online)
        labels = state_labels(card, state_summary)
        if labels:
            state_summary["labels"] = labels
        peers.append({
            "unit_id": unit_id,
            "name": display_name(unit_id, card.get("name") or unit_id),
            "online": online,
            "device_id": device_id,
            "agent_type": agent_type,
            "skills": [
                {key: skill[key] for key in ("id", "name", "tags", "params_schema") if key in skill}
                for skill in card.get("skills", []) if isinstance(skill, dict)
            ],
            "state_summary": state_summary,
            "observed_at": observed_at,
        })
    return peers
