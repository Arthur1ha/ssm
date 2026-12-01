"""Model-visible lamp arguments; executor still validates the live domain state."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from cloud.esp32.tool_registry import TOOL_DECLARATIONS


def _physical_schema(name: str, tool: str, params_schema: dict | None = None, *,
                     include_evidence: bool = True, require_evidence: bool = False):
    declaration = TOOL_DECLARATIONS[tool]
    schema = declaration["params_schema"] if params_schema is None else params_schema
    fields = {}
    for key, definition in schema["properties"].items():
        annotation = (Literal[tuple(definition["enum"])] if "enum" in definition else
                      int if definition.get("type") == "integer" else str)
        required = key in schema.get("required", ()) and not (tool == "blink_led" and key == "count")
        if not required:
            annotation = annotation | None
        limits = {field: definition[source] for source, field in
                  (("minimum", "ge"), ("maximum", "le")) if source in definition}
        fields[key] = (annotation, Field(default=... if required else None, **limits))
    if include_evidence or require_evidence:
        fields["decision_reason"] = (str if require_evidence else str | None,
            Field(default=... if require_evidence else None, min_length=1, max_length=300,
                  description="本次选择的简短事实理由；游戏出题必须填写"))
        fields["evidence_refs"] = (list[str] if require_evidence else list[str] | None,
            Field(default=... if require_evidence else None, min_length=1, max_length=8,
                  description="引用本轮 space.decision_evidence 的 ref；游戏出题必须含观察依据"))
    @model_validator(mode="after")
    def complete_rgb(self):
        if declaration.get("action") != "SET_STEADY":
            return self
        values = [getattr(self, channel, None) for channel in ("r", "g", "b")]
        if any(value is not None for value in values) and not all(value is not None for value in values):
            raise ValueError("RGB must be provided together or omitted together")
        if declaration.get("action") == "SET_STEADY" and all(value == 0 for value in values):
            raise ValueError("常亮不能设置全黑，请使用关灯")
        return self

    return create_model(name, __doc__=declaration["description"],
                        __config__=ConfigDict(extra="forbid", strict=True,
                            json_schema_extra={key: schema[key] for key in ("dependentRequired", "not") if key in schema}),
                        __validators__={"complete_rgb": complete_rgb}, **fields)


TurnOffLed = _physical_schema("TurnOffLed", "turn_off_led")
SetLedSteady = _physical_schema("SetLedSteady", "set_led_steady")
BlinkLed = _physical_schema("BlinkLed", "blink_led")


class ListPeers(BaseModel):
    """查询当前空间的在线同伴及公开技能。"""


class GetSpaceContext(BaseModel):
    """读取同伴、环境及有效用户要求。"""


class RequestPeerSkill(BaseModel):
    """先用 list_peers 查询，再请求同伴公开技能；仅 ok 表示完成。"""
    target_unit_id: str
    skill_id: str
    params: dict


class SendMessage(BaseModel):
    """给同空间智能体发短消息；投递成功不表示接受或完成任务。

    邀请游戏时 interaction_kind=game_invite，game_id 取当前可玩列表，
    content 用自然语言说明玩法，不暴露代号；同伴接受后才按玩法执行动作。
    由当前人格和情境决定是否邀请，不用闪灯或提前设色冒充邀请。
    """
    target: str
    content: str = Field(min_length=1, max_length=1000)
    interaction_kind: Literal["message", "game_invite"] = "message"
    game_id: str | None = Field(default=None, description="邀请时填写 playable_games 中的 ID，仅供工具使用")
    decision_reason: str | None = Field(default=None, max_length=300,
        description="游戏邀请必填：依据当前情境说明为什么此时邀请")
    evidence_refs: list[str] | None = Field(default=None, max_length=8,
        description="游戏邀请必填：引用当前 space.decision_evidence 中的 ref")


SCHEMAS = {
    "turn_off_led": TurnOffLed,
    "set_led_steady": SetLedSteady,
    "blink_led": BlinkLed,
    "list_peers": ListPeers,
    "get_space_context": GetSpaceContext,
    "request_peer_skill": RequestPeerSkill,
    "send_message": SendMessage,
}


def visible_schemas(*, lighting_only: bool, card: dict | None = None,
                    user_delegated: bool = False, game_setup: bool = False) -> dict:
    from cloud.agents.lamp.state import PHYSICAL_TOOLS

    allowed = PHYSICAL_TOOLS if lighting_only else SCHEMAS.keys()
    schemas = {name: schema for name, schema in SCHEMAS.items() if name in allowed}
    from cloud.agents.common.training.tools import SCHEMAS as training_schemas
    schemas["apply_training"] = training_schemas["apply_training"]
    if not lighting_only and user_delegated:
        schemas.update(training_schemas)
    declared = ({(skill.get("invoke") or {}).get("action"): skill
                 for skill in card.get("skills", [])} if card is not None else None)
    for name in PHYSICAL_TOOLS & schemas.keys():
        action = TOOL_DECLARATIONS[name]["action"]
        if declared is not None and action not in declared:
            schemas.pop(name)
        else:
            params = declared[action]["params_schema"] if declared is not None else None
            schemas[name] = _physical_schema(SCHEMAS[name].__name__, name, params,
                include_evidence=game_setup or not user_delegated,
                require_evidence=game_setup)
    return schemas
