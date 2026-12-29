"""Space-owned RPS settlement settings. Saving a configuration never starts a game."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cloud.agents.common.training.models import Identifier
from cloud.api.auth import session_is_active
from cloud.cards.registry import get_registry
from cloud.go2.actions import ACTIONS
from cloud.space.registry import DEFAULT_SPACE_ID, get_space_cards
from cloud.storage.json_files import locked_directory, read_record, write_record
from edge.lamp_contract import ACTION_SCHEMAS, valid_params


class GameSettingsError(ValueError):
    def __init__(self, code: str, status_code: int):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _commands() -> set[str]:
    from cloud.peers.games.rps_decisions import gesture_options
    return set(gesture_options()) | {"Sit", "RiseSit"}


class RpsStep(_StrictModel):
    unit_id: Literal["go2", "esp32_desk_led"]
    action: Literal["go2_sport", "SET_STEADY", "BLINK", "TURN_OFF"]
    params: dict[str, str | int]

    @model_validator(mode="after")
    def validate_action(self):
        if self.unit_id == "go2":
            if (self.action != "go2_sport" or self.params.keys() != {"cmd"}
                    or self.params["cmd"] not in _commands()):
                raise ValueError("game_invalid_gesture")
        elif (not valid_params(self.action, self.params)
              or self.params.keys() != ACTION_SCHEMAS[self.action]["properties"].keys()
              or self.action == "BLINK" and (not self.params["count"]
                                            or not any(self.params[c] for c in "rgb"))):
            raise ValueError("game_invalid_lamp_action")
        return self


class BehaviorRef(_StrictModel):
    unit_id: Literal["go2", "esp32_desk_led"]
    teaching_id: Identifier


Sequence = Annotated[list[RpsStep | BehaviorRef], Field(min_length=1, max_length=6)]


class FeedbackChoice(_StrictModel):
    mode: Literal["conditions", "agent"]
    candidates: list[Sequence] = Field(min_length=1, max_length=2)
    instructions: str = Field(default="", max_length=4000)
    condition: Literal["first_round", "rock", "paper", "scissors"] | None = None

    @model_validator(mode="after")
    def validate_choice(self):
        if self.mode == "conditions":
            if not self.condition or len(self.candidates) != 2 or self.instructions:
                raise ValueError("game_condition_requires_two_candidates")
        elif self.condition is not None:
            raise ValueError("game_agent_condition_not_allowed")
        return self


Branch = Sequence | FeedbackChoice


class RpsBranches(_StrictModel):
    go2: Branch | None
    lamp: Branch | None

    def sequences(self):
        for branch in (self.go2, self.lamp):
            if branch:
                yield from branch.candidates if isinstance(branch, FeedbackChoice) else [branch]


class SaveRps(_StrictModel):
    expected_revision: int = Field(ge=0)
    branches: RpsBranches


class _Record(_StrictModel):
    schema_version: Literal[1]
    game_id: Literal["rps_siege"]
    revision: int = Field(ge=0)
    branches: RpsBranches


def _path() -> Path:
    root = Path(os.getenv("SPACE_DATA_DIR", Path(__file__).parents[1] / "space" / "data"))
    return root / "games" / "rps_siege.json"


def _read() -> _Record:
    try:
        data = read_record(_path())
        if data is None:
            return _Record(schema_version=1, game_id="rps_siege", revision=0,
                           branches=RpsBranches(go2=None, lamp=None))
        return _Record.model_validate(data)
    except (OSError, ValueError) as exc:
        raise GameSettingsError("game_settings_unavailable", 500) from exc


def _available_gestures() -> dict[str, str]:
    cards = get_space_cards(get_registry().get_all_cards())

    def actions(unit_id):
        machine = cards.get(unit_id, {}).get("state_machine") or {}
        return {edge.get("action") for region in machine.get("regions", [])
                for edge in region.get("transitions", []) if not edge.get("training_disabled")}

    available = actions("go2") & _commands()
    if not available or not ACTION_SCHEMAS.keys() <= actions("esp32_desk_led"):
        raise GameSettingsError("game_devices_unavailable", 404)
    return {cmd: spec.label for cmd, spec in ACTIONS.items() if cmd in available}


def behavior_options(gestures):
    from cloud.peers.interaction_behaviors import chains_for
    cards = get_space_cards(get_registry().get_all_cards())
    options = []
    for unit in ("go2", "esp32_desk_led"):
        if unit not in cards:
            continue
        for item in chains_for(cards[unit]):
            try:
                steps = []
                for source in item.pop("chain"):
                    action, params = source.pop("action"), source.pop("params")
                    if unit == "go2":
                        if action not in gestures or params:
                            break
                        action, params = "go2_sport", {"cmd": action}
                    step = RpsStep(unit_id=unit, action=action, params=params)
                    steps.append({**step.model_dump(), "admission": source})
                else:
                    options.append({**item, "steps": steps})
            except ValueError:
                continue
    return options


def validate_rps_branches(branches: RpsBranches, gestures: dict[str, str]) -> list:
    bound = {}
    options = None
    for sequence in branches.sequences():
        posture = "standing"
        for entry in sequence:
            if isinstance(entry, BehaviorRef):
                if options is None:
                    options = {(b["unit_id"], b["teaching_id"]): b for b in behavior_options(gestures)}
                key = entry.unit_id, entry.teaching_id
                if key not in options:
                    raise GameSettingsError("game_behavior_unavailable", 422)
                bound[key] = options[key]
                steps = bound[key]["steps"]
            else:
                steps = [entry.model_dump()]
            for step in steps:
                if step["unit_id"] == "go2":
                    cmd = step["params"]["cmd"]
                    if (cmd not in gestures or posture not in ACTIONS[cmd].source_states
                            or posture not in step.get("admission", {}).get("sources", [posture])):
                        raise GameSettingsError("game_invalid_branches", 422)
                    posture = ACTIONS[cmd].expected_state
    return list(bound.values())


def load_rps() -> dict:
    """Read an atomic snapshot, failing closed on corrupt or withdrawn custom actions."""
    record = _read()
    snapshot = record.model_dump(exclude={"schema_version"})
    if record.branches.go2 or record.branches.lamp:
        bound = validate_rps_branches(record.branches, _available_gestures())
        if bound:
            snapshot["behaviors"] = bound
    return snapshot


def _authorize(session: dict) -> None:
    if not session_is_active(session) or session.get("space_id") != DEFAULT_SPACE_ID:
        raise GameSettingsError("administrator_required", 403)


def _view(record: _Record, gestures: dict[str, str], behaviors: list) -> dict:
    return {**record.model_dump(exclude={"schema_version"}), "gestures": gestures, "can_edit": True,
            "behaviors": behaviors}


def get_rps_settings(session: dict) -> dict:
    _authorize(session)
    gestures = _available_gestures()
    return _view(_read(), gestures, behavior_options(gestures))


def save_rps_settings(request: SaveRps, session: dict) -> dict:
    _authorize(session)
    path = _path()
    try:
        with locked_directory(path.parent):
            _authorize(session)
            current = _read()
            if current.revision != request.expected_revision:
                raise GameSettingsError("game_revision_conflict", 409)
            gestures = _available_gestures()
            validate_rps_branches(request.branches, gestures)
            behaviors = behavior_options(gestures)
            updated = current.model_copy(update={"branches": request.branches, "revision": current.revision + 1})
            write_record(path, updated.model_dump())
    except OSError as exc:
        raise GameSettingsError("game_settings_unavailable", 500) from exc
    return _view(updated, gestures, behaviors)
