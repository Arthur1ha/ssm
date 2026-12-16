"""Durable, versioned personality profiles shared by the three agents."""

from __future__ import annotations

import json
import time
from datetime import date
from copy import deepcopy
from pathlib import Path
from typing import Any

from cloud.storage.json_files import locked_directory, write_record
from cloud.personality.preferences import AUTONOMY_SPECS, MOTIVATION_OPTIONS


class RevisionConflict(ValueError):
    """The editor used an older profile snapshot."""


def require_admin_context(context: Any) -> None:
    actor = context.get("actor") if isinstance(context, dict) else getattr(context, "actor", None)
    persist = context.get("persist", True) if isinstance(context, dict) else getattr(context, "persist", None)
    if actor != "admin" or persist is not True:
        raise PermissionError("administrator persistence required")


def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"invalid personality profile: {path}")
    return value


class ProfileStore:
    def __init__(self, *, agent_id: str, path: Path, name: str, prompt: str,
                 trait_specs: dict[str, dict], growth_supported: bool = False,
                 motivation_specs: dict[str, dict] | None = None):
        self.agent_id = agent_id
        self.path = path
        self.name = name
        self.prompt = prompt
        self.trait_specs = trait_specs
        self.growth_supported = growth_supported
        self.motivation_specs = {
            key: {**deepcopy(spec), "default": "balanced", "options": deepcopy(MOTIVATION_OPTIONS)}
            for key, spec in (motivation_specs or {}).items()
        }

    @staticmethod
    def _choices(value: Any, specs: dict, field: str) -> dict:
        if (not isinstance(value, dict) or set(value) - set(specs)
                or any(not isinstance(choice, str) or choice not in {
                    option["value"] for option in specs[key]["options"]}
                       for key, choice in value.items())):
            raise ValueError(f"invalid {field}")
        return {key: value.get(key, spec["default"]) for key, spec in specs.items()}

    def _motivations(self, data: dict) -> dict:
        return self._choices(data.get("motivations", {}), self.motivation_specs, "motivations")

    def _autonomy_preferences(self, data: dict) -> dict:
        return self._choices(data.get("autonomy_preferences", {}), AUTONOMY_SPECS,
                             "autonomy_preferences")

    def _growth(self, data: dict) -> dict:
        growth = data.get("growth", {"enabled": self.growth_supported, "locked_traits": []})
        if (not isinstance(growth, dict) or set(growth) != {"enabled", "locked_traits"}
                or type(growth["enabled"]) is not bool
                or not isinstance(growth["locked_traits"], list)
                or any(not isinstance(key, str) or key not in self.trait_specs
                       for key in growth["locked_traits"])
                or len(set(growth["locked_traits"])) != len(growth["locked_traits"])):
            raise ValueError("invalid growth settings")
        if not self.growth_supported and (growth["enabled"] or growth["locked_traits"]):
            raise ValueError("growth is not supported by this agent")
        return deepcopy(growth)

    def _initial(self) -> dict:
        return {"schema_version": 1, "agent_id": self.agent_id, "name": self.name,
                "prompt": self.prompt,
                "autonomy_prompt": "",
                "motivations": self._motivations({}),
                "autonomy_preferences": self._autonomy_preferences({}),
                "growth": {"enabled": self.growth_supported, "locked_traits": []},
                "traits": {key: spec["default"] for key, spec in self.trait_specs.items()},
                "revision": 1, "metadata": {}}

    def _load(self) -> dict:
        data = _read_json(self.path)
        if data is None:
            data = self._initial()
            write_record(self.path, data)
        if (data.get("schema_version") != 1 or data.get("agent_id") != self.agent_id
                or not isinstance(data.get("traits"), dict)
                or type(data.get("revision")) is not int):
            raise ValueError(f"invalid personality profile: {self.path}")
        autonomy_prompt = data.get("autonomy_prompt", "")
        if not isinstance(autonomy_prompt, str) or len(autonomy_prompt) > 4000:
            raise ValueError("invalid autonomy prompt")
        self._growth(data)
        self._motivations(data)
        self._autonomy_preferences(data)
        return data

    def _view(self, data: dict) -> dict:
        return {"agent_id": self.agent_id, "name": data.get("name") or self.name,
                "prompt": data["prompt"],
                "autonomy_prompt": data.get("autonomy_prompt", ""),
                "motivations": self._motivations(data),
                "motivation_specs": deepcopy(self.motivation_specs),
                "autonomy_preferences": self._autonomy_preferences(data),
                "autonomy_specs": deepcopy(AUTONOMY_SPECS),
                "growth_supported": self.growth_supported, "growth": self._growth(data),
                "traits": dict(data["traits"]), "trait_specs": deepcopy(self.trait_specs),
                "revision": data["revision"]}

    def get_profile(self) -> dict:
        with locked_directory(self.path.parent):
            return self._view(self._load())

    def update_profile(self, changes: dict, context: Any) -> dict:
        require_admin_context(context)
        if not isinstance(changes, dict) or set(changes) - {
                "name", "prompt", "autonomy_prompt", "motivations", "autonomy_preferences",
                "traits", "growth", "revision"}:
            raise ValueError("unknown personality field")
        if type(changes.get("revision")) is not int:
            raise ValueError("revision is required")
        with locked_directory(self.path.parent):
            data = self._load()
            if changes["revision"] != data["revision"]:
                raise RevisionConflict("personality was changed; reload before saving")
            name = changes.get("name", data.get("name") or self.name)
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 24 or not name.strip().isprintable():
                raise ValueError("name must contain 1–24 printable characters")
            prompt = changes.get("prompt", data["prompt"])
            if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
                raise ValueError("prompt must contain 1–4000 characters")
            autonomy_prompt = changes.get("autonomy_prompt", data.get("autonomy_prompt", ""))
            if not isinstance(autonomy_prompt, str) or len(autonomy_prompt.strip()) > 4000:
                raise ValueError("autonomy_prompt must contain at most 4000 characters")
            growth = self._growth({"growth": changes.get("growth", self._growth(data))})
            incoming_motivations = changes.get("motivations", {})
            self._motivations({"motivations": incoming_motivations})
            motivations = {**self._motivations(data), **incoming_motivations}
            incoming_autonomy = changes.get("autonomy_preferences", {})
            self._autonomy_preferences({"autonomy_preferences": incoming_autonomy})
            autonomy_preferences = {**self._autonomy_preferences(data), **incoming_autonomy}
            incoming = changes.get("traits", {})
            if not isinstance(incoming, dict) or set(incoming) - set(self.trait_specs):
                raise ValueError("unknown personality trait")
            for key, value in incoming.items():
                spec = self.trait_specs[key]
                if type(value) is not int or not spec["min"] <= value <= spec["max"]:
                    raise ValueError(f"{key} must be an integer from {spec['min']} to {spec['max']}")
            updated = {**data, "name": name.strip(), "prompt": prompt.strip(),
                       "autonomy_prompt": autonomy_prompt.strip(), "growth": growth,
                       "motivations": motivations, "autonomy_preferences": autonomy_preferences,
                       "traits": {**data["traits"], **incoming}, "revision": data["revision"] + 1}
            write_record(self.path, updated)
            return self._view(updated)

    def evolve(self, delta: dict, date_str: str, *, expected_revision: int | None = None,
               prompt: str | None = None, source_summary: str = "") -> dict:
        """Apply evolution to current values; stale model-generated prompts are discarded."""
        date.fromisoformat(date_str)
        if not isinstance(source_summary, str):
            raise ValueError("invalid evolution source summary")
        with locked_directory(self.path.parent):
            data = self._load()
            metadata = dict(data.get("metadata") or {})
            if (metadata.get("last_evolved") or "") >= date_str:
                return {**self._view(data), "evolution_status": "existing"}
            growth = self._growth(data)
            if not growth["enabled"]:
                return {**self._view(data), "evolution_status": "paused"}
            if expected_revision is not None and expected_revision != data["revision"]:
                return {**self._view(data), "evolution_status": "stale"}
            if set(growth["locked_traits"]) == set(self.trait_specs):
                return {**self._view(data), "evolution_status": "locked"}
            traits = dict(data["traits"])
            before = dict(traits)
            for key, change in delta.items():
                if key in traits and key not in growth["locked_traits"] and type(change) is int:
                    traits[key] = max(0, min(100, traits[key] + change))
            metadata["last_evolved"] = date_str
            history = list(metadata.get("evolution_history") or [])
            history.append({"date": date_str, "source_date": date_str,
                "recorded_at": time.time(), "revision": data["revision"] + 1,
                "source_summary": source_summary,
                "changes": [{"key": key, "before": before[key], "after": value}
                            for key, value in traits.items() if value != before[key]]})
            metadata["evolution_history"] = history
            if (prompt and expected_revision == data["revision"]
                    and isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 4000):
                data["prompt"] = prompt.strip()
            data.update(traits=traits, metadata=metadata, revision=data["revision"] + 1)
            write_record(self.path, data)
            return {**self._view(data), "evolution_status": "ok"}

    def metadata(self) -> dict:
        with locked_directory(self.path.parent):
            return dict(self._load().get("metadata") or {})
