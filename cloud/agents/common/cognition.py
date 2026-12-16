"""Source-labelled relationship and environment views over existing stores.

Model projection is pure: it neither discovers devices nor reads another role's
private service state. The administrator view may resolve local people metadata;
neither a registered reference nor a remembered name establishes current presence.
"""

from __future__ import annotations

from copy import deepcopy
import logging
import math
import time

from cloud.agents.common.memory.models import MemorySubject
from cloud.agents.common.memory.store import long_term_context, management_context
from cloud.space.freshness import summary_is_current

logger = logging.getLogger(__name__)
_ROLES = {"go2", "lamp", "steward"}
_MAX_ENTITIES = 64
_MAX_OBSERVATIONS = 24


def load_people_entities(space_id: str = "main") -> list[dict]:
    """Read only shared local metadata; never invoke a face provider."""
    if space_id != "main":
        return []
    from cloud.space.people.memory import PeopleMemory

    try:
        return [{"type": "person", "id": row.person_id, "label": row.name,
                 "reference_status": "registered", "presence": "unconfirmed"}
                for row in PeopleMemory().list()][:_MAX_ENTITIES]
    except (OSError, ValueError, TypeError):
        logger.warning("Optional people references unavailable")
        return []


def entity_catalog(space: dict | None = None, *, people: list[dict] | None = None) -> list[dict]:
    """Combine caller-supplied registry projections; no disk or network access."""
    space = space if isinstance(space, dict) else {}
    catalog = {}
    for row in people or []:
        if not isinstance(row, dict):
            continue
        try:
            reference = MemorySubject.model_validate({key: row[key] for key in ("type", "id", "label") if key in row})
        except ValueError:
            continue
        if reference.type != "person":
            continue
        catalog[("person", reference.id)] = {**reference.model_dump(exclude_none=True),
            "reference_status": "registered", "presence": "unconfirmed"}
    for peer in space.get("peers") or []:
        if not isinstance(peer, dict) or not isinstance(peer.get("unit_id"), str):
            continue
        try:
            reference = MemorySubject(type="agent", id=peer["unit_id"],
                                      label=peer.get("name") or peer["unit_id"])
        except ValueError:
            continue
        catalog[("agent", reference.id)] = {**reference.model_dump(exclude_none=True),
            "reference_status": "registered"}
    return [catalog[key] for key in sorted(catalog)][: _MAX_ENTITIES]


def _reference(entry: dict, catalog: dict) -> dict:
    result = deepcopy(entry)
    subject = entry.get("subject")
    if not isinstance(subject, dict):
        result["reference_status"] = "unlinked"
        return result
    key = (subject.get("type"), subject.get("id"))
    resolved = catalog.get(key)
    if subject.get("type") in {"person", "agent"}:
        result["reference_status"] = "registered" if resolved else "unknown"
        result["resolved_label"] = resolved.get("label", subject.get("id")) if resolved else subject.get("id")
        if subject.get("type") == "person":
            result["presence"] = "unconfirmed"
    else:
        result["reference_status"] = "user_defined"
        result["resolved_label"] = subject.get("label") or subject.get("id")
    return result


def _remembered_entities(memory: dict) -> list[dict]:
    """Offer currently referenced environment entities without a second registry."""
    catalog = {}
    for entry in memory.get("entries", []):
        if not isinstance(entry, dict) or entry.get("topic") != "environment":
            continue
        try:
            subject = MemorySubject.model_validate(entry.get("subject"))
        except ValueError:
            continue
        if subject.type not in {"place", "object", "area"}:
            continue
        key = (subject.type, subject.id)
        catalog[key] = {**subject.model_dump(exclude_none=True), "reference_status": "user_defined"}
    return [catalog[key] for key in sorted(catalog)]


def _observations(space: dict, now: float) -> list[dict]:
    """Recheck observation freshness, preserving the original observation time."""
    result = []
    seen = set()
    candidates = list(space.get("environment") or [])
    for peer in space.get("peers") or []:
        if isinstance(peer, dict) and isinstance(peer.get("state_summary"), dict):
            summary = peer["state_summary"]
            values = {key: deepcopy(value) for key, value in summary.items()
                      if key not in {"status", "as_of", "validity"}}
            candidates.append({"source": peer.get("unit_id"), **{key: summary[key] for key in
                               ("status", "as_of", "validity") if key in summary}, "values": values})
    for row in candidates:
        if not isinstance(row, dict) or not isinstance(row.get("source"), str) or row["source"] in seen:
            continue
        seen.add(row["source"])
        observed = row.get("as_of")
        valid_time = (type(observed) in (float, int) and math.isfinite(observed)
                      and 0 < observed <= now + 5)
        current = summary_is_current(row, now)
        status = ("current" if current else "stale" if valid_time and
                  row.get("status") in {"current", "stale"} else "unknown")
        projected = {"source": row["source"], "status": status}
        if valid_time:
            projected["as_of"] = observed
        if current:
            if row.get("validity") == "until_changed":
                projected["validity"] = "until_changed"
            if isinstance(row.get("values"), dict):
                projected["values"] = deepcopy(row["values"])
        result.append(projected)
        if len(result) >= _MAX_OBSERVATIONS:
            break
    return result


def cognition_context(role: str, *, long_term: dict | None = None, space: dict | None = None,
                      history: dict | None = None, entities: list[dict] | None = None,
                      now: float | None = None, space_id: str = "main") -> dict:
    """Project remembered knowledge, interaction history and fresh observations.

    Callers normally pass the already-read semantic memory. Explicit omission
    reads only that role's existing memory; entity resolution itself is pure.
    """
    if role not in _ROLES:
        raise ValueError("unknown agent role")
    memory = long_term if long_term is not None else long_term_context(role, space_id)
    space = space if isinstance(space, dict) else {}
    history = history if isinstance(history, dict) else {}
    instant = time.time() if now is None else now
    references = entity_catalog(space, people=entities)
    # Explicit supplied agent references supplement a registry projection. Their
    # origin must be the trusted caller, never a persisted memory's free text.
    for entity in entities or []:
        if not isinstance(entity, dict) or entity.get("type") != "agent":
            continue
        try:
            reference = MemorySubject.model_validate({key: entity[key] for key in ("type", "id", "label") if key in entity})
        except ValueError:
            continue
        if not any(row["type"] == "agent" and row["id"] == reference.id for row in references):
            references.append({**reference.model_dump(exclude_none=True), "reference_status": "registered"})
    known_references = {(row["type"], row["id"]) for row in references}
    references.extend(row for row in _remembered_entities(memory)
                      if (row["type"], row["id"]) not in known_references)
    references = references[:_MAX_ENTITIES]
    catalog = {(row["type"], row["id"]): row for row in references}
    remembered = [_reference(row, catalog) for row in memory.get("entries", []) if isinstance(row, dict)]
    relationships = [row for row in remembered if row.get("topic", "general") == "relationship"]
    knowledge = [row for row in remembered if row.get("topic", "general") == "environment"]
    interactions = [deepcopy(row) for row in (space.get("interaction_history") or {}).get("events", [])
                    if isinstance(row, dict)][-12:]
    observations = _observations(space, instant)
    past = [{**deepcopy(row), "status": "historical"} for row in history.get("observations", [])
            if isinstance(row, dict)][-3:]
    discoveries = [{**deepcopy(row), "status": "historical"} for row in space.get("recent_discoveries", [])
                   if isinstance(row, dict)][-6:]
    unavailable = memory.get("status") == "unavailable"
    return {
        "revision": memory.get("revision"), "namespace": deepcopy(memory.get("namespace", [space_id, role])),
        "entities": references,
        "relationships": {"status": "unavailable" if unavailable else "available" if relationships or interactions else "empty",
                          "entries": relationships, "interactions": {"kind": "history", "events": interactions}},
        "environment": {"status": "available" if knowledge or observations or past or discoveries else
                        "unavailable" if unavailable else "empty",
                        "known": knowledge, "observations": observations,
                        "history": {"kind": "history", "observations": past, "discoveries": discoveries,
                                    "summary": str(history.get("summary") or "")}},
    }


def management_cognition(role: str, *, space_id: str = "main", space: dict | None = None,
                         history: dict | None = None, entities: list[dict] | None = None,
                         now: float | None = None) -> dict:
    """Administrator projection, using the same current memory and references."""
    references = load_people_entities(space_id) if entities is None else entities
    return cognition_context(role, long_term=management_context(role, space_id), space=space,
                             history=history, entities=references, now=now, space_id=space_id)
