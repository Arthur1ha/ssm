"""Replay the roster question through MQTT snapshots, role context and both tools."""

import json
import time
from types import SimpleNamespace

import pytest

from cloud.agents.common.runner import GraphRun
from cloud.agents.steward import prompts, tools
from cloud.agents.steward.personality import profile
from cloud.cards.registry import CardRegistry, device_online
from cloud.orchestrator.card import build_card
from cloud.peers.messaging import AgentMessenger
from cloud.personality import names

STEWARD = "cloud_orchestrator"
LAMP = "esp32_desk_led"


@pytest.mark.parametrize("service,state,expected", [
    (True, {"connected": True, "ts": 999}, True),
    (True, {"connected": False, "ts": 999}, False),
    (False, {"connected": True, "ts": 999}, False),
    (True, {"connected": True, "ts": 900}, False),
    (True, {"connected": "false", "ts": 999}, False),
    (True, {}, False),
])
def test_connection_requires_current_boolean(service, state, expected):
    card = {"online": service, "state": state, "state_machine": {"connection_field": "connected"}}
    assert device_online(card, 1000) is expected


@pytest.mark.asyncio
async def test_only_steward_online_in_prompt_evidence_and_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(prompts, "emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr(profile._store, "path", tmp_path / STEWARD)
    for uid, name in [(STEWARD, "总管家"), ("go2", "呆呆狗"), (LAMP, "皮皮灯")]:
        monkeypatch.setitem(names.PROFILES, uid, (tmp_path / uid, name))
    profile.update_profile({"revision": profile.get_profile()["revision"], "name": "总管家"},
                           {"actor": "admin", "persist": True})
    space = SimpleNamespace(get_space=lambda: {"device_ids": ["go2", "esp32_desk"]})
    monkeypatch.setattr("cloud.space.registry._registry", space)
    monkeypatch.setattr("cloud.space.context.get_constraint_store", lambda: SimpleNamespace(
        list_for=lambda *a, **k: []))
    monkeypatch.setattr("cloud.space.context.get_activity_store", lambda: SimpleNamespace(
        current=lambda **k: None))
    registry = CardRegistry()
    registry._cards = {
        STEWARD: build_card(STEWARD),
        "go2": {"unit_id": "go2", "device_id": "go2", "agent_type": "robot",
                "name": "Go2 机器狗", "state_machine": {"connection_field": "connected"}},
        LAMP: {"unit_id": LAMP, "device_id": "esp32_desk", "agent_type": "actuator"},
        "other": {"unit_id": "other", "device_id": "other", "agent_type": "actuator"},
    }
    for uid in (STEWARD, "go2", "other"):
        registry.handle_message(f"ssm/agents/{uid}/status", "online")
    registry.handle_message("ssm/agents/esp32_desk/status", "offline")
    registry.handle_message(f"ssm/agents/{STEWARD}/state", '{"ism":"ACTIVE"}')
    registry.handle_message("ssm/agents/go2/state", '{"connected":false,"connection_state":"offline"}')
    monkeypatch.setattr(tools.transport, "_registry", registry)
    monkeypatch.setattr(tools.transport, "_state", None)
    run = GraphRun("test", "session", "目前谁在线？", time.time() + 10, agent_id=STEWARD)
    messages = prompts.build_messages(run)
    data = json.loads(messages[1].content.split("\n", 1)[1])
    execute = tools.make_executor(run, {"space_id": "main"})
    context = (await execute("get_space_context", {}, "context"))["space"]
    agents = (await execute("list_agents", {}, "agents"))["agents"]
    assert "agent_names_by_id" not in data
    assert "service_online" not in str(messages)
    assert data["agent_context"]["identity"]["online"] is True
    assert {row["name"]: row["online"] for row in data["space"]["peers"]} == {
        "呆呆狗": False, "皮皮灯": False}
    assert all("params_schema" not in str(rows) for rows in [data["space"]["peers"], agents])
    details = (await execute("list_agents", {"unit_id": STEWARD}, "selected"))["agents"]
    assert len(details) == 1 and details[0]["skills"][0]["params_schema"]
    assert "services" not in details[0]
    assert not (await execute("list_agents", {"unit_id": "other"}, "hidden"))["agents"]
    for rows in [context["peers"], agents]:
        assert {row["name"]: row["online"] for row in rows} == {
            "总管家": True, "呆呆狗": False, "皮皮灯": False}
    evidence = [row["summary"] for row in context["decision_evidence"]]
    assert any("呆呆狗离线" in line for line in evidence)
    assert any("总管家在线" in line for line in evidence)
    assert "灯光状态" not in str(evidence)
    assert "云端编排器" not in str(messages)
    assert registry.get_card("go2")["service_online"] is True
    assert registry.get_card("go2")["online"] is False
    messenger = AgentMessenger(None, registry, space, {LAMP}, lambda _: None)
    try:
        assert not messenger._allowed(LAMP, "go2")
        assert messenger._allowed(LAMP, "go2", receipt=True)
    finally:
        messenger.close()
