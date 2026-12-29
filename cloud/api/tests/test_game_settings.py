"""Exercise both RPS branches through cookie auth and fixture MQTT Cards."""
import json

import pytest

from cloud.api.games import router
from cloud.peers.game_settings import GameSettingsError, load_rps
from edge.lamp_contract import FSM_VERSION, capabilities
from .conftest import login_admin

URL = "/api/games/rps_siege"
DEFAULT = {"go2": None, "lamp": None}


def dog(cmd):
    return {"unit_id": "go2", "action": "go2_sport", "params": {"cmd": cmd}}


def lamp(action, **params):
    return {"unit_id": "esp32_desk_led", "action": action, "params": params}


@pytest.fixture(autouse=True)
def game_cards(monkeypatch, tmp_path, app, connected_go2, api_env):
    monkeypatch.setenv("SSM_TRAINING_DIR", str(tmp_path / "training"))
    app.include_router(router)
    monkeypatch.setenv("SPACE_DATA_DIR", str(tmp_path))
    api_env[0].update_space(device_ids=["go2", "esp32_desk"])
    connected_go2.handle_message("ssm/agents/esp32_desk_led/manifest", json.dumps({
        "unit_id": "esp32_desk_led", "name": "灯", "agent_type": "actuator",
        "parent_id": "esp32_desk", "fsm_version": FSM_VERSION, "firmware_ver": "test",
        "capabilities": capabilities(),
    }))
    return connected_go2


async def test_shared_rps_settings(client, api_env):
    assert (await client.get(URL)).status_code == 401
    headers = await login_admin(client)
    response = await client.get(URL)
    assert response.status_code == 200
    snapshot = response.json()
    assert snapshot["revision"] == 0 and snapshot["branches"] == DEFAULT
    assert snapshot["can_edit"] and snapshot["gestures"]["Sit"] == "坐下"
    assert "Move" not in snapshot["gestures"]
    branches = {
        "go2": [dog("Dance1"), lamp("BLINK", r=1, g=2, b=3, count=3)],
        "lamp": [dog("Sit"), lamp("SET_STEADY", r=2, g=3, b=4, brightness=10),
                 dog("RiseSit"), dog("FingerHeart"), lamp("TURN_OFF")],
    }
    payload = {"expected_revision": 0, "branches": branches}
    assert (await client.put(URL, json=payload)).status_code == 403
    assert (await client.put(URL, headers=headers, json={**payload, "actor": "admin"})).status_code == 422
    saved = await client.put(URL, headers=headers, json=payload)
    assert saved.status_code == 200 and saved.json()["revision"] == 1
    assert (await client.get(URL)).json() == saved.json()
    assert load_rps() == {"game_id": "rps_siege", "revision": 1, "branches": branches}
    reset = {"expected_revision": 0, "branches": DEFAULT}
    assert (await client.put(URL, headers=headers, json=reset)).status_code == 409
    assert load_rps()["branches"] == branches
    reset["expected_revision"] = 1
    assert (await client.put(URL, headers=headers, json=reset)).status_code == 200
    assert load_rps()["branches"] == DEFAULT and load_rps()["revision"] == 2
    assert not api_env[1].messages


@pytest.mark.parametrize("steps", [
    [], [dog("Hello")] * 7, [dog("Move")], [dog("Sit"), dog("Hello")], [dog("RiseSit")],
    [lamp("TURN_OFF", r=1)], [lamp("BLINK", r=1, g=2, b=3, count=0)],
    [lamp("BLINK", r=0, g=0, b=0, count=1)], [lamp("BLINK", r=4, g=5, b=6, count=True)],
    [lamp("SET_STEADY", r=1, g=2, b=3)], [lamp("SET_STEADY", r=1, g=2, b=3, brightness=0)],
    [{**dog("Hello"), "unit_id": "esp32_desk_led"}], [lamp("TURN_OFF", final=True)],
])
async def test_invalid_branch_is_not_saved(client, steps):
    headers = await login_admin(client)
    result = await client.put(URL, headers=headers, json={
        "expected_revision": 0, "branches": {"go2": [dog("Hello")], "lamp": steps},
    })
    assert result.status_code == 422
    assert load_rps()["revision"] == 0


async def test_admission_and_card_checked_again_at_execution(client, game_cards, api_env):
    headers = await login_admin(client)
    payload = {"expected_revision": 0, "branches": {"go2": [dog("Hello")], "lamp": None}}
    assert (await client.put(URL, headers=headers, json=payload)).status_code == 200
    card = game_cards.get_static_card("go2")
    for region in card["state_machine"]["regions"]:
        for edge in region["transitions"]:
            if edge.get("action") == "Hello":
                edge["training_disabled"] = True
    game_cards.handle_message("ssm/agents/go2/card", json.dumps(card))
    assert "Hello" not in (await client.get(URL)).json()["gestures"]
    with pytest.raises(GameSettingsError, match="game_invalid_branches"):
        load_rps()
    payload["expected_revision"] = 1
    assert (await client.put(URL, headers=headers, json=payload)).status_code == 422
    api_env[0].update_space(device_ids=["go2"])
    assert (await client.get(URL)).status_code == 404
    assert (await client.put(URL, headers=headers, json=payload)).status_code == 404
    with pytest.raises(GameSettingsError, match="game_devices_unavailable"):
        load_rps()


async def test_corrupt_config_never_falls_back_to_default(client, tmp_path):
    headers = await login_admin(client)
    (tmp_path / "games").mkdir()
    path = tmp_path / "games" / "rps_siege.json"
    path.write_text("{")
    with pytest.raises(GameSettingsError, match="game_settings_unavailable"):
        load_rps()
    result = await client.put(URL, headers=headers, json={"expected_revision": 0, "branches": DEFAULT})
    assert result.status_code == 500 and path.read_text() == "{"


@pytest.mark.parametrize("as_graph", [False, True])
async def test_library_reference_resolves_only_current_device_behavior(client, game_cards, as_graph):
    from cloud.agents.common.training import store
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.agents.common.training.check_fixtures import person_greeting_fixture

    headers = await login_admin(client)
    record = person_greeting_fixture()["records"][0]
    record["capability_hash"] = catalog_for(game_cards.get_card("go2"))["hash"]
    record["definition"]["steps"] *= 2
    if as_graph:
        record["definition"]["graph"] = {
            "entry": "start", "terminals": ["done"],
            "nodes": [{"id": key, "field": "body_state", "value": "standing"} for key in ("start", "done")],
            "transitions": [{"id": "hello", "source": "start", "target": "done",
                             "steps": record["definition"].pop("steps")}]}
    key = record["teaching_id"]
    with store.partition_lock("go2", space_id="main", write=True) as data:
        data["records"][key] = record
    snapshot = (await client.get(URL)).json()
    assert [row["teaching_id"] for row in snapshot["behaviors"]] == [key]
    ref = {"unit_id": "go2", "teaching_id": key}
    payload = {"expected_revision": 0, "branches": {"go2": [ref], "lamp": None}}
    assert (await client.put(URL, headers=headers, json=payload)).status_code == 200
    live = load_rps()
    assert live["branches"]["go2"] == [ref]
    assert [step["params"] for step in live["behaviors"][0]["steps"]] == [{"cmd": "Hello"}]*2
    payload["expected_revision"] = 1
    ref["unit_id"] = "esp32_desk_led"
    assert (await client.put(URL, headers=headers, json=payload)).status_code == 422
    with store.partition_lock("go2", space_id="main", write=True) as data:
        data["records"][key]["desired_status"] = "disabled"
    with pytest.raises(GameSettingsError, match="game_behavior_unavailable"):
        load_rps()
