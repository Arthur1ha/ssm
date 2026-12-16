"""Administrator choice preferences consumed by the existing role Graphs.

These are relative preferences, not task goals, device capabilities or execution
permissions. Keeping their schema and explanation together avoids competing
definitions in the API, profile projection and role prompts.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


MotivationLevel = Literal["low", "balanced", "high"]
MOTIVATION_OPTIONS = [
    {"value": "low", "label": "较低"},
    {"value": "balanced", "label": "均衡"},
    {"value": "high", "label": "较高"},
]


class AutonomyPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sharing: Literal["reserved", "balanced", "proactive"] = "balanced"
    interruption: Literal["quiet", "balanced", "welcoming"] = "balanced"


AUTONOMY_SPECS = {
    "sharing": {
        "label": "分享发现",
        "description": "有可靠新发现和允许的交流机会时，影响是否主动分享。",
        "default": "balanced",
        "options": [
            {"value": "reserved", "label": "较少主动分享"},
            {"value": "balanced", "label": "适时分享"},
            {"value": "proactive", "label": "更愿意分享"},
        ],
    },
    "interruption": {
        "label": "主动打扰",
        "description": "有可信的忙碌或不回应线索时，影响非必要主动交流。",
        "default": "balanced",
        "options": [
            {"value": "quiet", "label": "尽量少打扰"},
            {"value": "balanced", "label": "结合情境"},
            {"value": "welcoming", "label": "更愿意开口"},
        ],
    },
}

PREFERENCE_GUIDANCE = (
    "identity.motivations 是管理员设定的长期关注方向，motivation_specs 解释其含义；"
    "low/balanced/high 表示较低、均衡、较高的相对优先程度，多个方向可以同时较高。"
    "仅在当前允许且满足原有前提的可选做法之间，结合本轮可信观察、记忆和自主指引权衡。"
    "较低不表示禁止，较高不表示必须行动；所有方向均衡时沿用原有判断。"
    "identity.autonomy_preferences.sharing 只影响有可靠新发现时的非必要主动分享："
    "reserved 较少主动分享，balanced 结合情境，proactive 更愿意分享有价值的发现。"
    "interruption 仅在本轮有可信忙碌或不回应线索时影响非必要主动交流："
    "quiet 优先等待，balanced 结合情境，welcoming 可以提出一次简短交流；"
    "未知忙闲不自行推断，明确拒绝后不继续追问或催促。"
    "这些偏好不抑制明确请求、必要问题或真实结果反馈，不改变原有机会频率、"
    "活动许可、执行权限、安全条件或固定响应；不启动新活动、"
    "不替换当前用户目标，也不恢复已中断任务。"
)
