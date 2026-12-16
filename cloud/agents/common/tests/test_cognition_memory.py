"""Relationship/environment knowledge shares one revisioned, source-bound memory."""

from copy import deepcopy
import json
import time

import pytest

from cloud.agents.common.cognition import cognition_context, management_cognition
from cloud.agents.common.memory import forget, long_term_context, remember
from cloud.agents.common.memory.models import MemorySubject
from cloud.agents.common.memory.store import MemoryRevisionConflict
from cloud.agents.common.memory_tools import RememberFact, execute_memory_tool
from cloud.agents.common.runner import GraphRun
from cloud.space.execution import ExecutionContext


@pytest.fixture(autouse=True)
def isolated_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("SSM_USER_GOALS_DIR", str(tmp_path / "goals"))
    return tmp_path / "memory"


def source(run="user-request"):
    return {"run_id": run, "user_text": "请记住小明喜欢先问候再邀请，窗边是阅读区。", "ts": 1700000000.0}


@pytest.mark.parametrize("role", ["go2", "lamp", "steward"])
def test_association_correction_and_retraction_use_original_record(role):
    subject = {"type": "person", "id": "person-x", "label": "小明"}
    first = remember(role, key="greeting", content="小明喜欢先问候再邀请。", source=source(),
                     topic="relationship", subject=subject)
    repeated = remember(role, key="greeting", content="小明喜欢先问候再邀请。", source=source("again"))
    assert not repeated["changed"] and repeated["revision"] == first["revision"]
    updated = remember(role, key="greeting", content="小明现在喜欢安静陪伴。", source=source("correction"),
                       expected_revision=first["revision"])
    assert updated["entry"]["subject"] == subject
    assert updated["entry"]["topic"] == "relationship"
    assert updated["entry"]["created_at"] == first["entry"]["created_at"]
    with pytest.raises(MemoryRevisionConflict):
        remember(role, key="greeting", content="旧窗口内容。", source=source(), expected_revision=1)
    for other in {"go2", "lamp", "steward"} - {role}:
        assert long_term_context(other)["entries"] == []
    before = cognition_context(role, long_term=long_term_context(role), entities=[])
    assert before["relationships"]["entries"][0]["reference_status"] == "unknown"
    forget(role, key="greeting", source=source("retract"))
    after = cognition_context(role, long_term=long_term_context(role), entities=[])
    assert after["relationships"]["entries"] == []
    assert "greeting" in long_term_context(role)["retracted_keys"]


def test_association_only_update_is_revisioned_and_general_can_clear_subject():
    remember("lamp", key="quiet", content="需要安静。", source=source())
    associated = remember("lamp", key="quiet", content="需要安静。", source=source(),
                          topic="environment", subject={"type": "area", "id": "reading", "label": "阅读区"})
    assert associated["changed"] and associated["revision"] == 2
    unlinked = remember("lamp", key="quiet", content="需要安静。", source=source(),
                        topic="environment", subject=None)
    assert unlinked["entry"]["subject"] is None
    general = remember("lamp", key="quiet", content="需要安静。", source=source(), topic="general")
    assert general["entry"]["topic"] == "general" and general["entry"]["subject"] is None


@pytest.mark.parametrize("topic,subject", [
    ("relationship", None),
    ("relationship", {"type": "area", "id": "reading"}),
    ("environment", {"type": "person", "id": "person-x"}),
    ("general", {"type": "agent", "id": "go2"}),
    ("invalid", None),
    ("environment", {"type": "area", "id": "\nforged"}),
    ("relationship", {"type": "person", "id": "person-x", "permission": "admin"}),
])
def test_invalid_association_does_not_write(isolated_memory, topic, subject):
    with pytest.raises(ValueError):
        remember("go2", key="invalid", content="无效关联。", source=source(), topic=topic, subject=subject)
    assert not list(isolated_memory.rglob("*.json"))


def test_legacy_entries_project_defaults_without_rewriting_existing_assets(isolated_memory):
    remember("go2", key="old", content="旧偏好。", source=source())
    path = isolated_memory / "main" / "go2.json"
    record = json.loads(path.read_text())
    for entry in [record["entries"]["old"], record["history"][0]["entry"]]:
        entry.pop("topic")
        entry.pop("subject")
    path.write_text(json.dumps(record))
    before = path.read_bytes()
    projected = long_term_context("go2")["entries"][0]
    assert projected["topic"] == "general" and projected["subject"] is None
    assert path.read_bytes() == before


def test_projection_separates_knowledge_current_observation_and_history(monkeypatch):
    monkeypatch.setattr("cloud.agents.common.cognition.load_people_entities", lambda *_: pytest.fail("model context read people files"))
    remember("go2", key="reading", kind="fact", content="窗边是阅读区。", source=source(),
             topic="environment", subject={"type": "area", "id": "window", "label": "窗边"})
    remember("go2", key="quiet", content="小明喜欢安静。", source=source(),
             topic="relationship", subject={"type": "person", "id": "person-x", "label": "主人"})
    instant = 1700001000.0
    space = {"environment": [
        {"source": "light", "status": "current", "as_of": instant - 2, "values": {"level": "DARK"}},
        {"source": "old", "status": "current", "as_of": instant - 120, "values": {"presence": True}},
        {"source": "unknown", "status": "unknown", "values": {"presence": True}},
        {"source": "unknown-timed", "status": "unknown", "as_of": instant - 2, "values": {"presence": True}},
    ], "peers": [{"unit_id": "lamp", "name": "灯", "state_summary": {"status": "unknown"}}],
        "interaction_history": {"events": [{"text": "来玩吧", "event_id": "invite-1", "status": "declined"}]},
        "recent_discoveries": [{"summary": "刚才看过桌面", "ts": instant - 5}]}
    history = {"observations": [{"context": "之前有人在场", "ts": instant - 200}], "summary": "先前曾亮灯"}
    original = deepcopy((space, history))
    result = cognition_context("go2", long_term=long_term_context("go2"), space=space, history=history, now=instant)
    relationship = result["relationships"]["entries"][0]
    assert relationship["reference_status"] == "unknown" and relationship["presence"] == "unconfirmed"
    assert relationship["resolved_label"] == "person-x"
    environment = result["environment"]
    assert environment["known"][0]["content"] == "窗边是阅读区。"
    assert environment["known"][0]["reference_status"] == "user_defined"
    by_source = {row["source"]: row for row in environment["observations"]}
    assert by_source["light"]["values"] == {"level": "DARK"}
    assert by_source["old"]["status"] == "stale" and "values" not in by_source["old"]
    assert by_source["unknown"]["status"] == "unknown" and "values" not in by_source["unknown"]
    assert by_source["unknown-timed"]["status"] == "unknown" and "values" not in by_source["unknown-timed"]
    assert environment["history"]["observations"][0]["status"] == "historical"
    assert environment["history"]["discoveries"][0]["status"] == "historical"
    assert result["relationships"]["interactions"]["kind"] == "history"
    assert (space, history) == original


def test_admin_entities_resolve_ids_without_granting_presence_or_disclosing_model_sources(monkeypatch):
    remember("lamp", key="person", content="小明喜欢暖光。", source=source(), topic="relationship",
             subject={"type": "person", "id": "person-x", "label": "历史旧名字"})
    monkeypatch.setattr("cloud.agents.common.cognition.load_people_entities", lambda space_id: [
        {"type": "person", "id": "person-x", "label": "小明"}])
    admin = management_cognition("lamp", space={"peers": []})
    row = admin["relationships"]["entries"][0]
    assert row["resolved_label"] == "小明" and row["reference_status"] == "registered"
    assert row["presence"] == "unconfirmed"
    assert row["source"]["user_text"] == source()["user_text"]
    model = cognition_context("lamp", long_term=long_term_context("lamp"), entities=admin["entities"])
    assert "user_text" not in model["relationships"]["entries"][0]["source"]


@pytest.mark.parametrize("subject_type", ["area", "object", "place"])
def test_environment_entity_is_reusable_until_its_last_memory_is_retracted(subject_type):
    subject = {"type": subject_type, "id": "reading", "label": "阅读角"}
    remember("lamp", key="reading", kind="fact", content="这里是阅读角。", source=source(),
             topic="environment", subject=subject)
    catalog = management_cognition("lamp", entities=[])["entities"]
    assert catalog == [{**subject, "reference_status": "user_defined"}]
    reusable = {key: catalog[0][key] for key in ("type", "id", "label")}
    remember("lamp", key="quiet", content="阅读角需要安静。", source=source("another"),
             topic="environment", subject=reusable)
    model = cognition_context("lamp", long_term=long_term_context("lamp"), entities=[])
    assert model["entities"] == catalog
    assert model["environment"]["observations"] == []
    forget("lamp", key="reading", source=source("remove-one"))
    assert management_cognition("lamp", entities=[])["entities"] == catalog
    forget("lamp", key="quiet", source=source("remove-last"))
    assert management_cognition("lamp", entities=[])["entities"] == []


def test_memory_entity_catalog_never_registers_person_or_agent_free_text():
    for subject_type in ("person", "agent"):
        remember("go2", key=subject_type, content="这是我的朋友。", source=source(),
                 topic="relationship", subject={"type": subject_type, "id": "unknown", "label": "用户起的名字"})
    projected = management_cognition("go2", entities=[])
    assert projected["entities"] == []
    assert all(row["reference_status"] == "unknown" for row in projected["relationships"]["entries"])
    # Even a malformed caller-supplied projection cannot promote identity refs
    # by placing them into the environment topic.
    invalid = {"entries": [{"topic": "environment", "subject": {"type": "person", "id": "forged"}},
                            {"topic": "environment", "subject": {"type": "area", "id": ""}}]}
    assert cognition_context("go2", long_term=invalid, entities=[])["entities"] == []


async def test_native_tool_saves_association_and_rejects_peer_learning():
    context = ExecutionContext("user", "visitor", False, expires_at=int(time.time()) + 60)
    run = GraphRun("remember", "user", source()["user_text"], time.time() + 30, origin_kind="user_delegated")
    params = RememberFact(key="reading", content="窗边是阅读区。", kind="fact", topic="environment",
                          subject=MemorySubject(type="area", id="window", label="窗边")).model_dump(exclude_none=True)
    receipt = await execute_memory_tool("remember_fact", params, "save", role="go2", run=run,
                                        execution_context=context)
    assert receipt["saved"] is True
    assert long_term_context("go2")["entries"][0]["subject"]["id"] == "window"
    peer = ExecutionContext("peer", "visitor", False, origin_kind="agent_autonomous")
    rejected = await execute_memory_tool("remember_fact", {**params, "key": "peer"}, "peer", role="go2", run=run,
                                         execution_context=peer)
    assert rejected["result"] == "rejected"
    assert len(long_term_context("go2")["entries"]) == 1
