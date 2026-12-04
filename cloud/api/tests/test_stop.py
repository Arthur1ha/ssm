import asyncio
from unittest.mock import AsyncMock

import pytest

from cloud.api import activity, intents, stop_devices
from cloud.space.user_goals import GoalRegistry, GoalSuperseded, get_goal_registry, run_for_goal

from .conftest import login_admin


def test_stop_identity_is_idempotent_and_cannot_revoke_new_goal(tmp_path):
    goals = GoalRegistry(tmp_path)
    old = goals.advance("owner", "old")
    assert goals.stop("other", "old", old)["result"] == "superseded"
    assert goals.is_current(old)
    receipt = goals.stop("owner", "old", old)
    assert not goals.is_current(old)
    newer = goals.advance("owner", "new")
    assert goals.stop("owner", "new", old)["result"] == "superseded"
    assert goals.stop("owner", "old", newer)["result"] == "superseded"
    assert goals.stop("owner", "old") == {**receipt, "duplicate": True}
    assert goals.stop("owner", revision=old)["duplicate"]
    assert goals.is_current(newer)
    with pytest.raises(GoalSuperseded):
        goals.advance("owner", "old")


def test_stop_before_request_arrives_and_bound_clarification(tmp_path):
    goals = GoalRegistry(tmp_path)
    original = goals.advance("owner", "original")
    goals.stop("owner", "future")
    with pytest.raises(GoalSuperseded):
        goals.advance("owner", "future")
    assert goals.is_current(original)
    goals.bind_request("owner", "answer", original)
    assert goals.stop("owner", "answer")["goal_revision"] == original
    with pytest.raises(GoalSuperseded):
        goals.check(original)


@pytest.mark.asyncio
async def test_delayed_stop_does_not_end_new_activity(monkeypatch, tmp_path):
    monkeypatch.setenv("SSM_USER_GOALS_DIR", str(tmp_path / "goals"))
    goals = get_goal_registry()
    revision = goals.advance("session", "old-stop")
    store = AsyncMock()
    monkeypatch.setattr(activity, "get_activity_store", lambda: store)
    async with activity._transition_lock:
        task = asyncio.create_task(activity.user_intervention(goal_revision=revision))
        await asyncio.sleep(0)
        newer = goals.advance("session", "new")
    with pytest.raises(GoalSuperseded):
        await task
    store.note_user_intervention.assert_not_called()
    assert goals.is_current(newer)


@pytest.fixture
def cleanup(monkeypatch, tmp_path):
    monkeypatch.setenv("SSM_CHECKPOINT_DIR", str(tmp_path / "checkpoints"))
    monkeypatch.setattr(activity, "user_intervention", AsyncMock(return_value=1))
    monkeypatch.setattr("cloud.go2.service.prepare_user_goal",
                        AsyncMock(return_value={"result": "ok", "physical_stop": "not_required"}))
    helper = AsyncMock(return_value={"physical_stop": "unknown", "devices": {}})
    monkeypatch.setattr(stop_devices, "stop_goal_devices", helper)
    return helper


@pytest.mark.asyncio
async def test_api_stop_cancels_waiter_and_preserves_unknown_stop(client, cleanup):
    csrf = await login_admin(client)
    accepted = await client.post("/api/intents", headers=csrf,
                                 json={"text": "hello", "request_id": "request-one"})
    assert accepted.status_code == 202
    revision = accepted.json()["goal_revision"]
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def pending():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    task = asyncio.create_task(run_for_goal(pending(), revision))
    await entered.wait()
    stopped = await client.post("/api/intents/stop", headers=csrf,
                                json={"request_id": "request-one"})
    assert stopped.json()["result"] == "cancelled"
    assert stopped.json()["physical_stop"] == "unknown"
    with pytest.raises(GoalSuperseded):
        await asyncio.wait_for(task, 2)
    assert cancelled.is_set()
    again = await client.post("/api/intents/stop", headers=csrf,
                              json={"request_id": "request-one"})
    assert again.json()["physical_stop"] == "unknown"
    cleanup.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_early_stop_blocks_late_intent_and_requires_csrf(client, api_env, cleanup):
    csrf = await login_admin(client)
    assert (await client.post("/api/intents/stop", json={"request_id": "late"})).status_code == 403
    response = await client.post("/api/intents/stop", headers=csrf, json={"request_id": "late"})
    assert response.json()["physical_stop"] == "not_required"
    before = len(api_env[1].messages)
    late = await client.post("/api/intents", headers=csrf, json={"text": "hello", "request_id": "late"})
    assert late.status_code == 409
    assert len(api_env[1].messages) == before
    cleanup.assert_not_awaited()


@pytest.mark.asyncio
async def test_activity_failure_does_not_skip_physical_stop(client, cleanup, monkeypatch):
    csrf = await login_admin(client)
    await client.post("/api/intents", headers=csrf, json={"text": "hello", "request_id": "one"})
    monkeypatch.setattr(activity, "user_intervention", AsyncMock(side_effect=RuntimeError("offline")))
    stopped = await client.post("/api/intents/stop", headers=csrf, json={"request_id": "one"})
    assert stopped.json()["error"] == "activity_stop_unconfirmed"
    assert stopped.json()["physical_stop"] == "unknown"
    cleanup.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_stop_cleanup_survives_caller_cancellation(monkeypatch, tmp_path):
    monkeypatch.setenv("SSM_USER_GOALS_DIR", str(tmp_path / "goals"))
    goals = get_goal_registry()
    goals.advance("session", "request")
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def physical(*args):
        entered.set()
        await release.wait()
        finished.set()
        return {"physical_stop": "confirmed"}

    monkeypatch.setattr(activity, "user_intervention", AsyncMock(return_value=1))
    monkeypatch.setattr(stop_devices, "stop_goal_devices", physical)
    caller = asyncio.create_task(intents.stop_intent(intents.StopRequest(request_id="request"),
        {"session_id": "session", "actor": "admin", "expires_at": 9999999999}))
    await entered.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await asyncio.wait_for(finished.wait(), 2)
    await asyncio.sleep(0)
    assert goals.stop("session", "request")["physical_stop"] == "confirmed"
