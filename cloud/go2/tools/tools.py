import base64
import json
import time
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
    "看到人或人脸时描述可见外观、数量、位置、姿态、头部和身体朝向、手部状态及与周围物品的关系，"
    "不能确认姓名、主人、陌生人或熟人关系。"
    "环境与人物问题应报告支持判断的具体可见线索，将直接观察与可能解释分开；"
    "看不清、遮挡或无法判断时明确说明未知。单张画面不能证明持续活动、真实忙闲或互动意愿。"
    "人物身份由独立人脸识别工具确认；衣着、外观、用户自称和历史记忆不能作为当前身份依据。"
    "问题含前面的、眼前、这个盒子等指代时，分别说明近处独立物品和远处同类物品，"
    "保留相对远近、位置和外观差异；不要把口语中的盒子或纸盒强行限定为棕色纸箱。"
    "有多个候选时不要擅自将背景堆叠纸箱认定为用户目标。"
    "根据问题简洁作答。"
)


async def go2_observe(question: str = "描述你看到的场景", *,
                      after_received_at: float | None = None) -> dict:
    from langchain_core.messages import SystemMessage
    from cloud.agents.common.tool_results import model_error_details
    from cloud.go2.perception.vision import frame_is_fresh
    connection = getattr(go2, '_conn', None)
    session = getattr(go2, '_odom_session_id', None)
    snapshot = getattr(go2, 'state_snapshot', None)
    epoch = snapshot().get('epoch') if callable(snapshot) else None
    if after_received_at is not None:
        from cloud.go2.perception.visual_target import _capture_view
        jpeg, meta, _quality = await _capture_view(after_received_at=after_received_at,
                                                 high_resolution=True)
    else:
        captured = await go2.capture_perception_snapshot()
        if captured is None:
            return {'result': 'error', 'error': 'camera_frame_unavailable',
                    'message': '无可用视频帧，请确认 Go2 已连接且视频流正常'}
        jpeg, meta = captured
    evidence = {key: meta[key] for key in ('frame_id', 'source_frame_id', 'captured_at',
        'received_at', 'response_received_at', 'timestamp_source', 'image_source', 'width', 'height') if key in meta}
    evidence['camera_session_id'] = meta.get('odom_session_id', meta.get('camera_session_id', session))
    evidence['device_epoch'] = epoch
    if session is not None and evidence['camera_session_id'] != session:
        return {'result': 'blocked', 'error': 'observation_context_changed', 'observation': evidence,
                'message': '采集画面不属于当前设备连接，请重新观察'}
    if not frame_is_fresh({"ts": meta.get("captured_at")}):
        return {'result': 'error', 'error': 'camera_frame_expired', 'observation': evidence,
                'message': '视频帧已过期，请等待新画面后重试'}
    frame_b64 = base64.b64encode(jpeg).decode("ascii")
    try:
        resp = await get_vision_llm().ainvoke([
            SystemMessage(content=_OBSERVE_SYSTEM_PROMPT),
            HumanMessage(content=[
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{frame_b64}"}},
            ]),
        ])
    except Exception as exc:
        return {'result': 'error', 'error': type(exc).__name__, 'observation': evidence,
                **model_error_details(exc)}
    # Inference time does not renew or invalidate the original capture time.
    # Reconnection does retire its identity; never attach an old image to the
    # replacement camera's current device snapshot.
    if (getattr(go2, '_conn', None) is not connection
            or getattr(go2, '_odom_session_id', None) != session
            or callable(snapshot) and snapshot().get('epoch') != epoch):
        return {'result': 'blocked', 'error': 'observation_context_changed',
                'observation': evidence, 'message': '观察期间设备连接已变化，请重新观察'}
    if not isinstance(resp.content, str) or not resp.content.strip():
        return {'result': 'error', 'error': 'invalid_observation_result', 'observation': evidence}
    return {'result': 'ok', 'message': resp.content, 'observation': evidence}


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


async def go2_navigate(target_type: str, target: str | None = None,
                       x: float | None = None, y: float | None = None,
                       localization_session_id: str | None = None,
                       decision_reason: str | None = None,
                       max_advance_m: float | None = None) -> dict:
    """Delegate the destination to the one complete navigation skill."""
    from cloud.go2.navigation.skill import navigate
    params = {'target_type': target_type, **{key: value for key, value in {
        'target': target, 'x': x, 'y': y,
        'localization_session_id': localization_session_id,
        'decision_reason': decision_reason, 'max_advance_m': max_advance_m,
    }.items() if value is not None}}
    return await navigate(params, context=current_context())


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
        "disabled": "blocked",
        "searching": "blocked",
        "error": "error",
    }.get(snapshot.status, 'error')
    if snapshot.status == 'disabled':
        payload['reason'] = payload.get('error_code') or 'identity_not_configured'
    elif snapshot.status == 'searching':
        payload['reason'] = 'identity_search_in_progress'
    return payload


# ── 工具分发表 ────────────────────────────────────────────────────

TOOL_FN_MAP = {
    "go2_sport":                  go2_sport,
    "go2_move":                   go2_move,
    "go2_observe":                go2_observe,
    "go2_status":                 go2_status,
    "go2_life":                   go2_life,
    "go2_tag_location":           go2_tag_location,
    "go2_navigate":                go2_navigate,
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
