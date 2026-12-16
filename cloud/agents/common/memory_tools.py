"""Native role tools for explicit, durable facts; no second inference loop."""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from cloud.agents.common.memory.models import MemorySubject, MemoryTopic


class RememberFact(BaseModel):
    """记住本轮用户明确提供的长期事实或稳定偏好，跨会话供当前角色持续参考。

    不保存临时动作、当前活动指令、推测或同伴消息；不替代行为教导。
    纠正已知偏好时沿用其 key。来源由服务端绑定，不接受模型声称的权限或来源。
    """
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    content: str = Field(min_length=1, max_length=500)
    kind: Literal["preference", "fact"] = "preference"
    topic: MemoryTopic | None = Field(default=None,
        description="general 为一般记忆，relationship 为人物/同伴关系，environment 为环境知识；纠正时省略保留原分类。")
    subject: MemorySubject | None = Field(default=None,
        description="关系引用已知 person/agent 的稳定标识；环境可关联 place/object/area。引用不证明当前身份或在场。")


class ForgetFact(BaseModel):
    """按本轮用户明确要求撤回当前角色指定 key 的长期事实或偏好，保留修改记录。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


SCHEMAS = {"remember_fact": RememberFact, "forget_fact": ForgetFact}
DISPLAY_NAMES = {"remember_fact": "保存长期记忆", "forget_fact": "撤回长期记忆"}


class _MemoryContextExpired(Exception):
    pass


async def execute_memory_tool(name, params, step_id, *, role, run, execution_context):
    if name not in SCHEMAS:
        return None
    from cloud.agents.common.agent_context import memory_context
    from cloud.agents.common.runner import invoke_blocking
    from cloud.agents.common.memory import remember, forget
    from cloud.space.user_goals import get_goal_registry

    trusted = memory_context(execution_context)
    peer_request = (isinstance(execution_context, dict) and execution_context.get("peer_request_id"))
    peer_event = (trusted.trigger_event or {}).get("id") == "peer.message"
    if (trusted.origin_kind != "user_delegated" or not trusted.session_id
            or run.origin_kind != "user_delegated" or peer_request or peer_event):
        return {"result": "rejected", "error": "direct_user_memory_required"}
    if ((trusted.expires_at and trusted.expires_at <= time.time())
            or run.deadline <= time.time()):
        return {"result": "timeout", "error": "session_expired"}
    get_goal_registry().check(run.goal_revision)
    source_text = run.goal + ("\n用户补充：" + run.supplement if run.supplement else "")
    if not source_text.strip():
        return {"result": "rejected", "error": "memory_source_required"}
    source = {"run_id": run.run_id, "user_text": source_text,
              "step_id": step_id, "ts": time.time()}

    def ensure_current():
        get_goal_registry().check(run.goal_revision)
        if ((trusted.expires_at and trusted.expires_at <= time.time()) or run.deadline <= time.time()):
            raise _MemoryContextExpired()

    def save():
        # Storage calls this after acquiring its lock, not before waiting for it.
        if name == "remember_fact":
            return remember(role, key=params["key"], content=params["content"],
                kind=params.get("kind", "preference"), source=source, space_id=trusted.space_id,
                **{key: params[key] for key in ("topic", "subject") if key in params},
                before_commit=ensure_current)
        return forget(role, key=params["key"], source=source, space_id=trusted.space_id,
                      before_commit=ensure_current)

    try:
        result = await invoke_blocking(save)
    except _MemoryContextExpired:
        return {"result": "timeout", "error": "session_expired",
                "result_kind": "configuration", "configuration_type": "memory",
                "message": "本轮请求已过期，未保存长期记忆"}
    except OSError:
        # atomic replace can succeed before directory fsync fails. Preserve
        # uncertainty and the original call ledger instead of retrying a new ID.
        return {"result": "unknown", "error": "memory_save_unconfirmed",
                "result_kind": "configuration", "configuration_type": "memory",
                "message": "长期记忆保存结果尚未确认"}
    except ValueError as exc:
        return {"result": "error", "error": "memory_save_failed",
                "result_kind": "configuration", "configuration_type": "memory",
                "message": "长期记忆尚未保存", "detail": type(exc).__name__}
    return {"result": "ok", "result_kind": "configuration", "configuration_type": "memory",
            "saved": True, "key": params["key"], "revision": result["revision"],
            "changed": result["changed"], "operation": name, "final": False}
