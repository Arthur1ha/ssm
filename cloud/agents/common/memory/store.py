"""Atomic semantic facts and preferences, separate from dialogue and episodes.

The namespace/key/value model follows LangGraph long-term memory. The existing
JSON persistence adapter provides durability here; role Graphs remain in charge
of deciding when a native memory tool is called. No retrieval, extraction or
model orchestration runs in this storage layer.
"""

from __future__ import annotations

from copy import deepcopy
from collections.abc import Callable
import math
import os
from pathlib import Path
import re
import time

from cloud.storage.json_files import (
    CorruptRecordError, locked_directory, read_record, record_path, write_record,
)
from .models import UNSET, association

MAX_ENTRIES = 32
MAX_CONTENT_CHARS = 500
MAX_SOURCE_TEXT_CHARS = 12000
_ROLES = frozenset({"go2", "lamp", "steward"})
_KINDS = frozenset({"preference", "fact"})
_NAMESPACE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KEY = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class MemoryRevisionConflict(ValueError):
    """An administrator attempted to overwrite a newer semantic-memory snapshot."""


def _check_revision(data: dict, expected_revision: int | None) -> None:
    if expected_revision is not None and (
            type(expected_revision) is not int or expected_revision != data["revision"]):
        raise MemoryRevisionConflict("memory was changed; reload before saving")


def _path(role: str, space_id: str) -> Path:
    if not isinstance(role, str) or role not in _ROLES:
        raise ValueError("invalid_memory_role")
    if not isinstance(space_id, str) or not _NAMESPACE.fullmatch(space_id):
        raise ValueError("invalid_memory_space")
    default = Path(__file__).resolve().parents[2] / "data" / "memory"
    return record_path(Path(os.environ.get("SSM_MEMORY_DIR", default)) / space_id, role)


def _key(key: str) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("invalid_memory_key")
    return key


def _text(value: str, field: str, limit: int) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > limit
            or any(ord(char) < 32 and char not in "\n\t" for char in value)):
        raise ValueError("invalid_memory_" + field)
    return value.strip()


def _timestamp(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _source(source: dict, *, persisted: bool = False) -> dict:
    """Accept provenance supplied by a trusted Graph tool or administrator API."""
    if not isinstance(source, dict):
        raise ValueError("invalid_memory_source")
    result = {
        "run_id": _text(source.get("run_id"), "source_run", 160),
        "user_text": _text(source.get("user_text"), "source_text", MAX_SOURCE_TEXT_CHARS),
        "ts": source.get("ts") if persisted else source.get("ts", time.time()),
    }
    if not _timestamp(result["ts"]):
        raise ValueError("invalid_memory_source_time")
    if "step_id" in source:
        result["step_id"] = _text(source["step_id"], "source_step", 160)
    return result


def _validate_entry(key: str, value: dict, revision: int) -> None:
    _key(key)
    if (not isinstance(value, dict) or value.get("key") != key
            or value.get("kind") not in _KINDS
            or type(value.get("revision")) is not int
            or not 1 <= value["revision"] <= revision
            or not _timestamp(value.get("created_at"))
            or not _timestamp(value.get("updated_at"))
            or value["updated_at"] < value["created_at"]):
        raise ValueError("invalid_memory_entry")
    _text(value.get("content"), "content", MAX_CONTENT_CHARS)
    association(value.get("topic", "general"), value.get("subject"))
    _source(value.get("source"), persisted=True)


def _load(path: Path, role: str, space_id: str) -> dict:
    data = read_record(path)
    if data is None:
        return {"schema_version": 1, "role": role, "space_id": space_id,
                "revision": 0, "entries": {}, "history": []}
    try:
        if (data.get("role") != role or data.get("space_id") != space_id
                or type(data.get("revision")) is not int or data["revision"] < 0
                or not isinstance(data.get("entries"), dict)
                or len(data["entries"]) > MAX_ENTRIES
                or not isinstance(data.get("history"), list)
                or len(data["history"]) != data["revision"]):
            raise ValueError("invalid_memory_record")
        for key, value in data["entries"].items():
            _validate_entry(key, value, data["revision"])
        rebuilt = {}
        for revision, change in enumerate(data["history"], 1):
            if (not isinstance(change, dict) or change.get("revision") != revision
                    or change.get("operation") not in {"remember", "forget"}
                    or not _timestamp(change.get("ts"))):
                raise ValueError("invalid_memory_history")
            _key(change.get("key"))
            _source(change.get("source"), persisted=True)
            if change["operation"] == "remember":
                _validate_entry(change["key"], change.get("entry"), revision)
                if change["entry"]["revision"] != revision:
                    raise ValueError("invalid_memory_history_revision")
                rebuilt[change["key"]] = change["entry"]
            elif rebuilt.pop(change["key"], None) is None:
                raise ValueError("invalid_memory_history_retraction")
        if rebuilt != data["entries"]:
            raise ValueError("invalid_memory_current_projection")
    except (ValueError, TypeError, KeyError) as exc:
        raise CorruptRecordError("invalid_long_term_memory:" + str(path)) from exc
    return data


def _context(data: dict, *, include_source_text: bool = False) -> dict:
    entries = sorted(data["entries"].values(), key=lambda row: row["key"])
    projection = []
    for row in entries:
        entry = deepcopy(row)
        entry.update(association(row.get("topic", "general"), row.get("subject")))
        # Exact original user wording belongs to the audit trail. Repeating it
        # for every durable fact would turn semantic memory back into a chat log.
        if not include_source_text:
            entry["source"] = {key: value for key, value in entry["source"].items()
                               if key != "user_text"}
        projection.append(entry)
    result = {"status": "available" if entries else "empty", "revision": data["revision"],
              "namespace": [data["space_id"], data["role"]], "entries": projection}
    retracted = {}
    for change in data["history"]:
        if change["operation"] == "forget":
            retracted[change["key"]] = change["revision"]
        else:
            retracted.pop(change["key"], None)
    if retracted:
        result["retracted_keys"] = [key for key, _revision in
            sorted(retracted.items(), key=lambda item: item[1], reverse=True)[:MAX_ENTRIES]]
    return result


def long_term_context(role: str, space_id: str = "main") -> dict:
    """Read current semantic memory only; audit history never enters a prompt."""
    path = _path(role, space_id)
    with locked_directory(path.parent):
        return _context(_load(path, role, space_id))


def management_context(role: str, space_id: str = "main") -> dict:
    """Project current entries with their source wording for administrator review."""
    path = _path(role, space_id)
    with locked_directory(path.parent):
        return _context(_load(path, role, space_id), include_source_text=True)


def remember(role: str, *, key: str, content: str, kind: str = "preference",
             source: dict, space_id: str = "main", before_commit: Callable[[], None] | None = None,
             expected_revision: int | None = None, topic: str | None = None,
             subject=UNSET) -> dict:
    """Upsert one explicitly learned fact; never silently evict another fact."""
    path = _path(role, space_id)
    key = _key(key)
    content = _text(content, "content", MAX_CONTENT_CHARS)
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ValueError("invalid_memory_kind")
    provenance = _source(source)
    with locked_directory(path.parent):
        data = _load(path, role, space_id)
        if before_commit is not None:
            before_commit()
        _check_revision(data, expected_revision)
        previous = data["entries"].get(key)
        previous_association = association((previous or {}).get("topic", "general"),
                                           (previous or {}).get("subject"))
        selected_topic = previous_association["topic"] if topic is None else topic
        selected_subject = (previous_association["subject"] if subject is UNSET else subject)
        if topic == "general" and subject is UNSET:
            selected_subject = None
        selected = association(selected_topic, selected_subject)
        if (previous and previous["content"] == content and previous["kind"] == kind
                and previous_association == selected):
            return {"result": "ok", "changed": False, "revision": data["revision"],
                    "entry": deepcopy(previous)}
        if previous is None and len(data["entries"]) >= MAX_ENTRIES:
            raise ValueError("long_term_memory_full")
        now = time.time()
        revision = data["revision"] + 1
        entry = {"key": key, "content": content, "kind": kind, "revision": revision,
                 "created_at": previous["created_at"] if previous else now,
                 "updated_at": max(now, previous["updated_at"]) if previous else now,
                 "source": provenance, **selected}
        data["entries"][key] = entry
        data["revision"] = revision
        data["history"].append({"revision": revision, "operation": "remember", "key": key,
                                "entry": deepcopy(entry), "source": provenance, "ts": now})
        write_record(path, data)
        return {"result": "ok", "changed": True, "revision": revision, "entry": deepcopy(entry)}


def forget(role: str, *, key: str, source: dict, space_id: str = "main",
           before_commit: Callable[[], None] | None = None,
           expected_revision: int | None = None) -> dict:
    """Retract a semantic fact while retaining its original and revision trail."""
    path = _path(role, space_id)
    key = _key(key)
    provenance = _source(source)
    with locked_directory(path.parent):
        data = _load(path, role, space_id)
        if before_commit is not None:
            before_commit()
        _check_revision(data, expected_revision)
        if key not in data["entries"]:
            return {"result": "ok", "changed": False, "revision": data["revision"]}
        del data["entries"][key]
        data["revision"] += 1
        data["history"].append({"revision": data["revision"], "operation": "forget", "key": key,
                                "source": provenance, "ts": time.time()})
        write_record(path, data)
        return {"result": "ok", "changed": True, "revision": data["revision"]}
