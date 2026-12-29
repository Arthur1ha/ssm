"""Editing game feedback cannot dispatch or save a device command."""
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage

from cloud.agents.go2 import graph
from cloud.agents.go2.tests.test_graph_entry import ScriptedModel, entry
from cloud.api import game_preview as preview
from cloud.peers.games.role_graph import DECISION_TOOL


@pytest.fixture
def draft(monkeypatch):
    settings = {"gestures": {"Sit": "坐下"}, "can_edit": True, "revision": 2}
    monkeypatch.setattr(preview, "get_rps_settings", lambda session: settings)
    request = preview.GamePreviewRequest(unit_id="go2", expected_revision=2, winner="lamp",
        branches={"go2": None, "lamp": None}, message="这里改成坐下")
    session = {"actor": "admin", "space_id": "main", "expires_at": time.time()+90}
    return request, session, settings


@pytest.mark.asyncio
async def test_draft_only_exposes_submission_tool(entry, draft, monkeypatch):
    request, session, _ = draft
    answer = {"branches": {"go2": None, "lamp": [
        {"unit_id": "go2", "action": "go2_sport", "params": {"cmd": "Sit"}}]},
        "speech": "灯赢时坐下。"}
    model = ScriptedModel([AIMessage(content="", tool_calls=[
        {"name": DECISION_TOOL, "id": "draft", "args": {"go2": "keep", "lamp": answer["branches"]["lamp"], "speech": answer["speech"]}}])])
    monkeypatch.setattr(graph, "get_text_llm", lambda: model)
    monkeypatch.setattr(graph, "go2_messages", lambda run, **kw: [HumanMessage(content=run.goal)])
    monkeypatch.setattr(graph, "runtime_for", lambda _: None)
    monkeypatch.setattr(graph, "go2", SimpleNamespace(is_connected=True))
    execute = AsyncMock()
    monkeypatch.setattr(graph, "execute_tool", execute)
    assert await preview.preview_rps(request, session) == answer
    assert [t["function"]["name"] for t in model.bound_tools] == [DECISION_TOOL]
    assert any(request.message in str(m.content) for m in model.inputs[0])
    assert request.branches.lamp is None
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_draft_cannot_replace_newer_version(draft, monkeypatch):
    request, session, settings = draft
    async def edit(*args, **kwargs):
        settings["revision"] += 1
        return {"branches": request.branches.model_dump(), "speech": ""}
    monkeypatch.setattr(preview, "decide", edit)
    with pytest.raises(HTTPException) as exc:
        await preview.preview_rps(request, session)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_preview_requires_authority_and_checks_returned_commands(draft, monkeypatch):
    request, session, settings = draft
    edit = AsyncMock(return_value={"go2": "keep", "lamp": [
        {"unit_id": "go2", "action": "go2_sport", "params": {"cmd": "Hello"}}], "speech": ""})
    monkeypatch.setattr(preview, "decide", edit)
    with pytest.raises(HTTPException) as exc:
        await preview.preview_rps(request, {**session, "actor": "guest"})
    assert exc.value.status_code == 403
    edit.assert_not_awaited()
    with pytest.raises(HTTPException) as exc:
        await preview.preview_rps(request, session)
    assert exc.value.status_code == 422
