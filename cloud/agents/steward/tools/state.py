"""Bounded, space-scoped projections of the steward's existing MQTT cache."""

from __future__ import annotations

import time

from cloud.space.context import cached_observations, get_space_context
from cloud.space.registry import get_space_registry


def read_cached_state(state, *, registry, now: float | None = None) -> dict:
    """An ok read reports cache access, never confirmation of a device action."""
    instant = time.time() if now is None else now
    cards = registry.get_all_cards() if registry else {}
    device_ids = set(get_space_registry().get_space()["device_ids"])
    return {"result": "ok", "source": "mqtt_cache", "as_of": instant,
            "observations": cached_observations(
                state, cards=cards, device_ids=device_ids, now=instant)}


def steward_space_context(*, state, registry, now: float | None = None) -> dict:
    return get_space_context("cloud_orchestrator", state=state, registry=registry, now=now)
