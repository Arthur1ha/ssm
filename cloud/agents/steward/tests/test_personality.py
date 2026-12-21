"""The migrated steward reads the administrator's existing profile file."""

from cloud.agents.steward.personality import profile as migrated
from cloud.agents.steward.personality import profile as api_profile


def test_shared_profile_path_and_immediate_admin_edit(monkeypatch, tmp_path):
    assert migrated.PROFILE_FILE == api_profile.PROFILE_FILE
    isolated = tmp_path / "profile.json"
    monkeypatch.setattr(migrated._store, "path", isolated)
    monkeypatch.setattr(api_profile._store, "path", isolated)
    before = migrated.get_profile()
    changed = api_profile.update_profile(
        {"revision": before["revision"], "prompt": "管理员刚修改的管家声音"},
        {"actor": "admin", "persist": True},
    )
    after = migrated.get_profile()
    assert after["prompt"] == "管理员刚修改的管家声音"
    assert after["revision"] == changed["revision"]


def test_steward_chat_uses_card_and_optional_peer_names(tmp_path, monkeypatch):
    import json
    import sys
    import time
    from cloud.agents.common.runner import GraphRun
    from cloud.agents.steward import prompts
    from cloud.personality import names

    monkeypatch.setenv("SSM_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(migrated._store, "path", tmp_path / "profile.json")
    monkeypatch.setattr(prompts, "emit_agent_event", lambda *a, **k: None)
    for role in ("lamp", "go2"):
        monkeypatch.setitem(sys.modules, f"cloud.agents.{role}.personality.profile", None)
    lamp, dog = tmp_path / "lamp.json", tmp_path / "go2.json"
    monkeypatch.setitem(names.PROFILES, "esp32_desk_led", (lamp, "灯"))
    monkeypatch.setitem(names.PROFILES, "go2", (dog, "狗"))
    lamp.write_text("malformed")
    dog.write_text(json.dumps({"agent_id": "go2", "name": "小黑", "prompt": "private-peer"}))
    space = {"peers": [{"unit_id": "esp32_desk_led", "name": "桌灯", "skills": [{"id": "light"}]},
                       {"unit_id": "go2", "name": "Go2"}], "environment": [{"unit_id": "sensor"}]}
    for peer in space["peers"]:
        peer["name"] = names.display_name(peer["unit_id"], peer["name"])
    monkeypatch.setattr(prompts, "get_space_context", lambda **kwargs: space)
    current = GraphRun("test", "session", "你是谁", time.time() + 10, agent_id="cloud_orchestrator")
    messages = prompts.build_messages(current)
    data = json.loads(messages[1].content.split("\n", 1)[1])
    assert data["space"] == space
    assert "agent_names_by_id" not in data
    assert {peer["unit_id"]: peer["name"] for peer in data["space"]["peers"]} == {
        "go2": "小黑", "esp32_desk_led": "桌灯"}
    assert "private-peer" not in str(messages)
    assert "graph.decisions" not in messages[0].content
