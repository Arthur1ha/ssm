"""Progressive views of the original run journal, without input size limits.

New business receipts are shown in full for their execution turn. Earlier
receipts remain addressable by their original step identity. Explicit detail
reads stay visible; no byte, step-count or page-count policy evicts them.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


READ_CONTEXT_TOOL = "read_run_context"
DISCLOSURE_GUIDANCE = (
    "run_context 是本运行原始步骤的完整索引，不是另一份执行回执。"
    "新收到的原生调用和回执完整展示；更早的原记录按 step_id 与字段引用按需读取。"
    "query保留教导查询当时的设备归属、已找到对象及缺失ID；同一作用域下已查明的结论无需反复查询，详情按原步骤读取。"
    "来源对象须沿其unit_id查询，不能拿其他设备的行为或任务ID到当前设备目录查询；历史查询不替代执行时复核。"
    "需要能力定义、参数、观察或子任务详情时，用 read_run_context 读取确切步骤和 JSON pointer；"
    "默认返回完整选中内容，只有明确提供 limit 才分页，不限制可读取的总长度或页数。"
    "主动读取的内容不会因为超过固定页数或字节数而退出上下文。"
    "未展开的细节不能补造成事实，已成功动作沿用原回执；"
    "unknown/timeout/executing 不能当作完成或换 ID 重做。"
)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


class ReadRunContext(BaseModel):
    """读取本运行完整步骤索引，或原参数/真实回执的确切字段，不执行设备。

    step_id 省略时返回索引；提供时 section 选择 params/result，pointer
    使用 JSON pointer（例如 /catalog/transitions/0）。默认完整读取；可显式
    用 offset/limit 分页。详情 chunk 是原字段的 JSON 文本，来源哈希相同的
    页面可拼接，没有固定页长上限或总页数上限。
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    step_id: str | None = Field(default=None, min_length=1)
    section: Literal["params", "result"] = "result"
    pointer: str = ""
    offset: int = Field(default=0, ge=0)
    limit: int | None = Field(default=None, ge=1)


def _source_steps(steps):
    return [step for step in steps if step.get("tool") != READ_CONTEXT_TOOL]


def _brief(value):
    """Project outcome fields by meaning; never shorten their values by size."""
    if not isinstance(value, dict):
        return {}
    fields = (
        "result", "result_kind", "task_id", "request_id", "run_id", "unit_id", "skill_id",
        "final", "device_result", "motion_performed", "progress", "arrived", "completed",
        "dispatched", "execution_phase", "body_state", "connected", "stop_confirmed",
        "behavior_graph_finished", "training_run_finished", "saved", "revision", "error", "message",
    )
    return {key: deepcopy(value[key]) for key in fields if key in value
            and (value[key] is None or isinstance(value[key], (str, bool, int, float)))}


def step_index(step) -> dict:
    identity = step.get("step_id") or step.get("tool_call_id")
    row = {
        "step_id": identity, "tool": step.get("tool"),
        "effectful": step.get("effectful", True),
        "dispatch_status": step.get("dispatch_status", "observed"),
        "result": _brief(step.get("result") or {"result": "unknown"}),
        "detail_refs": {field: {
            "step_id": identity, "section": field,
            "fields": list(step.get(field) or {}),
            "field_count": len(step.get(field) or {}),
        } for field in ("params", "result")},
    }
    if "final" in step:
        row["final"] = step["final"]
    result = step.get('result') or {}
    if step.get('tool') == 'list_training' and result.get('result') == 'ok':
        from cloud.agents.common.progress_facts import training_query_conclusions
        row['query'] = training_query_conclusions(result)
    return row


def _pointer(value, pointer):
    if not pointer:
        return value
    if not pointer.startswith("/"):
        raise ValueError("invalid_context_pointer")
    for encoded in pointer[1:].split("/"):
        if re.search(r"~(?![01])", encoded):
            raise ValueError("invalid_context_pointer")
        key = encoded.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            value = value[key]
        elif isinstance(value, list) and key.isdecimal() and (key == "0" or not key.startswith("0")):
            value = value[int(key)]
        else:
            raise KeyError(key)
    return value


def read_run_context(steps, arguments) -> dict:
    """Read original data in this run; pagination is chosen by the caller."""
    request = ReadRunContext.model_validate(arguments)
    sources = _source_steps(steps)
    if request.step_id is None:
        end = None if request.limit is None else request.offset + request.limit
        page = sources[request.offset:end]
        next_offset = request.offset + len(page)
        return {
            "result": "ok", "result_kind": "query", "context_kind": "step_index",
            "steps": [step_index(step) for step in page], "total": len(sources),
            "offset": request.offset, "has_more": next_offset < len(sources),
            "next_offset": next_offset if next_offset < len(sources) else None,
        }
    matches = [step for step in sources
               if (step.get("step_id") or step.get("tool_call_id")) == request.step_id]
    if len(matches) != 1:
        return {"result": "rejected", "result_kind": "query", "error": "context_step_not_found"}
    try:
        value = _pointer(matches[0].get(request.section) or {}, request.pointer)
    except (ValueError, KeyError, IndexError):
        return {"result": "rejected", "result_kind": "query", "error": "context_field_not_found"}
    encoded = _json(value)
    end = None if request.limit is None else request.offset + request.limit
    chunk = encoded[request.offset:end]
    next_offset = request.offset + len(chunk)
    return {
        "result": "ok", "result_kind": "query", "context_kind": "step_detail",
        "step_id": request.step_id, "section": request.section, "pointer": request.pointer,
        "source_sha256": sha256(encoded.encode()).hexdigest(), "encoding": "json",
        "offset": request.offset, "total_chars": len(encoded), "chunk": chunk,
        "has_more": next_offset < len(encoded),
        "next_offset": next_offset if next_offset < len(encoded) else None,
    }


def projected_steps(steps, *, execution_turn: int | None = None):
    """Separate fresh receipts from the journal using execution causality.

    A batch is shown in full, regardless of its count or size. Explicit reads
    are retained in their original order. Previously observed business steps
    are indexed in full and can be read again without dispatching an action.
    """
    entries = list(steps)
    sources = _source_steps(entries)
    if execution_turn is None:
        execution_turn = max((step.get("model_turn", 0) for step in sources), default=0)
    chosen = [step for step in entries if step.get("tool") == READ_CONTEXT_TOOL
              or step.get("model_turn", 0) == execution_turn]
    if len(chosen) == len(entries):
        return chosen, None
    index = {
        "total_steps": len(sources),
        "outcome_counts": dict(Counter((step.get("result") or {}).get("result", "unknown")
                                       for step in sources)),
        "steps": [step_index(step) for step in sources],
        "index_tool": READ_CONTEXT_TOOL,
        "unconfirmed_steps": [step_index(step) for step in sources
            if (step.get("result") or {}).get("result", "unknown") in {"unknown", "timeout", "executing"}
            or step.get("dispatch_status") in {"pending", "unknown"}],
    }
    return chosen, index
