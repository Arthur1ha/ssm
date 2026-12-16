"""Versioned choice preferences leave runtime goals and growth mechanisms intact."""

import json

import pytest
from pydantic import ValidationError

from cloud.personality.preferences import AutonomyPreferences
from cloud.personality.store import ProfileStore, RevisionConflict


@pytest.fixture
def store(tmp_path):
    return ProfileStore(agent_id="go2", path=tmp_path / "profile.json", name="测试狗",
        prompt="认真回应", trait_specs={"curiosity": {"default": 70, "min": 0, "max": 100}},
        growth_supported=True, motivation_specs={
            "companionship": {"label": "陪伴", "description": "留意互动需要"},
            "discovery": {"label": "发现", "description": "留意新事物"}})


def test_existing_profile_projects_neutral_defaults_without_rewriting(store):
    old = {"schema_version": 1, "agent_id": "go2", "name": "原名字", "prompt": "原人格",
           "traits": {"curiosity": 72}, "revision": 8, "metadata": {"preserve": "history"}}
    store.path.write_text(json.dumps(old), encoding="utf-8")
    before = store.path.read_bytes()
    profile = store.get_profile()
    assert profile["motivations"] == {"companionship": "balanced", "discovery": "balanced"}
    assert profile["autonomy_preferences"] == {"sharing": "balanced", "interruption": "balanced"}
    assert profile["growth_supported"] is True
    assert store.path.read_bytes() == before


def test_partial_revisioned_edits_preserve_other_preferences_and_history(store):
    first = store.get_profile()
    edited = store.update_profile({"revision": first["revision"],
        "motivations": {"discovery": "high"}, "autonomy_preferences": {"sharing": "reserved"}},
        {"actor": "admin", "persist": True})
    current = store.update_profile({"revision": edited["revision"],
        "motivations": {"companionship": "low"}, "autonomy_preferences": {"interruption": "quiet"}},
        {"actor": "admin", "persist": True})
    assert current["motivations"] == {"companionship": "low", "discovery": "high"}
    assert current["autonomy_preferences"] == {"sharing": "reserved", "interruption": "quiet"}
    with pytest.raises(RevisionConflict):
        store.update_profile({"revision": first["revision"], "motivations": {"discovery": "low"}},
                             {"actor": "admin"})
    evolved = store.evolve({"curiosity": 2}, "2026-12-11", expected_revision=current["revision"],
                           source_summary="真实经历")
    assert evolved["traits"]["curiosity"] == 72
    assert evolved["motivations"] == current["motivations"]
    assert evolved["autonomy_preferences"] == current["autonomy_preferences"]
    assert store.metadata()["evolution_history"][0]["source_summary"] == "真实经历"


@pytest.mark.parametrize("change", [
    {"motivations": {"permission": "high"}}, {"motivations": {"discovery": True}},
    {"motivations": {"discovery": "enabled"}}, {"motivations": None},
    {"autonomy_preferences": {"sharing": "always"}},
    {"autonomy_preferences": {"interruption": True}},
    {"autonomy_preferences": {"motion_permission": "welcoming"}},
    {"autonomy_preferences": None},
])
def test_invalid_preferences_never_commit(store, change):
    original = store.get_profile()
    with pytest.raises(ValueError):
        store.update_profile({"revision": original["revision"], **change}, {"actor": "admin"})
    assert store.get_profile() == original


def test_preferences_require_administrator_persistence(store):
    original = store.get_profile()
    for actor, persist in [("visitor", True), ("admin", False)]:
        with pytest.raises(PermissionError):
            store.update_profile({"revision": original["revision"],
                "motivations": {"discovery": "high"}}, {"actor": actor, "persist": persist})
    assert store.get_profile() == original


def test_api_autonomy_schema_keeps_partial_fields_and_rejects_extras():
    assert AutonomyPreferences(sharing="reserved").model_dump(exclude_unset=True) == {"sharing": "reserved"}
    with pytest.raises(ValidationError):
        AutonomyPreferences(sharing="always")
    with pytest.raises(ValidationError):
        AutonomyPreferences(motion_permission=True)
