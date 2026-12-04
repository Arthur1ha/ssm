"""Goal stop ends only attributable continuing lamp output, without hardware."""

import time

import pytest

from cloud.api.stop_devices import _stop_lamps
from cloud.esp32 import physical_tasks
from cloud.esp32.capability_chain_checks import card, UNIT
from cloud.esp32.state import ESP32State
from cloud.space.execution import ExecutionContext
from cloud.space.user_goals import get_goal_registry, GoalSuperseded


@pytest.fixture
def stopped_goal(monkeypatch, tmp_path):
    from cloud.api import main, intents
    monkeypatch.setenv("SSM_USER_GOALS_DIR", str(tmp_path / "goals"))
    monkeypatch.setattr(physical_tasks, "PHYSICAL_TASKS_DIR", tmp_path / "physical")
    state = ESP32State()
    state.on_agent_msg(UNIT, "state", {"ism": "BLINKING"})
    monkeypatch.setattr(main, "_esp32_state", state)
    monkeypatch.setattr(intents, "_configured_card", lambda _: card())
    calls = []

    def dispatch(uid, action, params, session, *, source, task_id):
        calls.append((uid, action, task_id))
        state.store_task_result(task_id, {"result": "ok", "task_id": task_id})
        return task_id

    monkeypatch.setattr(intents, "_dispatch_mqtt_task", dispatch)
    goals = get_goal_registry()
    old = goals.advance("session", "original")
    new = goals.advance("session", "stop")
    context = ExecutionContext("session", "visitor", False,
        expires_at=int(time.time()) + 60, goal_revision=new)
    return context, old, calls


def reserve(action, revision, *, task_id="original", count=0, result=None):
    physical_tasks.reserve(task_id, unit_id=UNIT, session_id="session", action=action,
        params={"count": count} if action == "BLINK" else {},
        origin_kind="user_delegated", training={"goal_revision": revision})
    if result:
        physical_tasks.record_result(task_id, UNIT, result)


@pytest.mark.parametrize("result", [None, {"result": "ok"}])
def test_stop_ends_original_continuous_blink_once(stopped_goal, result):
    context, old, calls = stopped_goal
    reserve("BLINK", old, result=result)
    receipts = _stop_lamps(context, old)
    assert receipts[UNIT]["physical_stop"] == "confirmed"
    assert calls[0][1] == "TURN_OFF"
    assert _stop_lamps(context, old) == {}
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["steady", "other_goal", "finished_finite"])
def test_stop_preserves_unrelated_or_completed_output(stopped_goal, case):
    context, old, calls = stopped_goal
    reserve("SET_STEADY" if case == "steady" else "BLINK",
            old + 1 if case == "other_goal" else old,
            count=3 if case == "finished_finite" else 0,
            result={"result": "ok"})
    assert _stop_lamps(context, old) == {}
    assert calls == []


def test_new_output_between_lookup_and_dispatch_is_not_stopped(stopped_goal, monkeypatch):
    from cloud.esp32 import tool_executor
    context, old, calls = stopped_goal
    reserve("BLINK", old)
    execute = tool_executor.execute_physical

    def raced(**kwargs):
        reserve("SET_STEADY", context.goal_revision, task_id="new_output")
        return execute(**kwargs)

    monkeypatch.setattr(tool_executor, "execute_physical", raced)
    assert _stop_lamps(context, old)[UNIT]["physical_stop"] == "not_required"
    assert calls == []


def test_new_goal_revokes_late_stop_dispatch(stopped_goal):
    context, old, calls = stopped_goal
    reserve("BLINK", old)
    get_goal_registry().advance("session", "new_request")
    with pytest.raises(GoalSuperseded):
        _stop_lamps(context, old)
    assert calls == []


def test_offline_lamp_does_not_claim_stopped(stopped_goal, monkeypatch):
    from cloud.api import intents
    context, old, calls = stopped_goal
    reserve("BLINK", old)
    monkeypatch.setattr(intents, "_configured_card", lambda _: card() | {"online": False})
    assert _stop_lamps(context, old)[UNIT]["physical_stop"] == "unknown"
    assert calls == []
