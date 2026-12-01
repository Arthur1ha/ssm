"""Single source of lamp action parameters for chat, buttons and autonomy."""

from typing import Any

from copy import deepcopy
from edge.lamp_contract import ACTION_SCHEMAS, BLINK_DEFAULT, valid_params

PHYSICAL_TIMEOUT = 20.0

# Public subset and its tool association live here; hardware argument limits
# are the versioned firmware contract, consumed by the receiver as well.
LAMP_SKILLS = {
    "SET_STEADY": {"tool": "set_led_steady", "id": "set_light_steady", "name": "常亮",
                   "description": "一次设置常亮，可同时指定完整 RGB 和亮度。省略 RGB 或亮度时沿用固件保存的上次有效常亮值；RGB须整组提供且不能全黑，亮度范围1–255；需要熄灭时使用关灯。不先开灯再调色。成功后结束本次调整"},
    "TURN_OFF": {"tool": "turn_off_led", "id": "turn_off_light", "name": "关灯",
                 "description": "关闭灯环并停止闪烁，保留上次有效常亮颜色和亮度；无业务参数"},
    "BLINK": {"tool": "blink_led", "id": "blink_light", "name": "闪烁",
              "description": "默认持续闪烁（count=0），直到常亮或关灯；回执确认已启动。仅明确指定正整数次数时，闪完恢复先前灯光并确认完成"},
}

PHYSICAL_ACTIONS = {
    action: {"tool": metadata["tool"], "timeout": PHYSICAL_TIMEOUT}
    for action, metadata in LAMP_SKILLS.items()
}

TOOL_DECLARATIONS = {
    metadata["tool"]: {
        "action": action, "role": "user_or_reactive", "persistent": False,
        "timeout": PHYSICAL_ACTIONS[action]["timeout"], "result_type": "edge_result",
        "description": metadata["description"], "params_schema": ACTION_SCHEMAS[action],
    }
    for action, metadata in LAMP_SKILLS.items()
}
TOOL_DECLARATIONS.update({
    "list_peers": {"role": "user_or_reactive", "persistent": False, "timeout": 3.0,
                   "result_type": "snapshot", "description": "查询同空间在线同伴和公开技能",
                   "params_schema": {"type": "object", "properties": {}}},
    "get_space_context": {"role": "user_or_reactive", "persistent": False, "timeout": 3.0,
                          "result_type": "snapshot", "description": "重新读取同伴、环境和有效用户要求",
                          "params_schema": {"type": "object", "properties": {}}},
    "request_peer_skill": {"role": "user_or_reactive", "persistent": False,
                           "timeout": 30.0, "result_type": "peer_result",
                           "description": "请求同伴公开技能；实际结果 ok 后才继续依赖动作",
                           "params_schema": {"type": "object",
                                             "required": ["target_unit_id", "skill_id", "params"],
                                             "properties": {"target_unit_id": {"type": "string"},
                                                            "skill_id": {"type": "string"},
                                                            "params": {"type": "object"},
                                                            "request_id": {"type": "string"}}}},
    "send_message": {"role": "user_or_reactive", "persistent": False,
                     "timeout": 3.0, "result_type": "message_delivery",
                     "description": "给同空间智能体发一条短消息；投递成功不等于对方答应或完成动作",
                     "params_schema": {"type": "object", "required": ["target", "content"],
                                       "properties": {"target": {"type": "string"},
                                                      "content": {"type": "string", "maxLength": 1000},
                                                      "reply_to": {"type": "string"},
                                                      "interaction_kind": {"type": "string", "enum": ["message", "game_invite"]},
                                                      "game_id": {"type": "string"},
                                                      "decision_reason": {"type": "string", "maxLength": 300},
                                                      "evidence_refs": {"type": "array", "maxItems": 8,
                                                                        "items": {"type": "string"}}}}},
})

def valid_auxiliary_params(tool: str, params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    if tool in {"list_peers", "get_space_context"}:
        return not params
    if tool == "request_peer_skill":
        return (set(params) <= {"target_unit_id", "skill_id", "params", "request_id"}
                and isinstance(params.get("target_unit_id"), str)
                and bool(params["target_unit_id"])
                and isinstance(params.get("skill_id"), str)
                and bool(params["skill_id"])
                and isinstance(params.get("params"), dict)
                and ("request_id" not in params or isinstance(params["request_id"], str)))
    if tool == "send_message":
        return (set(params) <= {"target", "content", "reply_to", "interaction_kind", "game_id",
                               "decision_reason", "evidence_refs"}
                and isinstance(params.get("target"), str)
                and 0 < len(params["target"]) <= 120
                and isinstance(params.get("content"), str)
                and 0 < len(params["content"].strip()) <= 1000
                and params.get("interaction_kind", "message") in {"message", "game_invite"}
                and ("decision_reason" not in params or
                     isinstance(params["decision_reason"], str) and 0 < len(params["decision_reason"].strip()) <= 300)
                and ("evidence_refs" not in params or
                     isinstance(params["evidence_refs"], list) and 0 < len(params["evidence_refs"]) <= 8
                     and all(isinstance(ref, str) and 0 < len(ref) <= 200 for ref in params["evidence_refs"]))
                and ((params.get("interaction_kind", "message") == "game_invite"
                      and isinstance(params.get("game_id"), str)) or
                     (params.get("interaction_kind", "message") == "message"
                      and params.get("game_id") is None))
                and ("reply_to" not in params or
                     (isinstance(params["reply_to"], str) and
                      0 < len(params["reply_to"]) <= 100)))
    return False


def lamp_skill(action: str) -> dict:
    metadata = LAMP_SKILLS[action]
    parameter_labels = {'count': '次数', 'r': '红色', 'g': '绿色', 'b': '蓝色', 'brightness': '亮度', 'state': '目标状态'}
    return {"id": metadata["id"], "name": metadata["name"],
            "description": metadata["description"], "tags": ["actuator", "light"],
            "parameter_labels": {key: parameter_labels[key] for key in ACTION_SCHEMAS[action]['properties']},
            "params_schema": deepcopy(ACTION_SCHEMAS[action]), "invoke": {"action": action}}


def valid_lamp_params(action: str, params: Any, *, card: dict | None = None) -> bool:
    schemas = ACTION_SCHEMAS if card is None else {
        skill["invoke"]["action"]: skill["params_schema"] for skill in card["skills"]}
    return valid_params(action, params, schemas=schemas)


def fsm_allows(card: dict, current_ism: str, action: str, params: dict) -> bool:
    """Precheck declared transitions; the edge ISM remains final authority."""
    machine = card.get("state_machine") or {}
    from cloud.cards.state_machine import primary_region
    transitions = primary_region(machine).get("transitions", [])
    if not transitions:
        return False
    for edge in transitions:
        if edge.get("src") != current_ism or edge.get("action") != action:
            continue
        return True
    return False
