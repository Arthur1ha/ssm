"""Recover only the public reply belonging to this authenticated page submission."""
import json
from unittest.mock import AsyncMock

import pytest

from cloud.agents.common.runner import GraphRun
from cloud.orchestrator import tools
from cloud.orchestrator.trusted_context import parse_trusted_intent
from cloud.space.user_goals import get_goal_registry
from .conftest import login_admin


@pytest.mark.parametrize("kind", ["agent_reply", "reply_error"])
async def test_retrieve_original_submission_without_mqtt_or_reexecution(client, api_env, monkeypatch, kind):
    _, mqtt = api_env
    monkeypatch.setattr("cloud.go2.service.prepare_user_goal", AsyncMock(return_value={}))
    monkeypatch.setattr("cloud.api.activity.user_intervention", AsyncMock(return_value=1))
    monkeypatch.setattr("cloud.api.intents.emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr(tools, "_mqtt", None)
    headers = {**await login_admin(client), "X-SSM-Chat-Id": "a" * 32}
    data = {"text": "你是谁", "request_id": "req"}
    url = "/api/intents/req"
    assert (await client.get(url, headers=headers)).status_code == 404
    posted = await client.post("/api/intents", json=data, headers=headers)
    assert posted.status_code == 202
    accepted = posted.json()
    trusted = parse_trusted_intent(json.loads(mqtt.messages[-1][1]), accepted["session_id"])
    assert trusted["deadline"] == accepted["deadline"]
    assert 290 < accepted["deadline"] - accepted["server_time"] <= 300
    assert (await client.post("/api/intents", json=data, headers=headers)).status_code == 409
    assert (await client.get(url, headers=headers)).json()["result"] == "pending"

    def deliver(submission, message, event_id):
        tools.do_publish_ui_event(accepted["session_id"], kind, run_id="req",
            trace_id=accepted["trace_id"], text=message, event_id=event_id, submission_id=submission,
            status="ok" if kind == "agent_reply" else "error", goal_revision=accepted["goal_revision"],
            private="hidden")

    deliver("req", "原始回复", "reply_1")
    deliver("req", "重复消息", "reply_2")
    response = await client.get(url, headers=headers)
    assert response.headers["cache-control"] == "no-store"
    receipt = response.json()["reply"]
    assert receipt["event_id"] == "reply_1" and receipt["text"] == "原始回复"
    assert receipt["type"] == kind and "private" not in receipt
    assert (await client.get(url, headers={"X-SSM-Chat-Id": "b" * 32})).status_code == 404
    assert len(mqtt.messages) == 1

    monkeypatch.setattr("cloud.agents.common.views.load_run", lambda *args:
        GraphRun("req", accepted["session_id"], "原问题", accepted["deadline"],
                 trace_id=accepted["trace_id"], status="needs_clarification",
                 goal_revision=accepted["goal_revision"]))
    resume = await client.post("/api/intents", headers=headers, json={
        "request_id": "answer", "resume_run_id": "req", "text": "继续"})
    assert resume.json()["deadline"] == accepted["deadline"]
    assert (await client.get("/api/intents/answer", headers=headers)).json()["result"] == "pending"
    deliver("answer", "续接回复", "reply_3")
    assert (await client.get("/api/intents/answer", headers=headers)).json()["reply"]["event_id"] == "reply_3"
    get_goal_registry().advance("another", "new")
    assert (await client.get(url, headers=headers)).json() == {"result": "superseded", "event_id": "req"}
    assert len(mqtt.messages) == 2
