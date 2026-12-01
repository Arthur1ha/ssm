import pytest
import time

from cloud.esp32 import physical_tasks
from cloud.esp32.tool_executor import execute_physical
from cloud.space.execution import ExecutionContext


def test_reservation_survives_reload_and_never_republishes(monkeypatch, tmp_path):
    monkeypatch.setattr(physical_tasks, "PHYSICAL_TASKS_DIR", tmp_path)
    task_id = physical_tasks.stable_task_id("esp32_desk_led", "run_1", "step_1")
    assert task_id == physical_tasks.stable_task_id("esp32_desk_led", "run_1", "step_1")
    kwargs = dict(unit_id="esp32_desk_led", session_id="session_1",
                  action="SET_STEADY", params={})
    assert physical_tasks.reserve(task_id, **kwargs)
    assert not physical_tasks.reserve(task_id, **kwargs)
    assert physical_tasks.get(task_id, unit_id="esp32_desk_led",
                              session_id="session_1")["result"] == "unknown"
    with pytest.raises(ValueError, match="physical_task_id_conflict"):
        physical_tasks.reserve(task_id, **{**kwargs, "params": {"state": "OFF"}})
    assert physical_tasks.record_result(task_id, "esp32_desk_led",
                                        {"result": "ok", "task_id": task_id})
    assert physical_tasks.get(task_id, unit_id="esp32_desk_led",
                              session_id="session_1")["result"] == "ok"
    assert physical_tasks.get(task_id, unit_id="esp32_desk_led",
                              session_id="another") is None


def test_recovery_queries_reserved_id_without_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(physical_tasks, "PHYSICAL_TASKS_DIR", tmp_path)
    task_id = physical_tasks.stable_task_id("esp32_desk_led", "run_2", "step_1")
    physical_tasks.reserve(task_id, unit_id="esp32_desk_led", session_id="session_2",
                           action="SET_STEADY", params={},
                           origin_kind="user_delegated")
    context = ExecutionContext("session_2", "admin", True, "main",
                               "user_delegated", int(time.time()) + 100)
    def dispatch(*_args, **_kwargs):
        raise AssertionError("must not republish")
    result = execute_physical(state=None, unit_id="esp32_desk_led", action="SET_STEADY",
                              params={}, context=context, dispatch=dispatch,
                              task_id=task_id)
    assert result["result"] == "unknown"
    physical_tasks.record_result(task_id, "esp32_desk_led",
                                 {"result": "ok", "task_id": task_id})
    result = execute_physical(state=None, unit_id="esp32_desk_led", action="SET_STEADY",
                              params={}, context=context, dispatch=dispatch,
                              task_id=task_id)
    assert result["result"] == "ok"


@pytest.mark.parametrize("action,params", [
    ("SET_STATE", {"state": "ON"}),
    ("SET_COLOR", {"r": 20, "g": 30, "b": 40}),
])
@pytest.mark.parametrize("status", ["ok", "unknown"])
def test_retired_action_recovery_reads_only_the_original_record(monkeypatch, tmp_path, action, params, status):
    monkeypatch.setattr(physical_tasks, "PHYSICAL_TASKS_DIR", tmp_path)
    task_id = physical_tasks.stable_task_id("esp32_desk_led", "old_run", "old_step")
    physical_tasks.reserve(task_id, unit_id="esp32_desk_led", session_id="old_session",
                           action=action, params=params, origin_kind="user_delegated")
    if status == "ok":
        physical_tasks.record_result(task_id, "esp32_desk_led", {"result": "ok", "task_id": task_id})
    context = ExecutionContext("old_session", "admin", True, "main",
                               "user_delegated", int(time.time()) + 100)
    monkeypatch.setattr(physical_tasks, "reserve", lambda *_a, **_k: pytest.fail("must not reserve"))
    result = execute_physical(state=None, unit_id="esp32_desk_led", action=action,
        params=params, context=context, task_id=task_id,
        dispatch=lambda *_a, **_k: pytest.fail("must not republish"))
    assert result["result"] == status
    assert result["task_id"] == task_id and result["action"] == action
    for changed in ({"params": {}}, {"unit_id": "other_lamp"},
                    {"context": ExecutionContext("another_session", "admin", True, "main",
                        "user_delegated", int(time.time()) + 100)}):
        result = execute_physical(**{**dict(state=None, unit_id="esp32_desk_led", action=action,
            params=params, context=context, task_id=task_id,
            dispatch=lambda *_a, **_k: pytest.fail("must not republish")), **changed})
        assert result["result"] == "rejected" and result["error"] == "physical_task_id_conflict"


@pytest.mark.parametrize("action", ["SET_STATE", "SET_COLOR"])
@pytest.mark.parametrize("task_id", [None, "task_unknown"])
def test_retired_action_without_prior_record_cannot_reserve_or_dispatch(monkeypatch, tmp_path, action, task_id):
    monkeypatch.setattr(physical_tasks, "PHYSICAL_TASKS_DIR", tmp_path)
    monkeypatch.setattr(physical_tasks, "reserve", lambda *_a, **_k: pytest.fail("must not reserve"))
    context = ExecutionContext("session", "admin", True, "main",
                               "user_delegated", int(time.time()) + 100)
    result = execute_physical(state=None, unit_id="esp32_desk_led", action=action,
        params={}, context=context, task_id=task_id,
        dispatch=lambda *_a, **_k: pytest.fail("must not publish"))
    assert result == {"result": "rejected", "error": "invalid_lamp_action"}
    assert list(tmp_path.glob("*.json")) == []
