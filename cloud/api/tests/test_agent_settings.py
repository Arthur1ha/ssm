"""Administrator agent editing uses the existing role stores and trusted scope."""

import json

import httpx
import pytest

from cloud.api import personality
from cloud.api.tests.conftest import login_admin
from cloud.agents.common.agent_context import CONTEXT_GUIDANCE, build_agent_context
from cloud.agents.common.memory import long_term_context, remember
from cloud.space.execution import ExecutionContext


@pytest.fixture
def agent_settings(app, monkeypatch, tmp_path):
    app.include_router(personality.router)
    monkeypatch.setenv("SSM_MEMORY_DIR", str(tmp_path / "memory"))
    modules = {agent_id: personality._module(agent_id) for agent_id in
               ("go2", "esp32_desk_led", "cloud_orchestrator")}
    for agent_id, module in modules.items():
        monkeypatch.setattr(module._store, "path", tmp_path / agent_id / "profile.json")
    return modules


@pytest.mark.asyncio
async def test_profile_edits_require_admin_csrf_and_bind_autonomy_to_role_context(
        client, app, api_env, agent_settings):
    url = "/api/agents/cloud_orchestrator/personality"
    assert (await client.get(url)).status_code == 401
    headers = await login_admin(client)
    original = (await client.get(url)).json()
    payload = {"revision": original["revision"], "autonomy_prompt": "有歧义时优先利用可靠上下文。"}
    assert (await client.put(url, json=payload)).status_code == 403
    saved = await client.put(url, json=payload, headers=headers)
    assert saved.status_code == 200, saved.text
    profile = saved.json()
    assert profile["revision"] == original["revision"] + 1
    assert profile["prompt"] == original["prompt"]
    assert profile["autonomy_prompt"] == payload["autonomy_prompt"]
    assert profile["trait_specs"]["warmth"]["category"] == "profile"
    assert profile["trait_specs"]["clarification_tendency"]["category"] == "autonomy"
    context = ExecutionContext("request", "visitor", False)
    projected = build_agent_context("steward", profile=profile, execution_context=context)
    assert projected["identity"]["autonomy_prompt"] == payload["autonomy_prompt"]
    assert (context.actor, context.persist) == ("visitor", False)
    assert "不启动活动、不授予权限" in CONTEXT_GUIDANCE
    assert (await client.put(url, json=payload, headers=headers)).status_code == 409
    assert (await client.put(url, json={**payload, "autonomy_prompt": "x" * 4001},
                             headers=headers)).status_code == 422
    assert (await client.put(url, json={"revision": profile["revision"],
        "growth": {"enabled": True, "locked_traits": []}}, headers=headers)).status_code == 400

    share_id = api_env[0].get_space()["invite"]["share_id"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://testserver") as visitor:
        assert (await visitor.post("/api/visitor/session", json={"token": share_id})).status_code == 200
        assert (await visitor.get(url)).status_code == 403
        assert (await visitor.get("/api/agents/go2/memory")).status_code == 403
        assert (await visitor.get("/api/agents/go2/growth")).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_id,role", [
    ("go2", "go2"), ("esp32_desk_led", "lamp"), ("cloud_orchestrator", "steward")])
async def test_memory_management_corrects_and_retracts_without_losing_history(
        client, agent_settings, tmp_path, agent_id, role):
    url = f"/api/agents/{agent_id}/memory"
    assert (await client.get(url)).status_code == 401
    headers = await login_admin(client)
    assert (await client.get(url)).json()["entries"] == []
    payload = {"revision": 0, "content": "我平时喜欢安静。", "kind": "preference"}
    assert (await client.post(url, json=payload)).status_code == 403
    assert (await client.post(url, json={**payload, "source": {"run_id": "forged"}},
                              headers=headers)).status_code == 422
    result = await client.post(url, json=payload, headers=headers)
    assert result.status_code == 200, result.text
    created = result.json()
    entry = created["memory"]["entries"][0]
    assert entry["source"]["run_id"].startswith("memory_edit_")
    assert entry["source"]["user_text"] == payload["content"]
    assert "user_text" not in long_term_context(role)["entries"][0]["source"]
    for other in {"go2", "lamp", "steward"} - {role}:
        assert long_term_context(other)["entries"] == []

    edited = await client.put(url + "/" + entry["key"], json={
        "revision": 1, "content": "我喜欢适度交流。", "kind": "preference"}, headers=headers)
    assert edited.status_code == 200, edited.text
    assert edited.json()["memory"]["entries"][0]["created_at"] == entry["created_at"]
    assert (await client.put(url + "/" + entry["key"], json={
        "revision": 1, "content": "过时的输入。", "kind": "fact"}, headers=headers)).status_code == 409
    removed = await client.request("DELETE", url + "/" + entry["key"],
                                   json={"revision": 2}, headers=headers)
    assert removed.status_code == 200, removed.text
    assert removed.json()["memory"]["entries"] == []
    assert entry["key"] in long_term_context(role)["retracted_keys"]
    on_disk = json.loads((tmp_path / "memory" / "main" / f"{role}.json").read_text())
    assert [row["operation"] for row in on_disk["history"]] == ["remember", "remember", "forget"]
    assert on_disk["history"][0]["entry"]["content"] == payload["content"]


@pytest.mark.asyncio
async def test_memory_editor_cannot_overwrite_a_native_tool_change(client, agent_settings):
    headers = await login_admin(client)
    remember("go2", key="quiet", content="偏好安静", source={"run_id": "tool-1", "user_text": "记住我喜欢安静"})
    snapshot = (await client.get("/api/agents/go2/memory")).json()
    remember("go2", key="quiet", content="偏好适度交流", source={"run_id": "tool-2", "user_text": "更正刚才的偏好"})
    result = await client.put("/api/agents/go2/memory/quiet", json={
        "revision": snapshot["revision"], "content": "旧窗口覆盖", "kind": "preference"}, headers=headers)
    assert result.status_code == 409
    assert long_term_context("go2")["entries"][0]["content"] == "偏好适度交流"


@pytest.mark.asyncio
async def test_expiry_waiting_for_memory_lock_prevents_write(client, agent_settings, monkeypatch):
    headers = await login_admin(client)
    monkeypatch.setattr(personality, "session_is_active", lambda _session: False)
    result = await client.post("/api/agents/go2/memory", json={
        "revision": 0, "content": "不会保存", "kind": "fact"}, headers=headers)
    assert result.status_code == 401
    assert long_term_context("go2")["entries"] == []


@pytest.mark.asyncio
async def test_growth_settings_and_records_reflect_actual_commits(client, agent_settings):
    headers = await login_admin(client)
    go2 = agent_settings["go2"]
    original = (await client.get("/api/agents/go2/personality")).json()
    assert original["growth_supported"] is True
    saved = await client.put("/api/agents/go2/personality", json={
        "revision": original["revision"], "growth": {"enabled": True, "locked_traits": ["curiosity"]}},
        headers=headers)
    assert saved.status_code == 200, saved.text
    current = saved.json()
    updated = go2.evolve_profile({"curiosity": 5, "extraversion": -2, "boldness": 0},
        "2026-12-08", expected_revision=current["revision"], source_summary="用户明确希望交流更克制。")
    assert updated["traits"]["curiosity"] == original["traits"]["curiosity"]
    growth = (await client.get("/api/agents/go2/growth")).json()
    assert growth["last_evolved"] == "2026-12-08"
    record = growth["records"][0]
    assert record["source_summary"] == "用户明确希望交流更克制。"
    assert record["changes"] == [{"key": "extraversion", "before": 80, "after": 78}]
    assert record["revision"] == updated["revision"]
    again = go2.evolve_profile({"extraversion": 5}, "2026-12-08")
    assert again["evolution_status"] == "existing"
    assert len((await client.get("/api/agents/go2/growth")).json()["records"]) == 1
    for agent_id in ("cloud_orchestrator", "esp32_desk_led"):
        assert (await client.get(f"/api/agents/{agent_id}/growth")).json() == {
            "supported": False, "records": [], "last_evolved": None}
    assert (await client.get("/api/agents/unknown/growth")).status_code == 404
