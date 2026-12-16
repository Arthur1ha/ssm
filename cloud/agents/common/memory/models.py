"""Shared semantic-memory classification; associations never establish identity."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MemoryTopic = Literal["general", "relationship", "environment"]
SubjectType = Literal["person", "agent", "place", "object", "area"]
MEMORY_TOPICS = ("general", "relationship", "environment")
UNSET = object()


class MemorySubject(BaseModel):
    """A reference to an entity, not a current recognition or capability claim."""

    model_config = ConfigDict(extra="forbid", strict=True)
    type: SubjectType
    id: str = Field(min_length=1, max_length=120)
    label: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("id", "label")
    @classmethod
    def readable_reference(cls, value):
        if value is None:
            return None
        if not value.strip() or not value.isprintable() or value != value.strip():
            raise ValueError("invalid_memory_subject")
        return value


def association(topic: str, subject: dict | MemorySubject | None) -> dict:
    """Validate one association without consulting or changing device registries."""
    if not isinstance(topic, str) or topic not in MEMORY_TOPICS:
        raise ValueError("invalid_memory_topic")
    reference = (subject if isinstance(subject, MemorySubject) else
                 MemorySubject.model_validate(subject)) if subject is not None else None
    if topic == "general" and reference is not None:
        raise ValueError("general_memory_has_no_subject")
    if topic == "relationship" and (reference is None or reference.type not in {"person", "agent"}):
        raise ValueError("relationship_requires_person_or_agent")
    if topic == "environment" and reference is not None and reference.type not in {"place", "object", "area"}:
        raise ValueError("environment_requires_place_object_or_area")
    return {"topic": topic, "subject": reference.model_dump(exclude_none=True) if reference else None}
