"""Cross-boundary checks for names, physical availability and chat admission."""

import json
import time

import pytest

from cloud.api import intents, personality
from cloud.api.tests.conftest import login_admin
from cloud.personality import names


@pytest.mark.asyncio
async def test_rename_updates_other_sessions_and_preserves_static_card(
        app, client, connected_go2, tmp_path, monkeypatch):
    app.include_router(personality.router)
    profile = personality._module("go2")
    path = tmp_path / "profile.json"
    monkeypatch.setattr(profile._store, "path", path)
    monkeypatch.setitem(names.PROFILES, "go2", (path, "呆呆狗"))
    before = connected_go2.get_static_card("go2")
    csrf = await login_admin(client)
    channel = intents._events.subscribe("other-session")
    try:
        response = await client.put("/api/agents/go2/personality", headers=csrf,
            json={"revision": profile.get_profile()["revision"], "name": "小灯泡"})
        assert response.status_code == 200
        assert channel.get_nowait() == {"type": "agent_name", "unit_id": "go2",
            "name": "小灯泡", "revision": response.json()["revision"]}
        assert (await client.get("/api/agents/names")).json()["go2"] == "小灯泡"
        card, = (await client.get("/api/devices")).json()
        assert card["name"] == "小灯泡" and card["agent_type"] == "robot"
        assert "service_online" not in card
        assert (await client.get("/api/devices/go2/agent")).json() == before
    finally:
        intents._events.unsubscribe("other-session", channel)


@pytest.mark.asyncio
async def test_service_status_never_overrides_disconnect_or_admits_new_dialogue(
        client, connected_go2, monkeypatch):
    csrf = await login_admin(client)
    channel = intents._events.subscribe("observer")
    monkeypatch.setattr(intents, "begin_user_goal", lambda *_: pytest.fail("started an offline goal"))
    try:
        for kind, value in [("state", '{"connected":false}'), ("status", "online")]:
            topic = f"ssm/agents/go2/{kind}"
            connected_go2.handle_message(topic, value)
            intents.handle_mqtt_message(topic, value)
            assert channel.get_nowait()["online"] is False
        assert (await client.get("/api/devices")).json()[0]["online"] is False
        response = await client.post("/api/commands/go2", headers=csrf,
            json={"action": "chat", "params": {"message": "你好"}})
        assert (response.status_code, response.json()["detail"]) == (409, "device_offline")
    finally:
        intents._events.unsubscribe("observer", channel)


def test_link_expiry_notifies_once_without_publishing_service_offline(connected_go2, monkeypatch):
    from cloud.api import main
    monkeypatch.setattr(main, "_peer_status_seen", {"go2": True})
    monkeypatch.setattr(main.esp32_agent_mod, "get_agent", lambda: None)
    channel = intents._events.subscribe("observer")
    try:
        connected_go2.handle_message("ssm/agents/go2/state", json.dumps({"connected": True}),
                                     received_at=time.time() - 70)
        assert connected_go2.get_link_statuses("other") == {}
        main._expire_device_links()
        main._expire_device_links()
        assert channel.get_nowait()["online"] is False and channel.empty()
        assert connected_go2.get_card("go2")["service_online"] is True
    finally:
        intents._events.unsubscribe("observer", channel)


@pytest.mark.asyncio
async def test_lamp_dialogue_requires_its_physical_controller(client, api_env, monkeypatch):
    from cloud.cards.registry import CardRegistry
    from edge.lamp_contract import FSM_VERSION, capabilities

    registry = CardRegistry()
    monkeypatch.setattr("cloud.cards.registry._registry", registry)
    api_env[0].update_space(device_ids=["esp32_desk"])
    registry.handle_message("ssm/agents/esp32_desk_led/manifest", json.dumps({
        "unit_id": "esp32_desk_led", "parent_id": "esp32_desk", "agent_type": "actuator",
        "name": "lamp", "firmware_ver": "test", "fsm_version": FSM_VERSION,
        "capabilities": capabilities()}))
    registry.handle_message("ssm/agents/esp32_desk/status", "offline")
    csrf = await login_admin(client)
    monkeypatch.setattr(intents, "begin_user_goal", lambda *_: pytest.fail("started an offline goal"))
    response = await client.post("/api/commands/esp32_desk_led", headers=csrf,
        json={"action": "chat", "params": {"message": "你好"}})
    assert (response.status_code, response.json()["detail"]) == (409, "device_offline")
    assert not api_env[1].messages
