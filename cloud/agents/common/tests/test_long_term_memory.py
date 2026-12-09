"""Durable semantic memory stays separate from events and isolated by role."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json

import pytest

from cloud.agents.common.memory import forget, long_term_context, remember
from cloud.agents.common.memory import store
from cloud.storage.json_files import CorruptRecordError


@pytest.fixture(autouse=True)
def memory_root(tmp_path, monkeypatch):
    root = tmp_path / "semantic"
    monkeypatch.setenv("SSM_MEMORY_DIR", str(root))
    return root


def source(run="request-1", text="请记住，我喜欢安静。", **extra):
    return {"run_id": run, "user_text": text, "ts": 1700000000.0, **extra}


def test_empty_read_does_not_create_a_memory_record(memory_root):
    for role in ("go2", "lamp", "steward"):
        assert long_term_context(role) == {
            "status": "empty", "revision": 0, "namespace": ["main", role], "entries": []}
    assert not list(memory_root.rglob("*.json"))


def test_facts_survive_reads_and_namespace_isolation(memory_root):
    saved = remember("go2", key="quiet", content="用户喜欢安静。", source=source(step_id="native-1"))
    assert saved["result"] == "ok" and saved["revision"] == 1
    assert saved["entry"]["source"]["user_text"] == source()["user_text"]
    projection = long_term_context("go2")
    assert projection["status"] == "available"
    assert projection["entries"][0]["content"] == "用户喜欢安静。"
    assert projection["entries"][0]["source"] == {
        "run_id": "request-1", "ts": 1700000000.0, "step_id": "native-1"}
    assert long_term_context("lamp")["entries"] == []
    assert long_term_context("steward")["entries"] == []
    assert long_term_context("go2", "other-space")["entries"] == []
    # Caller mutation cannot affect the next role/model turn.
    projection["entries"][0]["content"] = "changed by consumer"
    assert long_term_context("go2")["entries"][0]["content"] == "用户喜欢安静。"
    on_disk = json.loads((memory_root / "main" / "go2.json").read_text())
    assert on_disk["history"][0]["source"]["user_text"] == source()["user_text"]
    assert "history" not in projection


def test_corrections_and_retraction_preserve_complete_history(memory_root):
    first = remember("lamp", key="color", content="用户偏好暖白。", source=source())
    repeated = remember("lamp", key="color", content="用户偏好暖白。", source=source("request-2"))
    assert repeated["changed"] is False and repeated["revision"] == 1
    corrected = remember("lamp", key="color", content="用户偏好冷白。", source=source("request-3"))
    assert corrected["revision"] == 2
    assert corrected["entry"]["created_at"] == first["entry"]["created_at"]
    removed = forget("lamp", key="color", source=source("request-4", "忘记我的灯光偏好。"))
    assert removed == {"result": "ok", "changed": True, "revision": 3}
    assert long_term_context("lamp")["entries"] == []
    assert long_term_context("lamp")["retracted_keys"] == ["color"]
    assert forget("lamp", key="color", source=source())["changed"] is False
    remember("lamp", key="color", content="用户偏好紫色。", source=source("request-5"))
    assert "retracted_keys" not in long_term_context("lamp")
    record = json.loads((memory_root / "main" / "lamp.json").read_text())
    assert [change["revision"] for change in record["history"]] == [1, 2, 3, 4]
    assert [change["operation"] for change in record["history"]] == [
        "remember", "remember", "forget", "remember"]
    assert record["history"][0]["entry"]["content"] == "用户偏好暖白。"
    assert record["history"][1]["entry"]["content"] == "用户偏好冷白。"
    assert record["history"][2]["source"]["user_text"] == "忘记我的灯光偏好。"


def test_capacity_refuses_insertion_without_evicting_existing_preferences(monkeypatch):
    monkeypatch.setattr(store, "MAX_ENTRIES", 2)
    for key in ("first", "second"):
        remember("steward", key=key, content=key, kind="fact", source=source())
    with pytest.raises(ValueError, match="long_term_memory_full"):
        remember("steward", key="third", content="third", source=source())
    assert long_term_context("steward")["revision"] == 2
    assert [row["key"] for row in long_term_context("steward")["entries"]] == ["first", "second"]
    remember("steward", key="first", content="corrected", source=source())
    assert long_term_context("steward")["revision"] == 3


def test_concurrent_role_writes_do_not_lose_preferences(memory_root):
    def save(number):
        return remember("go2", key=f"preference_{number}", content=f"偏好 {number}",
                        source=source(f"request-{number}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(save, range(24)))
    assert {result["revision"] for result in results} == set(range(1, 25))
    context = long_term_context("go2")
    assert context["revision"] == 24 and len(context["entries"]) == 24
    record = json.loads((memory_root / "main" / "go2.json").read_text())
    assert len(record["history"]) == 24


def test_browser_snapshot_revision_is_checked_inside_storage_lock(memory_root):
    def save(number):
        try:
            return remember("go2", key=f"item_{number}", content=f"偏好 {number}",
                            source=source(f"request-{number}"), expected_revision=0)
        except store.MemoryRevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, range(2)))
    assert sum(result is not None for result in results) == 1
    assert long_term_context("go2")["revision"] == 1
    assert len(long_term_context("go2")["entries"]) == 1


@pytest.mark.parametrize("operation", ["remember", "forget"])
def test_revoked_request_waiting_for_storage_cannot_change_memory(memory_root, operation):
    remember("go2", key="quiet", content="用户喜欢安静。", source=source())
    entered = Event()
    valid = True

    def ensure_current():
        if not valid:
            raise RuntimeError("request revoked")

    def update():
        entered.set()
        if operation == "remember":
            return remember("go2", key="quiet", content="喜欢热闹", source=source(),
                            before_commit=ensure_current)
        return forget("go2", key="quiet", source=source(), before_commit=ensure_current)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.locked_directory(memory_root / "main"):
            pending = pool.submit(update)
            assert entered.wait(2)
            valid = False
        with pytest.raises(RuntimeError, match="request revoked"):
            pending.result(timeout=2)
    current = long_term_context("go2")
    assert current["revision"] == 1 and current["entries"][0]["content"] == "用户喜欢安静。"


@pytest.mark.parametrize("damage", ["broken-json", "wrong-schema", "wrong-identity", "wrong-projection"])
def test_damaged_records_are_not_replaced_by_reads_or_writes(memory_root, damage):
    remember("go2", key="quiet", content="用户喜欢安静。", source=source())
    path = memory_root / "main" / "go2.json"
    record = json.loads(path.read_text())
    if damage == "broken-json":
        path.write_text("{unfinished")
    else:
        if damage == "wrong-schema":
            record["schema_version"] = 999
        elif damage == "wrong-identity":
            record["role"] = "lamp"
        else:
            record["entries"]["quiet"]["content"] = "unaudited change"
        path.write_text(json.dumps(record))
    original = path.read_bytes()
    for operation in (
        lambda: long_term_context("go2"),
        lambda: remember("go2", key="new", content="新偏好", source=source()),
        lambda: forget("go2", key="quiet", source=source()),
    ):
        with pytest.raises(CorruptRecordError):
            operation()
        assert path.read_bytes() == original


@pytest.mark.parametrize("change", [
    {"key": "../escape"}, {"key": ""}, {"content": " "}, {"content": "x" * 501},
    {"kind": "episode"}, {"source": {}}, {"source": source(run="")},
    {"source": source(ts=float("nan"))}, {"source": source(text="")},
])
def test_invalid_memory_does_not_create_a_record(memory_root, change):
    arguments = {"key": "quiet", "content": "用户喜欢安静。", "source": source(), **change}
    with pytest.raises(ValueError):
        remember("go2", **arguments)
    assert not list(memory_root.rglob("*.json"))


@pytest.mark.parametrize("role,space_id", [("unknown", "main"), ("go2", "../escape")])
def test_invalid_namespace_is_rejected(memory_root, role, space_id):
    with pytest.raises(ValueError):
        long_term_context(role, space_id)
    assert not list(memory_root.rglob("*.json"))


def test_failed_atomic_replacement_preserves_previous_preferences(memory_root, monkeypatch):
    from cloud.storage import json_files

    remember("go2", key="quiet", content="用户喜欢安静。", source=source())
    path = memory_root / "main" / "go2.json"
    original = path.read_bytes()

    def interrupted(*_args):
        raise OSError("simulated disk failure before replace")

    monkeypatch.setattr(json_files.os, "replace", interrupted)
    with pytest.raises(OSError, match="simulated disk failure"):
        remember("go2", key="quiet", content="用户喜欢热闹。", source=source("request-2"))
    assert path.read_bytes() == original
    assert long_term_context("go2")["revision"] == 1
    assert not list(path.parent.glob(".json-*.tmp"))
