"""SSM Card v1 normalization and validation at the discovery boundary."""

from __future__ import annotations

import logging
import math
import re
from copy import deepcopy
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)
_WIDGETS = {"led_color", "color_swatches", "connection", "joystick", "video", "map"}
_VIEWS = {"light_ring", "robot_pose", "image", "generic"}
_URL_KEYS = {"endpoint", "command_endpoint", "state_stream", "status_endpoint", "get"}


def _required_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Agent Card requires {label}")
    return value


def _same_origin_path(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.startswith("/api/") or value.startswith("//"):
        raise ValueError(f"{label} must be a same-origin /api/ path")
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.fragment or "\\" in value:
        raise ValueError(f"{label} must be a same-origin /api/ path")


def _same_origin_asset(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        raise ValueError(f"{label} must be a same-origin absolute path")
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.fragment or "\\" in value or ".." in parts.path.split("/"):
        raise ValueError(f"{label} must be a same-origin absolute path")


def _validate_velocity_control(transition: dict, transitions: list[dict]) -> None:
    control = transition['velocity_control']
    if (not transition.get('action') or not transition.get('training_disabled')
            or transition.get('safety') or transition.get('composable_skill')
            or transition.get('completion') != 'unavailable' or transition['src'] == transition['dst']):
        raise ValueError('velocity_control requires a non-teachable physical entry')
    if not isinstance(control, dict) or set(control) != {'action', 'prepare_action', 'stop_action', 'params_schema', 'directions'}:
        raise ValueError('invalid velocity_control declaration')
    if control['action'] != 'velocity':
        raise ValueError('unsupported velocity_control action')
    actions = {edge.get('action') for edge in transitions}
    if any(not isinstance(control[key], str) or control[key] not in actions for key in ('prepare_action', 'stop_action')):
        raise ValueError('velocity_control must reference declared preparation and stop actions')
    schema, directions = control['params_schema'], control['directions']
    if (not isinstance(schema, dict) or schema.get('type') != 'object'
            or schema.get('additionalProperties') is not False
            or set(schema.get('required', [])) != {'direction', 'speed'}
            or not isinstance(schema.get('properties'), dict) or set(schema['properties']) != {'direction', 'speed'}):
        raise ValueError('velocity_control requires direction/speed parameters')
    direction, speed = schema['properties']['direction'], schema['properties']['speed']
    if (not isinstance(direction, dict) or direction.get('type') != 'string'
            or not isinstance(directions, dict) or not directions
            or not isinstance(direction.get('enum'), list) or not direction['enum']
            or any(not isinstance(key, str) or not key for key in direction['enum'])
            or set(direction['enum']) != set(directions) or direction.get('default') not in directions):
        raise ValueError('velocity_control direction choices must match declared vectors')
    finite = lambda value: type(value) in (int, float) and math.isfinite(value)
    if (not isinstance(speed, dict) or speed.get('type') != 'number'
            or any(not finite(speed.get(key)) for key in ('minimum', 'maximum', 'default'))
            or not 0 < speed['minimum'] <= speed['default'] <= speed['maximum']):
        raise ValueError('velocity_control requires bounded speed and a valid default')
    for vector in directions.values():
        if (not isinstance(vector, dict) or set(vector) != {'vx', 'vy', 'vyaw', 'max_speed'}
                or any(not finite(vector[key]) for key in vector)
                or sum(vector[axis] != 0 for axis in ('vx', 'vy', 'vyaw')) != 1
                or any(vector[axis] not in (-1, 0, 1) for axis in ('vx', 'vy', 'vyaw'))
                or not speed['minimum'] <= vector['max_speed'] <= speed['maximum']
                or speed['default'] > vector['max_speed']):
            raise ValueError('velocity_control requires single-axis vectors and bounded directional speeds')


def _validate_region(sm: dict) -> None:
    _required_string(sm.get("state_field"), "state_machine.state_field")
    if "control_group_by" in sm and sm["control_group_by"] != "action":
        raise ValueError("region.control_group_by must be action")
    if "diagram_group" in sm:
        _required_string(sm["diagram_group"], "region.diagram_group")
    if "node_radius" in sm and (type(sm["node_radius"]) is not int or sm["node_radius"] <= 0):
        raise ValueError("region.node_radius must be a positive integer")
    states = sm.get("states")
    if not isinstance(states, list) or not states or any(not isinstance(s, str) or not s for s in states) or len(set(states)) != len(states):
        raise ValueError("state_machine.states must contain unique state names")
    if not isinstance(sm.get("transitions"), list):
        raise ValueError("state_machine.transitions must be an array")
    for transition in sm["transitions"]:
        if not isinstance(transition, dict) or transition.get("src") not in states or transition.get("dst") not in states:
            raise ValueError("transition src/dst must reference state_machine.states")
        if "id" in transition:
            _required_string(transition["id"], "transition.id")
        for field in ("trigger", "label"):
            _required_string(transition.get(field), f"transition.{field}")
        if "action" in transition and not isinstance(transition["action"], str):
            raise ValueError("transition.action must be a string")
        if "params" in transition and not isinstance(transition["params"], dict):
            raise ValueError("transition.params must be an object")
        for field in ("training_events", "training_fixed_params"):
            if field in transition and (not isinstance(transition[field], list) or any(not isinstance(item, str) or not item for item in transition[field])):
                raise ValueError(f"transition.{field} must be a string array")
        for field in ("graph_hidden", "safety", "available_only", "dispatch_only", "training_disabled", "composable_skill"):
            if field in transition and type(transition[field]) is not bool:
                raise ValueError(f"transition.{field} must be a boolean")
        if 'completion_state' in transition and transition['completion_state'] not in states:
            raise ValueError('transition.completion_state must reference a declared state')
        if 'skill_id' in transition:
            _required_string(transition['skill_id'], 'transition.skill_id')
        if any(field in transition for field in ('skill_id', 'completion_state')) and not transition.get('composable_skill'):
            raise ValueError('skill completion metadata requires composable_skill')
        if transition.get('composable_skill') and (not transition.get('skill_id')
                or transition.get('completion') != 'task_result' or not transition.get('completion_state')
                or transition.get('safety') or transition.get('training_disabled')):
            raise ValueError('composable task requires its skill and real completion declaration')
        for field in ("availability_key", "completion", "trigger_condition", "event_label", "guard_label"):
            if field in transition:
                _required_string(transition[field], f"transition.{field}")
        if "required_actor" in transition and transition["required_actor"] not in ("admin", "visitor"):
            raise ValueError("transition.required_actor must be admin or visitor")
        if not transition.get("action") and any(field in transition for field in ("required_actor", "availability_key", "available_only", "dispatch_only")):
            raise ValueError("automatic transitions cannot declare action controls")
        if 'velocity_control' in transition:
            _validate_velocity_control(transition, sm['transitions'])
    for field in ("available_actions_field", "blocked_actions_field", "manual_available_actions_field",
                  "manual_blocked_actions_field", "execution_field", "last_execution_field", "freshness_field", "until_field"):
        if field in sm:
            _required_string(sm[field], f"state_machine.{field}")
    if 'prepare_action' in sm:
        prepare = sm['prepare_action']
        if (not isinstance(prepare, dict) or set(prepare) != {'via', 'action'}
                or prepare.get('via') not in states):
            raise ValueError('state_machine.prepare_action must declare a known via state and action')
        _required_string(prepare.get('action'), 'state_machine.prepare_action.action')
    if not isinstance(sm.get("views", {}), dict):
        raise ValueError("state_machine.views must be an object")
    for state, view in sm.get("views", {}).items():
        if not isinstance(view, dict) or view.get("type") not in _VIEWS:
            raise ValueError(f"unsupported state view for {state}")
        if view["type"] == "image":
            _same_origin_asset(view.get("src"), f"state_machine.views.{state}.src")

def _validate_state_machine(sm: dict) -> None:
    if any(key in sm for key in ("state_field", "states", "transitions", "views", "layout", "initial")):
        raise ValueError("state_machine topology must be declared only in regions")
    for field in ("connection_field", "execution_field", "last_execution_field", "freshness_field"):
        if field in sm:
            _required_string(sm[field], f"state_machine.{field}")
    if "diagram" in sm:
        diagram = sm["diagram"]
        if not isinstance(diagram, dict) or any(
                type(diagram.get(key)) not in (int, float) or not math.isfinite(diagram[key]) or diagram[key] <= 0
                for key in ("width", "height")):
            raise ValueError("state_machine.diagram requires positive finite dimensions")
        if not isinstance(diagram.get("sections"), list):
            raise ValueError("diagram.sections must be an array")
        if "media_position" in diagram and diagram["media_position"] != "left":
            raise ValueError("diagram.media_position must be left when present")
        for section in diagram["sections"]:
            if (not isinstance(section, dict) or type(section.get("top")) not in (int, float)
                    or not math.isfinite(section["top"]) or not 0 <= section["top"] <= diagram["height"]):
                raise ValueError("diagram section must be positioned inside the canvas")
            _required_string(section.get("label"), "diagram.section.label")
    regions = sm.get("regions")
    if not isinstance(regions, list) or not regions:
        raise ValueError("state_machine.regions must be a nonempty array")
    by_id = {}
    for region in regions:
        if not isinstance(region, dict):
            raise ValueError("state region must be an object")
        region_id = _required_string(region.get("id"), "region.id")
        _required_string(region.get("label"), "region.label")
        if region_id in by_id:
            raise ValueError("state region IDs must be unique")
        _validate_region(region)
        if "retain_when_inactive" in region and type(region["retain_when_inactive"]) is not bool:
            raise ValueError("region.retain_when_inactive must be a boolean")
        by_id[region_id] = region
    _required_string(sm.get("primary_region"), "state_machine.primary_region")
    if sm["primary_region"] not in by_id:
        raise ValueError("state_machine.primary_region must reference a declared region")
    for region in regions:
        visited = {region["id"]}
        current = region
        while "parent" in current:
            parent = current["parent"]
            if (not isinstance(parent, dict) or parent.get("region") not in by_id
                    or parent.get("state") not in by_id[parent["region"]]["states"]):
                raise ValueError("region.parent must reference a declared region state")
            if parent["region"] in visited:
                raise ValueError("state region parents must not contain cycles")
            visited.add(parent["region"])
            current = by_id[parent["region"]]


def _validate_lamp_contract(card: dict, machine: dict) -> None:
    """Retained self-described lamp Cards obey the same firmware contract.

    Identify the declared physical region, never the unit name. A sensor or
    another device state machine remains subject to the generic Card schema.
    """
    if card["transport"]["kind"] != "mqtt":
        return
    retired = {"SET_STATE", "SET_COLOR"}
    if (any(skill["invoke"]["action"] in retired for skill in card["skills"])
            or any(edge.get("action") in retired
                   for item in machine["regions"] for edge in item["transitions"])):
        # These action identifiers belong to the retired lamp wire contract.
        # Old state names must not bypass the retained-card admission check.
        raise ValueError("retired lamp actions require the current three-action contract")
    region = next((item for item in machine["regions"]
                   if item["id"] == machine["primary_region"]), None)
    if (not region
            or region["state_field"] != "ism"
            or set(region["states"]) != {"OFF", "ON", "BLINKING"}):
        return
    from edge.lamp_contract import ACTION_SCHEMAS, valid_params
    from edge.ism import LED_TABLE, BLINK_DONE_TARGETS

    physical = [skill for skill in card["skills"] if skill["invoke"]["action"]]
    actions = {skill["invoke"]["action"] for skill in physical}
    commands = [edge for edge in region["transitions"] if edge.get("action")]
    if actions - ACTION_SCHEMAS.keys() or len(actions) != len(physical):
        raise ValueError("lamp skills must declare unique current physical actions")
    for skill in physical:
        if skill["params_schema"] != ACTION_SCHEMAS[skill["invoke"]["action"]]:
            raise ValueError("lamp skill parameter contract does not match current firmware")
    if {edge["action"] for edge in commands} != actions:
        raise ValueError("lamp skills and state transitions must declare the same actions")
    trigger_action = {"CMD_STEADY": "SET_STEADY", "CMD_OFF": "TURN_OFF", "CMD_BLINK": "BLINK"}
    expected = {(src, dst, trigger, trigger_action[trigger])
                for (src, trigger), dst in LED_TABLE.items() if trigger_action[trigger] in actions}
    declared = {(edge["src"], edge["dst"], edge["trigger"], edge["action"]) for edge in commands}
    if declared != expected or len(declared) != len(commands):
        raise ValueError("lamp state transitions must match current firmware")
    if any(not valid_params(edge["action"], edge.get("params", {})) for edge in commands):
        raise ValueError("lamp transition parameters must match current firmware")
    observations = [edge for edge in region["transitions"] if not edge.get("action")]
    returns = {("BLINKING", target, "BLINK_DONE") for target in BLINK_DONE_TARGETS} if "BLINK" in actions else set()
    if {(edge["src"], edge["dst"], edge["trigger"]) for edge in observations} != returns:
        raise ValueError("lamp feedback transitions must match current firmware")


def normalize_card(payload: dict) -> dict:
    """Validate the current static declaration and return a detached copy."""
    if not isinstance(payload, dict):
        raise ValueError("Agent Card must be an object")
    card = deepcopy(payload)
    version = card.get("card_schema_version")
    if type(version) is not int or version != 1:
        raise ValueError(f"unsupported card_schema_version: {version!r}")
    if "training_capabilities" in card:
        raise ValueError("derived training catalog does not belong in Agent Card")
    card["unit_id"] = _required_string(card.get("unit_id"), "unit_id")
    for field in ("device_id", "name", "description", "agent_type", "version"):
        _required_string(card.get(field), field)
    transport = card.get("transport")
    if not isinstance(transport, dict) or transport.get("kind") not in ("mqtt", "http"):
        raise ValueError("transport.kind must be mqtt or http")
    if transport["kind"] == "mqtt":
        _required_string(transport.get("task_topic"), "transport.task_topic")
    else:
        _same_origin_path(transport.get("endpoint"), "transport.endpoint")
    for key in _URL_KEYS & transport.keys():
        _same_origin_path(transport[key], f"transport.{key}")
    for key, value in card.get("services", {}).items():
        if key.endswith("endpoint"):
            _same_origin_path(value, f"services.{key}")

    skills = card.get("skills")
    if not isinstance(skills, list):
        raise ValueError("skills must be an array")
    observations = card.get("observations", [])
    if not isinstance(observations, list):
        raise ValueError("observations must be an array")
    for observation in observations:
        if (not isinstance(observation, dict) or
                not isinstance(observation.get("id"), str) or
                not isinstance(observation.get("fields"), dict) or
                any(value not in {"string", "boolean", "integer", "number"}
                    for value in observation["fields"].values())):
            raise ValueError("invalid observation declaration")
    for skill in skills:
        if not isinstance(skill, dict):
            raise ValueError("skill must be an object")
        if 'composable' in skill and type(skill['composable']) is not bool:
            raise ValueError('skill.composable must be a boolean')
        if 'parameter_labels' in skill and (not isinstance(skill['parameter_labels'], dict)
                or any(not isinstance(key, str) or not isinstance(value, str) or not value.strip()
                       for key, value in skill['parameter_labels'].items())):
            raise ValueError('invalid skill parameter labels')
        for field in ("id", "name", "description"):
            _required_string(skill.get(field), f"skill.{field}")
        if not isinstance(skill.get("tags"), list) or not isinstance(skill.get("params_schema"), dict) or not isinstance(skill.get("invoke"), dict):
            raise ValueError("skill requires tags, params_schema and invoke")
        if not isinstance(skill["invoke"].get("action"), str):
            raise ValueError("skill.invoke.action must be a string")
        override = skill["invoke"].get("transport")
        if override is not None:
            if not isinstance(override, dict) or override.get("kind") != "http":
                raise ValueError("skill.invoke.transport must be a trusted HTTP override")
            endpoint = override.get("endpoint")
            _same_origin_path(endpoint, "skill.invoke.transport.endpoint")
            # Only the service-owned lamp brain may receive a token through a
            # retained MQTT Card override. Device cards cannot route it elsewhere.
            match = re.fullmatch(r"/api/internal/esp32/([A-Za-z0-9_-]{1,64})/agent/tasks", endpoint)
            if not match or match.group(1) != card["unit_id"]:
                raise ValueError("skill.invoke.transport endpoint is not an allowed lamp service")

    sm = card.get("state_machine")
    if sm is not None:
        if not isinstance(sm, dict):
            raise ValueError("state_machine must be an object")
        _validate_state_machine(sm)
        _validate_lamp_contract(card, sm)
        by_skill = {skill['id']: skill for skill in skills}
        for region in sm['regions']:
            for edge in region['transitions']:
                if not edge.get('composable_skill'):
                    continue
                skill = by_skill.get(edge['skill_id'])
                if (skill is None or not skill.get('composable')
                        or skill['invoke']['action'] != edge.get('action')):
                    raise ValueError('composable transition must reference its declared public skill and action')
    for axis in card.get("modes", []):
        if not isinstance(axis, dict) or not isinstance(axis.get("options"), list):
            raise ValueError("mode axis requires options")
        if "set" in axis:
            raise ValueError("mode actions must use set_action")
        if "get" in axis:
            _same_origin_path(axis["get"], "mode.get")
        if "set_action" in axis:
            _required_string(axis["set_action"], "mode.set_action")
        if "state_field" in axis:
            _required_string(axis["state_field"], "mode.state_field")

    accepted = []
    if not isinstance(card.get("widgets", []), list):
        raise ValueError("widgets must be an array")
    for widget in card.get("widgets", []):
        if not isinstance(widget, dict) or widget.get("type") not in _WIDGETS:
            logger.warning("Skipping unsupported Card widget: %r", widget)
            continue
        try:
            kind = widget["type"]
            if not isinstance(widget.get("states", []), list):
                raise ValueError("widget.states must be an array")
            if widget.get("placement", "controls") not in ("controls", "media"):
                raise ValueError("widget.placement must be controls or media")
            for field in ("state_field", "available_actions_field", "blocked_actions_field", "availability_key",
                          "node_state", "enter_action", "exit_action"):
                if field in widget:
                    _required_string(widget[field], f"widget.{field}")
            if "enabled_when" in widget:
                conditions = widget["enabled_when"]
                scalar = lambda value: value is None or type(value) in (str, bool, int, float)
                if (not isinstance(conditions, dict) or not conditions or
                        any(not isinstance(key, str) or not key or not (
                            scalar(value) or isinstance(value, list) and value and all(scalar(item) for item in value))
                            for key, value in conditions.items())):
                    raise ValueError("widget.enabled_when must map fields to JSON scalars or scalar arrays")
            if kind in ("led_color", "color_swatches", "joystick"):
                _required_string(widget.get("action"), f"widget.{kind}.action")
            if kind == "connection":
                _same_origin_path(widget.get("status_endpoint"), "widget.connection.status_endpoint")
                _required_string(widget.get("connect_action"), "widget.connection.connect_action")
                _required_string(widget.get("disconnect_action"), "widget.connection.disconnect_action")
            if kind in ("video", "map"):
                _same_origin_path(widget.get("endpoint"), f"widget.{kind}.endpoint")
            from cloud.cards.state_machine import primary_region
            widget_machine = primary_region(sm) if sm else None
            if sm and "state_field" in widget:
                widget_machine = next((region for region in sm["regions"]
                                       if region["state_field"] == widget["state_field"]), None)
                if widget_machine is None:
                    raise ValueError("widget.state_field references an undeclared state region")
            if widget_machine and any(state not in widget_machine["states"] and state not in widget_machine.get("views", {}) for state in widget.get("states", [])):
                raise ValueError("widget.states references unknown state")
            if kind == "joystick" and "node_state" in widget:
                if not widget_machine or widget["node_state"] not in widget_machine["states"]:
                    raise ValueError("joystick.node_state references unknown state")
                for key in ("enter_action", "exit_action"):
                    _required_string(widget.get(key), f"joystick.{key}")
                    if not any(edge.get("action") == widget[key] for edge in widget_machine["transitions"]):
                        raise ValueError(f"joystick.{key} references an undeclared action")
        except ValueError as exc:
            logger.warning("Skipping invalid Card widget: %s", exc)
            continue
        accepted.append(widget)
    if "widgets" in card:
        card["widgets"] = accepted
    card.pop("online", None)
    card.pop("state", None)
    return card
