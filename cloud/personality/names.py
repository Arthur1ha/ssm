"""Read display names without initializing another role or its profile store."""

import json
import logging
import os
from pathlib import Path

from cloud.esp32.paths import DATA_DIR as LAMP_DIR
from cloud.go2.paths import DATA_DIR as GO2_DIR

logger = logging.getLogger(__name__)

STEWARD_DIR = Path(os.getenv("ORCHESTRATOR_DATA_DIR", Path(__file__).resolve().parents[1] / "orchestrator" / "data"))
_ROLES = {"cloud_orchestrator": "steward", "esp32_desk_led": "lamp", "go2": "go2"}


def role_for_unit(unit_id: str) -> str | None:
    return _ROLES.get(unit_id)


PROFILES = {
    "cloud_orchestrator": (STEWARD_DIR / "personality" / "profile.json", "空间管家"),
    "esp32_desk_led": (LAMP_DIR / "personality" / "profile.json", "皮皮灯"),
    "go2": (GO2_DIR / "personality" / "profile.json", "呆呆狗"),
}


def display_name(unit_id: str, fallback: str) -> str:
    # Profiles are atomically replaced. A missing or malformed peer profile
    # must neither create a file nor prevent the current role from speaking.
    if unit_id not in PROFILES:
        return fallback
    path, default = PROFILES[unit_id]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        logger.warning("Display name unavailable for %s", unit_id)
        return fallback
    if isinstance(data, dict) and data.get("agent_id") == unit_id:
        name = data.get("name")
        if isinstance(name, str) and 1 <= len(name.strip()) <= 24 and name.strip().isprintable():
            return name.strip()
    return fallback


def agent_names() -> dict[str, str]:
    return {uid: display_name(uid, default) for uid, (_, default) in PROFILES.items()}
