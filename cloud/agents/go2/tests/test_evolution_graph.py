"""Go2 evolution Graph updates the existing profile once per source date."""

import time

import pytest

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.go2.workflows import evolution
from cloud.agents.go2.personality import profile as go2_profile
from cloud.space.execution import ExecutionContext, use_context


class Model:
    def __init__(self):
        self.calls = 0

    def with_structured_output(self, schema, *, method):
        assert schema is evolution.TraitDelta
        assert method == "function_calling"
        return self

    async def ainvoke(self, _messages):
        self.calls += 1
        return {"curiosity": 2, "extraversion": -1, "boldness": 0}


@pytest.mark.asyncio
async def test_evolution_graph_commits_once(tmp_path, monkeypatch):
    monkeypatch.setattr(evolution, "emit_agent_event", lambda *_a, **_k: None)
    data = {"traits": {"curiosity": 70, "extraversion": 80, "boldness": 60},
            "last_evolved": ""}
    writes = []

    def profile():
        return {"traits": dict(data["traits"])}

    def metadata():
        return {"last_evolved": data["last_evolved"]}

    def commit(delta, source_date, **_kwargs):
        writes.append(source_date)
        data["traits"] = {key: data["traits"][key] + delta[key] for key in data["traits"]}
        data["last_evolved"] = source_date
        return profile()

    model = Model()
    saver = FileCheckpointSaver(tmp_path / "checkpoints")
    context = ExecutionContext("evolution-session", "admin", True,
                               expires_at=int(time.time()) + 60)
    with use_context(context):
        first = await evolution.run_evolution_graph(
            "2026-10-30", "和灯打招呼", model=model, checkpointer=saver,
            profile_loader=profile, metadata_loader=metadata, commit=commit)
        second = await evolution.run_evolution_graph(
            "2026-10-30", "和灯打招呼", model=model, checkpointer=saver,
            profile_loader=profile, metadata_loader=metadata, commit=commit)
    assert first["status"] == "ok"
    assert second["status"] == "existing"
    assert first["traits"] == second["traits"] == {
        "curiosity": 72, "extraversion": 79, "boldness": 60}
    assert model.calls == 1
    assert writes == ["2026-10-30"]


@pytest.mark.asyncio
async def test_evolution_graph_rejects_empty_summary(tmp_path):
    model = Model()
    with use_context(ExecutionContext("evolution-session", "admin", True)):
        result = await evolution.run_evolution_graph(
            "2026-10-30", "", model=model,
            checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            profile_loader=lambda: {"traits": {"curiosity": 70,
                                                "extraversion": 80, "boldness": 60}},
            metadata_loader=lambda: {}, commit=lambda *_a: {})
    assert result["status"] == "empty"
    assert model.calls == 0


@pytest.mark.asyncio
async def test_growth_pause_and_trait_locks_are_enforced_by_original_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(go2_profile._store, "path", tmp_path / "profile.json")
    monkeypatch.setattr(evolution, "emit_agent_event", lambda *_a, **_k: None)
    original = go2_profile.get_profile()
    paused = go2_profile.update_profile({"revision": original["revision"],
        "growth": {"enabled": False, "locked_traits": []}}, {"actor": "admin"})
    model = Model()
    kwargs = {"model": model, "checkpointer": FileCheckpointSaver(tmp_path / "checkpoints"),
              "profile_loader": go2_profile.get_profile,
              "metadata_loader": go2_profile.get_evolution_metadata,
              "commit": go2_profile.evolve_profile}
    with use_context(ExecutionContext("evolution-session", "admin", True)):
        result = await evolution.run_evolution_graph("2026-12-08", "实际经历", **kwargs)
        assert result["status"] == "paused" and model.calls == 0
        locked = go2_profile.update_profile({"revision": paused["revision"],
            "growth": {"enabled": True, "locked_traits": ["curiosity"]}}, {"actor": "admin"})
        result = await evolution.run_evolution_graph("2026-12-08", "实际经历", **kwargs)
    assert result["status"] == "ok" and model.calls == 1
    assert result["traits"]["curiosity"] == locked["traits"]["curiosity"]
    assert result["traits"]["extraversion"] == locked["traits"]["extraversion"] - 1
    metadata = go2_profile.get_evolution_metadata()
    assert len(metadata["evolution_history"]) == 1
    assert metadata["evolution_history"][0]["source_summary"] == "实际经历"


@pytest.mark.asyncio
@pytest.mark.parametrize("during_inference", ["pause", "manual_edit"])
async def test_growth_rechecks_admin_changes_before_commit(tmp_path, monkeypatch, during_inference):
    monkeypatch.setattr(go2_profile._store, "path", tmp_path / "profile.json")
    monkeypatch.setattr(evolution, "emit_agent_event", lambda *_a, **_k: None)
    before = go2_profile.get_profile()

    class DelayedModel(Model):
        async def ainvoke(self, messages):
            latest = go2_profile.get_profile()
            changes = {"revision": latest["revision"]}
            if during_inference == "pause":
                changes["growth"] = {"enabled": False, "locked_traits": []}
            else:
                changes["traits"] = {"curiosity": 12}
            go2_profile.update_profile(changes, {"actor": "admin"})
            return await super().ainvoke(messages)

    with use_context(ExecutionContext("evolution-session", "admin", True)):
        result = await evolution.run_evolution_graph("2026-12-08", "实际经历", model=DelayedModel(),
            checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
            profile_loader=go2_profile.get_profile, metadata_loader=go2_profile.get_evolution_metadata,
            commit=go2_profile.evolve_profile)
    assert result["status"] == ("paused" if during_inference == "pause" else "stale")
    assert result["traits"]["extraversion"] == before["traits"]["extraversion"]
    assert result["traits"]["curiosity"] == (before["traits"]["curiosity"] if during_inference == "pause" else 12)
    assert "last_evolved" not in go2_profile.get_evolution_metadata()
    assert not go2_profile.get_evolution_metadata().get("evolution_history")
