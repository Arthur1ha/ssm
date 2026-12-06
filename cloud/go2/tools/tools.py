import asyncio
import math
import base64
import json
import time
import uuid
from hashlib import sha256
from dataclasses import asdict, is_dataclass

from langchain_core.messages import HumanMessage

from cloud.go2.connection import go2
from cloud.go2.actions import (SPORT_COMMANDS, move_tool_schema,
                               validate_move_goal,
                               LED_DEFAULT_COLOR, LED_DEFAULT_DURATION)
from cloud.go2.control import control_lease
from cloud.space.execution import current_context, require_admin, require_persist

from cloud.go2.models import get_vision_llm

# ── 工具函数 ──────────────────────────────────────────────────────

_VALID_SPORT_CMDS = frozenset(SPORT_COMMANDS)
async def go2_sport(cmd: str) -> dict | str:
    if not go2.is_connected:
        return "Go2 未连接，请先建立连接"
    canonical = cmd if cmd in _VALID_SPORT_CMDS else None
    if canonical is None:
        return f"未知动作 {cmd}，支持: {', '.join(sorted(_VALID_SPORT_CMDS))}"
    from cloud.go2.tools.executor import execute_action
    result = await execute_action(canonical, context=current_context())
    if not isinstance(result, dict):
        return {"result": "error", "error": "invalid_device_result", "action": canonical}
    status = result.get("result", "error")
    # Keep the runtime's request/completion scope and uncertainty intact.
    payload = {**result, "action": canonical}
    if status == "ok":
        payload["message"] = f"已执行 {canonical}"
        return payload
    if status == "accepted":
        payload["message"] = f"指令已发送 {canonical}，尚未确认完成"
        return payload
    payload["error"] = result.get("error") or f"{canonical} 执行未完成"
    return payload


async def go2_move(direction: str, distance_m: float | None = None,
                   angle_deg: float | None = None, speed: float | None = None) -> dict:
    from cloud.go2.tools.executor import relative_move_context, validate_params
    from cloud.go2.movement import motion_controller
    params = {"direction": direction, **{key: value for key, value in {
        "distance_m": distance_m, "angle_deg": angle_deg, "speed": speed}.items()
        if value is not None}}
    validate_params(move_tool_schema(), params)
    validate_move_goal(params)
    from cloud.go2.actions import resolve_move_speed
    speed = resolve_move_speed(direction, speed)
    context = current_context()
    with relative_move_context(context, params):
        return await motion_controller.move_relative(direction, distance_m=distance_m,
            angle_deg=angle_deg, speed=speed, context=context)


_OBSERVE_SYSTEM_PROMPT = (
    "你是机器狗 Go2 的视觉感知模块。"
    "图像来自机器狗前置摄像头，视角较低（约 30cm 离地）。"
    "只报告画面可见的事实；单张图像不能确认雷达地图的通行空间，"
    "即使问题询问可达性，也不要断言目标可达或已到达。"
    "看到人或人脸时只描述可见外观、数量和位置，不能确认姓名、主人、陌生人或熟人关系。"
    "人物身份由独立人脸识别工具确认；衣着、外观、用户自称和历史记忆不能作为当前身份依据。"
    "问题含前面的、眼前、这个盒子等指代时，分别说明近处独立物品和远处同类物品，"
    "保留相对远近、位置和外观差异；不要把口语中的盒子或纸盒强行限定为棕色纸箱。"
    "有多个候选时不要擅自将背景堆叠纸箱认定为用户目标。"
    "根据问题简洁作答。"
)


async def go2_observe(question: str = "描述你看到的场景", *,
                      after_received_at: float | None = None) -> str:
    from langchain_core.messages import SystemMessage
    from cloud.go2.perception.vision import frame_is_fresh
    if after_received_at is not None:
        from cloud.go2.perception.visual_target import _capture_view
        jpeg, meta, _quality = await _capture_view(after_received_at=after_received_at,
                                                 high_resolution=True)
    else:
        captured = await go2.capture_perception_snapshot()
        if captured is None:
            return "无可用视频帧，请确认 Go2 已连接且视频流正常"
        jpeg, meta = captured
    if not frame_is_fresh({"ts": meta.get("captured_at")}):
        return "视频帧已过期，请等待新画面后重试"
    frame_b64 = base64.b64encode(jpeg).decode("ascii")
    resp = await get_vision_llm().ainvoke([
        SystemMessage(content=_OBSERVE_SYSTEM_PROMPT),
        HumanMessage(content=[
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{frame_b64}"}},
        ]),
    ])
    return resp.content


async def go2_life(action: str) -> dict:
    from cloud.go2.service import perform_life_control
    return await perform_life_control(action, current_context())


def go2_status() -> dict:
    return {"result": "ok", **go2.state_snapshot(), "telemetry": go2._robot_state}


# ── 导航工具 ─────────────────────────────────────────────────────

async def go2_tag_location(name: str) -> str:
    require_persist("save a location")
    if not go2.is_connected:
        return "Go2 未连接"
    odom = go2.odom
    if (not odom or go2.odom_received_at is None or
            time.monotonic() - go2.odom_received_at > 1.0 or
            go2.odom_frame_id != "odom"):
        return "暂无位置数据，请确认 Odom 订阅正常"
    from cloud.agents.go2.memory import spatial as spatial_memory
    return spatial_memory.tag_location(name, odom)


async def go2_navigate_to(name: str) -> dict:
    if not go2.is_connected:
        raise RuntimeError("Go2 未连接")
    context = current_context()
    control_lease.acquire(context)
    from cloud.go2.navigation.navigator import navigator
    result = await navigator.go_to(name, owner_session_id=context.session_id)
    return {"result": "ok" if result["status"] == "succeeded" else
            "error" if result["status"] == "failed" else result["status"], **result}


async def go2_navigate_to_coordinate(x: float, y: float,
                                    localization_session_id: str | None = None) -> dict:
    if not go2.is_connected:
        raise RuntimeError("Go2 未连接")
    context = current_context()
    if ((context.training_ref and not localization_session_id)
            or localization_session_id is not None and localization_session_id != getattr(go2, '_odom_session_id', None)):
        return {'result': 'blocked', 'error': 'localization_session_changed',
                'message': '地图定位会话已变化，请重新设置此行为的坐标。'}
    control_lease.acquire(context)
    from cloud.go2.navigation.navigator import navigator
    result = await navigator.go_to_coordinate(x, y, owner_session_id=context.session_id)
    return {"result": "ok" if result["status"] == "succeeded" else
            "error" if result["status"] == "failed" else result["status"], **result}


async def go2_navigate_to_visible_target(target: str, decision_reason: str | None = None,
                                       max_advance_m: float | None = None) -> dict:
    """Use search when metric navigation cannot obtain a usable map/location."""
    from cloud.agents.common.effects import current_effect
    from cloud.agents.go2.workflows.search import current_search_request, search_request
    from cloud.go2.navigation.target_approach import navigate_to_visible_target
    from cloud.go2.navigation.navigator import navigator
    from cloud.go2.tools.executor import execute_tool, validate_execution_context, normalize_result
    from cloud.go2.tools.registry import get_tool_spec, VISUAL_NAVIGATION_TIMEOUT_S
    from cloud.observability import emit_agent_event

    started = time.time()
    session = getattr(go2, '_odom_session_id', None)
    async with asyncio.timeout(VISUAL_NAVIGATION_TIMEOUT_S):
        options = {'allow_reobservation': False}
        if max_advance_m is not None:
            options['max_advance_m'] = max_advance_m
        result = await navigate_to_visible_target(target, **options)
    if not isinstance(result, dict):
        return normalize_result('go2_navigate_to_visible_target', result)
    recoverable = {
        'localization_unavailable', 'map_unavailable',
        'object_returns_unavailable', 'target_lidar_disagreement',
        'position_uncertainty_excessive', 'ground_ray_unreliable',
        'ground_intersection_unreliable', 'pose_invalid', 'pose_3d_unavailable',
        'sensor_sample_unavailable', 'measured_floor_unavailable',
        'target_ground_unverified', 'target_outside_local_map', 'calibration_unavailable',
    }
    if result.get('result') not in {'blocked', 'error'} or result.get('reason') not in recoverable:
        return result
    # Terminal failed navigation may have moved; require a new stop receipt.
    # An unfinished or unknown action must first be reconciled under its own ID.
    receipts = [*(result.get('observation_moves') or [])]
    if result.get('navigation'):
        receipts.append(result['navigation'])
    if any(receipt.get('status') not in {'succeeded', 'failed', 'blocked'} for receipt in receipts):
        return result

    context = current_context()
    validate_execution_context(context)
    owner = control_lease.snapshot()
    if owner is not None and owner.owner_session_id != context.session_id:
        return {**result, 'reason': 'control_lease_changed', 'initial_navigation': result}
    if session is None or session != getattr(go2, '_odom_session_id', None):
        return {**result, 'reason': 'odom_session_mismatch', 'initial_navigation': result}
    parent = current_search_request()
    deadline = min(started + get_tool_spec('go2_navigate_to_visible_target').timeout_s - 5,
                   parent[1] if parent else float('inf'), context.expires_at or float('inf'))
    if time.time() >= deadline:
        return result
    stop = await navigator.stop_and_confirm(owner_session_id=context.session_id)
    if stop.get('result') != 'ok':
        return {'result': 'accepted', 'reason': 'stop_unconfirmed', 'target': target,
                'stop': stop, 'initial_navigation': result}
    # Stopping awaits telemetry; the session/authority may change during it.
    validate_execution_context(context)
    if session != getattr(go2, '_odom_session_id', None):
        return {**result, 'reason': 'odom_session_mismatch', 'initial_navigation': result}
    owner = control_lease.snapshot()
    if owner is not None and owner.owner_session_id != context.session_id:
        return {**result, 'reason': 'control_lease_changed', 'initial_navigation': result}
    if time.time() >= deadline:
        return result
    effect = current_effect()
    identity = list(effect[1]) if effect else [context.session_id, parent[0] if parent else uuid.uuid4().hex]
    search_id = 'visual_search_' + sha256('\0'.join([*identity, target]).encode()).hexdigest()[:32]
    emit_agent_event('navigation.fallback', tool='go2_navigate_to_visible_target',
                     fallback_tool='go2_find_object', reason=result['reason'],
                     task_id=search_id, target=target, deadline=deadline)
    if max_advance_m is not None and any(
            type(r.get('distance_m')) not in (int, float)
            or not math.isfinite(r['distance_m']) or r['distance_m'] < 0 for r in receipts):
        return result
    travelled = sum(float(r.get('distance_m') or 0) for r in receipts)
    remaining = None if max_advance_m is None else max_advance_m - travelled
    if remaining is not None and remaining <= 0:
        return result
    with search_request(search_id, deadline, max_advance_m=remaining):
        parent_params = {'target': target, **({'decision_reason': decision_reason} if decision_reason is not None else {}),
                         **({'max_advance_m': max_advance_m} if max_advance_m is not None else {})}
        searched = await execute_tool('go2_find_object', {'target': target}, context=context,
                                     training_parent=('VISUAL_NAVIGATE', parent_params))
    if max_advance_m is not None:
        searched = {**searched, 'max_advance_m': max_advance_m,
                    'arrived': searched.get('result') == 'ok' and searched.get('outcome') == 'nearby'}
    return {**searched, 'fallback': {'tool': 'go2_find_object', 'reason': result['reason'],
                                    'task_id': search_id}, 'initial_navigation': result}


async def go2_find_object(target: str) -> dict:
    """Await the one server-owned search graph, including final arrival proof."""
    from cloud.agents.go2.workflows.search import run_search
    return await run_search(target)


async def go2_push_cargo(cargo: str, destination: str | None = None,
                         distance_m: float | None = None, operation: str = 'assess') -> dict:
    """Execute the role Graph's explicit cargo operation without adding moves."""
    from cloud.go2.navigation.cargo_push import push_cargo
    return await push_cargo(cargo, destination, distance_m, operation=operation)


def go2_list_locations() -> str:
    from cloud.agents.go2.memory import spatial as spatial_memory
    locs = spatial_memory.list_locations()
    if not locs:
        return "暂无保存的地点，请先用 go2_tag_location 保存地点"
    return "\n".join(
        f"- {loc['name']} ({loc['x']:.2f}, {loc['y']:.2f})" for loc in locs
    )


async def go2_set_led(color: str = LED_DEFAULT_COLOR, duration: int = LED_DEFAULT_DURATION) -> str:
    if not go2.is_connected:
        raise RuntimeError("Go2 未连接")
    await go2.set_led(color, duration)
    return {"result": "accepted", "message": "机身灯指令已发送，未确认物理灯状态"}


# ── 身份工具 ──────────────────────────────────────────────────────

async def go2_recognize_person() -> dict:
    from cloud.go2.perception.identity import identity_skill
    snapshot = await identity_skill.recognize_now()
    return _identity_result(snapshot)


def go2_list_people() -> dict:
    require_admin("read space people")
    from cloud.space.people.service import space_people
    people = [
        {"person_id": p.person_id, "name": p.name, "role": p.role, "face_count": p.face_count}
        for p in space_people.list_people()
    ]
    return {"result": "ok", "people": people}


def list_peers() -> dict:
    """Read the gateway's space-filtered view using this tool's trusted identity."""
    from cloud.peers.gateway import list_visible_peers
    return {"result": "ok", "peers": list_visible_peers("go2")}


def get_space_context() -> dict:
    from cloud.api.main import _esp32_state
    from cloud.space.context import get_space_context as read_space
    return {"result": "ok", "space": read_space("go2", state=_esp32_state)}


def send_message(target: str, content: str, reply_to: str | None = None,
                 interaction_kind: str = "message", game_id: str | None = None,
                 decision_reason: str | None = None, evidence_refs: list[str] | None = None,
                 emotion: str = "neutral") -> dict:
    """Send an agent message under this process's fixed Go2 identity."""
    from cloud.api.main import get_agent_messenger
    messenger = get_agent_messenger()
    if messenger is None:
        return {"result": "error", "error": "message_bus_unavailable"}
    context = current_context()
    if context.origin_kind == "user_delegated" and context.expires_at <= time.time():
        return {"result": "blocked", "error": "session_expired"}
    return messenger.send_message("go2", target, content, reply_to,
                                  interaction_kind=interaction_kind, game_id=game_id, emotion=emotion,
                                  **({"decision_reason": decision_reason, "evidence_refs": evidence_refs}
                                     if interaction_kind == "game_invite" else {}))


async def request_peer_skill(target_unit_id: str, skill_id: str, params: dict,
                             request_id: str | None = None) -> dict:
    """Ask the trusted gateway for one peer action; never trust model role fields."""
    from cloud.peers.gateway import request_peer_skill as dispatch_peer_skill
    context = current_context()
    origin_kind = getattr(context, "origin_kind", "user_delegated")
    from cloud.agents.common.runner import invoke_blocking
    return await invoke_blocking(lambda: dispatch_peer_skill(
        initiator_unit_id="go2", target_unit_id=target_unit_id,
        skill_id=skill_id, params=params, context=context,
        origin_kind=origin_kind, request_id=request_id))


def _identity_result(snapshot) -> dict:
    payload = asdict(snapshot) if is_dataclass(snapshot) else dict(vars(snapshot))
    payload["result"] = {
        "recognized": "ok",
        "unknown": "ok",
        "idle": "ok",
        "rejected": "rejected",
        "disabled": "disabled",
        "error": "error",
    }.get(snapshot.status, snapshot.status)
    return payload


# ── 工具分发表 ────────────────────────────────────────────────────

TOOL_FN_MAP = {
    "go2_sport":                  go2_sport,
    "go2_move":                   go2_move,
    "go2_observe":                go2_observe,
    "go2_status":                 go2_status,
    "go2_life":                   go2_life,
    "go2_tag_location":           go2_tag_location,
    "go2_navigate_to":            go2_navigate_to,
    "go2_navigate_to_coordinate": go2_navigate_to_coordinate,
    "go2_navigate_to_visible_target": go2_navigate_to_visible_target,
    "go2_find_object": go2_find_object,
    "go2_push_cargo": go2_push_cargo,
    "go2_list_locations":         go2_list_locations,
    "go2_set_led":                go2_set_led,
    "go2_recognize_person":       go2_recognize_person,
    "go2_list_people":            go2_list_people,
    "list_peers":                 list_peers,
    "get_space_context":          get_space_context,
    "send_message":               send_message,
    "request_peer_skill":         request_peer_skill,
}
