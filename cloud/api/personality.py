"""Administrator identity, autonomy, semantic-memory and growth settings."""

import uuid
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from cloud.personality.store import RevisionConflict
from cloud.api.auth import require_admin, require_admin_csrf, require_session, session_is_active
from cloud.personality.names import agent_names
from cloud.personality.preferences import AutonomyPreferences, MotivationLevel
from cloud.agents.common.memory.models import MemorySubject, MemoryTopic
from cloud.agents.common.memory.store import (
    MAX_CONTENT_CHARS, MemoryRevisionConflict, forget, management_context, remember,
)

router = APIRouter(prefix="/api/agents", tags=["personality"])


class GrowthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    locked_traits: list[str] = Field(default_factory=list)


class PersonalityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt
    name: str | None = None
    prompt: str | None = None
    autonomy_prompt: str = Field(default="", max_length=4000)
    motivations: dict[str, MotivationLevel] = Field(default_factory=dict)
    autonomy_preferences: AutonomyPreferences = Field(default_factory=AutonomyPreferences)
    traits: dict[str, StrictInt] = Field(default_factory=dict)
    growth: GrowthSettings | None = None


class MemoryRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(ge=0)


class MemoryUpdate(MemoryRevision):
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)
    kind: Literal["preference", "fact"] = "preference"
    topic: MemoryTopic | None = None
    subject: MemorySubject | None = None


def _role(agent_id: str) -> str:
    roles = {"cloud_orchestrator": "steward", "esp32_desk_led": "lamp", "go2": "go2"}
    if agent_id not in roles:
        raise HTTPException(status_code=404, detail="unknown agent")
    return roles[agent_id]


def _module(agent_id: str):
    if agent_id == "cloud_orchestrator":
        from cloud.agents.steward.personality import profile
    elif agent_id == "esp32_desk_led":
        from cloud.agents.lamp.personality import profile
    elif agent_id == "go2":
        from cloud.agents.go2.personality import profile
    else:
        raise HTTPException(status_code=404, detail="unknown agent")
    return profile


@router.get("/names")
def get_agent_names(_session: dict = Depends(require_session)):
    return agent_names()


@router.get("/{agent_id}/personality")
def get_personality(agent_id: str, _session: dict = Depends(require_admin)):
    return {**_module(agent_id).get_profile(), "cognition_supported": True}


@router.put("/{agent_id}/personality")
def put_personality(agent_id: str, request: PersonalityUpdate,
                    session: dict = Depends(require_admin_csrf)):
    changes = request.model_dump(exclude_unset=True)
    try:
        return {**_module(agent_id).update_profile(changes, session), "cognition_supported": True}
    except RevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{agent_id}/memory")
def get_agent_memory(agent_id: str, session: dict = Depends(require_admin)):
    return management_context(_role(agent_id), space_id=session["space_id"])


def _edit_memory(agent_id: str, key: str, request: MemoryRevision, session: dict) -> dict:
    role = _role(agent_id)

    def still_authenticated():
        if not session_is_active(session):
            raise HTTPException(status_code=401, detail="session expired")

    source = {"run_id": "memory_edit_" + uuid.uuid4().hex,
              "user_text": request.content if isinstance(request, MemoryUpdate)
              else "管理员在智能体配置中撤回此条记忆。"}
    common = {"key": key, "source": source, "space_id": session["space_id"],
              "expected_revision": request.revision, "before_commit": still_authenticated}
    try:
        if isinstance(request, MemoryUpdate):
            association = {key: value for key, value in request.model_dump(exclude_unset=True).items()
                           if key in {"topic", "subject"}}
            receipt = remember(role, content=request.content, kind=request.kind,
                               **association, **common)
        else:
            receipt = forget(role, **common)
    except MemoryRevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**receipt, "memory": management_context(role, space_id=session["space_id"])}


@router.post("/{agent_id}/memory")
def create_agent_memory(agent_id: str, request: MemoryUpdate,
                        session: dict = Depends(require_admin_csrf)):
    return _edit_memory(agent_id, "fact_" + uuid.uuid4().hex, request, session)


@router.put("/{agent_id}/memory/{key}")
def update_agent_memory(agent_id: str, key: str, request: MemoryUpdate,
                        session: dict = Depends(require_admin_csrf)):
    return _edit_memory(agent_id, key, request, session)


@router.delete("/{agent_id}/memory/{key}")
def delete_agent_memory(agent_id: str, key: str, request: MemoryRevision,
                        session: dict = Depends(require_admin_csrf)):
    return _edit_memory(agent_id, key, request, session)


def _cognition_space(agent_id: str) -> dict:
    """Read the existing MQTT projection; settings never connects a device."""
    from cloud.cards.registry import get_registry
    from cloud.esp32.service import get_agent
    from cloud.space.context import get_space_context
    from cloud.space.registry import get_space_cards

    registry = get_registry()
    agent = get_agent()
    state = getattr(agent, "_state", None)
    if state is None:
        cards = get_space_cards(registry.get_all_cards())
        snapshots = {key: {"state": card.get("state") or {}} for key, card in cards.items()}
        state = SimpleNamespace(sensor_snapshot=lambda: {}, actuator_snapshot=lambda: snapshots)
    return get_space_context(agent_id, state=state, registry=registry)


def _cognition_history(role: str, session: dict) -> dict:
    from cloud.agents.common.agent_context import role_history
    from cloud.esp32.service import get_agent

    return role_history(role, session_id=session.get("session_id", ""),
                        lamp_agent=get_agent() if role == "lamp" else None)


@router.get("/{agent_id}/cognition")
def get_agent_cognition(agent_id: str, session: dict = Depends(require_admin)):
    from cloud.agents.common.cognition import management_cognition

    role = _role(agent_id)
    return management_cognition(role, space_id=session["space_id"], space=_cognition_space(agent_id),
                                history=_cognition_history(role, session))


@router.get("/{agent_id}/growth")
def get_agent_growth(agent_id: str, _session: dict = Depends(require_admin)):
    module = _module(agent_id)
    if agent_id != "go2":
        return {"supported": False, "records": [], "last_evolved": None}
    metadata = module.get_evolution_metadata()
    return {"supported": True, "last_evolved": metadata.get("last_evolved"),
            "records": list(reversed(metadata.get("evolution_history") or []))[:30]}
