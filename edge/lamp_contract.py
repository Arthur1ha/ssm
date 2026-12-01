# Pure MicroPython-compatible lamp wire contract. No hardware or cloud imports.
# Three physical actions; steady parameters inherit the last effective values.

FSM_VERSION = 4
BYTE_MIN = 0
BYTE_MAX = 255
DEFAULT_ON_BRIGHTNESS = 30
BLINK_MIN = 0
BLINK_MAX = 20
BLINK_DEFAULT = 0  # Continuous until another lighting command; positive = cycles.

ACTION_SCHEMAS = {
    "SET_STEADY": {
        "type": "object", "required": [],
        "properties": {}, "additionalProperties": False,
        "dependentRequired": {"r": ["g", "b"], "g": ["r", "b"], "b": ["r", "g"]},
        "not": {"properties": {"r": {"const": 0}, "g": {"const": 0}, "b": {"const": 0}},
                "required": ["r", "g", "b"]},
    },
    "TURN_OFF": {
        "type": "object", "required": [],
        "properties": {}, "additionalProperties": False,
    },
    "BLINK": {
        "type": "object", "required": [],
        "properties": {"count": {"type": "integer", "minimum": BLINK_MIN,
                                  "maximum": BLINK_MAX, "default": BLINK_DEFAULT,
                                  "description": "0 表示持续闪烁，直到切换灯光；正整数表示闪烁次数"}},
        "additionalProperties": False,
    },
}
for _action, _keys in (("SET_STEADY", ("r", "g", "b", "brightness")),
                       ("BLINK", ("r", "g", "b"))):
    for _key in _keys:
        ACTION_SCHEMAS[_action]["properties"][_key] = {
            "type": "integer", "minimum": BYTE_MIN, "maximum": BYTE_MAX,
        }
# A steady command always produces light; darkness is the TURN_OFF action.
ACTION_SCHEMAS["SET_STEADY"]["properties"]["brightness"]["minimum"] = 1


def capabilities():
    result = []
    for action in ("SET_STEADY", "TURN_OFF", "BLINK"):
        schema = ACTION_SCHEMAS[action]
        result.append({"action": action, "params_schema": schema})
    return result


def valid_params(action, params, schemas=None):
    """Check the same limits on cloud and edge; edge retains wire defaults."""
    schema = (ACTION_SCHEMAS if schemas is None else schemas).get(action)
    if schema is None or not isinstance(params, dict):
        return False
    for key in schema.get("required", ()):
        if key not in params:
            return False
    for key, value in params.items():
        definition = schema["properties"].get(key)
        if definition is None:
            return False
        if definition["type"] == "integer":
            if type(value) is not int or not definition["minimum"] <= value <= definition["maximum"]:
                return False
        elif not isinstance(value, str) or value not in definition["enum"]:
            return False
    if action == "SET_STEADY":
        color_keys = ("r", "g", "b")
        supplied = sum(1 for key in color_keys if key in params)
        if supplied not in (0, 3):
            return False
        if supplied and not any(params[key] for key in color_keys):
            return False
    return True
