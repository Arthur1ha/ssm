"""The steward sees only registry-accepted device states and uncarded sensors."""

import json

from cloud.cards.registry import CardRegistry
from cloud.orchestrator.shared_state import SharedState
from cloud.space.context import cached_observations


def test_late_connected_observation_cannot_overwrite_disconnect():
    registry = CardRegistry()
    state = SharedState(registry)
    registry._cards["robot"] = {"unit_id": "robot", "device_id": "robot",
                                "state_machine": {"connection_field": "connected"}}
    registry.handle_message("ssm/agents/robot/status", "online")
    for revision, connected in ((8, False), (7, True)):
        registry.handle_message("ssm/agents/robot/state", json.dumps({
            "state_schema_version": 2, "epoch": "e", "revision": revision,
            "connected": connected}), received_at=1000)
    assert "robot" not in state.sensor_snapshot()
    cards = registry.get_all_cards()
    assert cards["robot"]["online"] is False
    result = cached_observations(state, cards=cards, device_ids={"robot"}, now=1001)
    assert result[0]["values"]["revision"] == 8
    assert result[0]["values"]["connected"] is False


def test_sensor_without_card_keeps_state_and_event():
    registry = CardRegistry()
    state = SharedState(registry)
    registry.handle_message("ssm/agents/esp32_desk_light/state", '{"level":"DIM"}', received_at=1000)
    state.on_agent_msg("esp32_desk_light", "event", {"level": "DARK"})
    snapshot = state.sensor_snapshot()["esp32_desk_light"]
    assert snapshot["state"]["level"] == "DIM"
    assert snapshot["event"]["level"] == "DARK"
    assert not registry.get_all_cards()
