"""Draft-only edits in the game workspace. The role has no device tools."""
import asyncio
import time
from typing import Literal
from uuid import uuid4

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from cloud.agents.common.models import async_model_clients
from cloud.agents.common.runner import invoke_blocking
from cloud.api.auth import require_csrf, session_is_active
from cloud.peers.game_settings import (
    Branch, GameSettingsError, RpsBranches, get_rps_settings, validate_rps_branches,
)
from cloud.peers.games.role_graph import decide


class GamePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    unit_id: Literal["go2", "esp32_desk_led"]
    expected_revision: int = Field(ge=0)
    winner: Literal["go2", "lamp"] | None = None
    branches: RpsBranches
    message: str = Field(min_length=1, max_length=2000)


class DraftDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    go2: Branch | Literal["default", "keep"]
    lamp: Branch | Literal["default", "keep"]
    speech: str = Field(max_length=300, description="简述草稿改动或询问缺少的信息，不能声称已保存或执行。")


_INSTRUCTIONS = (
    "当前是石头剪刀布编辑器，只拟定胜负反馈草稿。没有正在进行的游戏，不执行设备、不改变规则。"
    "你是当前设备，'我'指用户，'你'指当前设备，'这里'指选中的获胜方 selected_winner。"
    "按获胜方返回 go2 和 lamp 两个字段。未要求修改的组填 keep，不能覆盖。"
    "当前为 null 表示默认。明确要求恢复默认时填 default。狗赢默认接近灯、挥手按灯后关灯；灯赢默认狗自主表演。"
    "自定义组替换整组默认，按顺序执行 1 到 6 步，每步含 unit_id、action、params。"
    "引用行为以 {unit_id,teaching_id} 代替单步，只从 behaviors 中选对应设备的 ID，不能复制行为定义。"
    "需条件或智能决定时返回对象 {mode,candidates,instructions,condition}，每个候选是一条上述步骤数组。"
    "conditions 需要两条候选，condition=first_round(首轮分胜负)或 rock/paper/scissors(胜方拳型)，"
    "成立用第一条，否则第二条，instructions 为空。agent 由胜方在一至两条候选中选择，可跳过，"
    "instructions 写用户偏好，省略 condition。修改候选时保留其他候选、规则和偏好。"
    "机器狗 unit_id=go2，action=go2_sport，params={cmd:gestures中的键}。起始站立，"
    "Sit 后须 RiseSit 再表演。灯 unit_id=esp32_desk_led，SET_STEADY 参数 r,g,b,brightness，"
    "BLINK 参数 r,g,b,count，TURN_OFF 参数空对象。RGB 为 0 到 255 整数、不可全黑，"
    "亮度 1 到 255，闪烁 1 到 20 次。不能满足、仅咨询或指代不明时两组都填 keep 并简短说明。"
)


def _check(request, session):
    if not session_is_active(session):
        raise HTTPException(403, "game_edit_forbidden")
    try:
        settings = get_rps_settings(session)
    except GameSettingsError as exc:
        raise HTTPException(exc.status_code, exc.code) from exc
    if not settings["can_edit"]:
        raise HTTPException(403, "game_edit_forbidden")
    if settings["revision"] != request.expected_revision:
        raise HTTPException(409, "game_revision_conflict")
    return settings


async def preview_rps(request: GamePreviewRequest, session: dict = Depends(require_csrf)):
    settings = await invoke_blocking(_check, request, session)
    try:
        await invoke_blocking(validate_rps_branches, request.branches, settings["gestures"])
    except ValueError as exc:
        raise HTTPException(422, "game_invalid_branches") from exc
    deadline = time.time() + 45
    try:
        async with async_model_clients():
            result = await asyncio.wait_for(decide(
                "go2" if request.unit_id == "go2" else "lamp", "rps_edit",
                {"unit_id": request.unit_id, "selected_winner": request.winner,
                 "branches": request.branches.model_dump(), "gestures": settings["gestures"],
                 "behaviors": settings.get("behaviors", [])},
                goal=request.message, schema=DraftDecision, instructions=_INSTRUCTIONS,
                thread_id=uuid4().hex, deadline=deadline,
                availability=lambda: session_is_active(session) and time.time() < deadline,
            ), timeout=45)
    except (TimeoutError, ValueError, RuntimeError) as exc:
        raise HTTPException(503, "game_preview_unavailable") from exc
    current = await invoke_blocking(_check, request, session)
    try:
        draft = DraftDecision.model_validate(result)
        branches = request.branches.model_dump()
        for winner in branches:
            edit = getattr(draft, winner)
            if edit != "keep":
                branches[winner] = None if edit == "default" else edit
        proposed = RpsBranches.model_validate(branches)
        await invoke_blocking(validate_rps_branches, proposed, current["gestures"])
    except ValueError as exc:
        raise HTTPException(422, "game_invalid_branches") from exc
    return {"branches": proposed.model_dump(), "speech": draft.speech}
