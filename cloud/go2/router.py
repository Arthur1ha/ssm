"""cloud.go2.router — Go2 机器狗 FastAPI 路由。

负责 Go2 连接/断开/控制的 HTTP 端点与自主模式装配。
Card 构建和 MQTT retained 发布由 card.py 实现。
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ConfigDict

from cloud.go2.connection import go2
from cloud.go2.connection.playback import PlaybackError, playback_config, playback_viewers
from cloud.api.auth import require_csrf, session_is_active
from cloud.go2.mode.free_explore import drive
from cloud.go2.perception.vision import vision_loop
from cloud.go2.perception.identity import identity_skill
from cloud.go2.control import LeaseConflict, control_lease, session_tasks
from cloud.space.execution import (
    ExecutionContext, SYSTEM_CONTEXT, current_context, require_admin_read,
    require_authenticated_read, require_service_context, use_context,
)
from cloud.go2.card import (
    _publish_go2_card, _publish_go2_status, _publish_go2_state,
)
from cloud.agents.common.training.models import ApplyTraining

from cloud.go2.service import (
    prepare_user_interaction, perform_life_control, get_autonomy_mode,
    get_activity_mode_owner, set_activity_mode, clear_activity_mode_owner,
    _configure_vision_consumers, _initialize_identity_vision,
)

# MQTT 客户端，由 api/main.py 通过 init_mqtt() 注入
_mqtt_client = None


def init_mqtt(client) -> None:
    """注入 api 进程的 MQTT 客户端，供发布/清除 Go2 card 使用。"""
    global _mqtt_client
    _mqtt_client = client
    from cloud.go2.card import init_mqtt as init_card_mqtt
    init_card_mqtt(client)


router = APIRouter(prefix="/api/go2", tags=["go2"])

_connect_task: asyncio.Task | None = None
go2._autonomy_resume_callback = drive.resume_after_user


def _normalize_context(context) -> ExecutionContext:
    """Direct Python calls are already trusted; HTTP always supplies a verified context."""
    return context if isinstance(context, ExecutionContext) else SYSTEM_CONTEXT


async def require_intervening_service_context(
    context: ExecutionContext = Depends(require_service_context),
) -> ExecutionContext:
    """A verified new user write takes priority over an ongoing activity."""
    if context.origin_kind == "user_delegated" and context.expires_at > time.time():
        from cloud.api.activity import user_intervention
        await user_intervention()
    return context


def _cancel_pending_peer_requests(context: ExecutionContext) -> None:
    """A direct user command takes priority over queued Go2 collaboration."""
    if context.origin_kind != "user_delegated" or context.session_id == "system":
        return
    from cloud.peers.gateway import cancel_pending
    cancel_pending(initiator_unit_id="go2", origin_kind="agent_autonomous",
                   reason="user_takeover")


def _require_admin_persist(context: ExecutionContext) -> None:
    if context.actor != "admin" or not context.persist:
        raise HTTPException(status_code=403, detail="administrator persistence required")


def _acquire_motion(context: ExecutionContext) -> None:
    """Navigation shares the same posture, ownership and lease preflight."""
    _check_direct_motion("Move", {}, context)


def _check_direct_motion(command: str, params: dict, context: ExecutionContext) -> None:
    from cloud.go2.tools.executor import check_direct_motion
    try:
        check_direct_motion(command, params, context)
    except LeaseConflict as exc:
        raise HTTPException(status_code=409, detail={
            "code": "go2_control_busy", "owner_session_id": exc.owner_session_id,
            "expires_at": exc.expires_at,
        }) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/connection")
async def go2_connect(context: ExecutionContext = Depends(require_intervening_service_context)):
    global _connect_task
    if go2.is_connected:
        return {"status": "connected"}
    if _connect_task is not None and not _connect_task.done():
        return {"status": "connecting"}

    email    = os.getenv("GO2_EMAIL", "")
    password = os.getenv("GO2_PASSWORD", "")
    serial   = os.getenv("GO2_SERIAL", "")
    region   = os.getenv("GO2_REGION", "cn")
    if not email or not password or not serial:
        raise HTTPException(status_code=500, detail="GO2_EMAIL/PASSWORD/SERIAL 未配置")
    go2._last_error = None

    def _on_connect_done(t: asyncio.Task) -> None:
        global _connect_task
        _connect_task = None
        if t.cancelled():
            _publish_go2_state()
            _publish_go2_status()
            return
        if t.exception():
            go2._last_error = str(t.exception())
            _publish_go2_card()
            _publish_go2_state()
            _publish_go2_status()
            return

        _publish_go2_card()
        _publish_go2_state()
        _publish_go2_status()

        # 默认待命，人物教导与已启用的身份消费者仍保持视觉检测。
        clear_activity_mode_owner()
        if identity_skill.enabled:
            asyncio.create_task(_initialize_identity_vision())
        else:
            _configure_vision_consumers("manual")

        # Connection is operational state, not permission to overwrite Home.

    _publish_go2_status()
    _connect_task = asyncio.create_task(go2.connect(email, password, serial, region))
    _connect_task.add_done_callback(_on_connect_done)
    return {"status": "connecting"}


@router.delete("/connection")
async def go2_disconnect(context: ExecutionContext = Depends(require_intervening_service_context)):
    global _connect_task
    if _connect_task is not None and not _connect_task.done():
        _connect_task.cancel()
        await asyncio.gather(_connect_task, return_exceptions=True)
    _connect_task = None
    from cloud.peers.gateway import cancel_pending
    cancel_pending(initiator_unit_id="go2", reason="mode_changed")
    await go2.disconnect()
    _configure_vision_consumers("manual")
    clear_activity_mode_owner()
    _publish_go2_card()
    _publish_go2_state()
    _publish_go2_status()
    return {"status": "disconnected"}


@router.get("/connection")
async def go2_status(context=Depends(require_authenticated_read)):
    return {**go2.state_snapshot(), "state": go2._robot_state,
            "video": go2.video_diagnostics(), "error": getattr(go2, "_last_error", None)}


@router.get("/diagnostics/avoidance")
async def go2_avoidance_switch(context=Depends(require_admin_read)):
    """Inspect SWITCH_GET on the current connection without enabling movement."""
    try:
        return await go2.read_avoidance_switch()
    except (RuntimeError, asyncio.TimeoutError) as exc:
        raise HTTPException(status_code=503, detail="avoidance switch status unavailable") from exc


@router.get('/diagnostics/motion-mode')
async def go2_motion_mode(context=Depends(require_admin_read)):
    """Inspect the native controller without moving or switching it."""
    try:
        return await go2.read_motion_mode()
    except (RuntimeError, ValueError, asyncio.TimeoutError) as exc:
        raise HTTPException(status_code=503, detail='motion mode status unavailable') from exc


@router.get('/diagnostics/motion-settings')
async def go2_motion_settings(context=Depends(require_admin_read)):
    """Inspect native gait settings without switching modes or moving."""
    try:
        return await go2.read_motion_settings()
    except (RuntimeError, ValueError, asyncio.TimeoutError) as exc:
        raise HTTPException(status_code=503, detail='motion settings unavailable') from exc


_classic_walk_test_active = False


@router.post('/diagnostics/classic-walk-test')
async def classic_walk_test(context: ExecutionContext = Depends(require_intervening_service_context)):
    """One bounded native-gait trial through the shared movement executor."""
    from cloud.go2.service import prepare_user_goal
    from cloud.go2.tools.executor import execute_tool
    from cloud.space.user_goals import get_goal_registry, run_for_goal
    global _classic_walk_test_active
    _require_admin_persist(context)
    if context.origin_kind != 'user_delegated' or context.expires_at < time.time() + 35:
        raise HTTPException(status_code=400, detail='fresh_user_delegation_required')
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail='Go2 未连接')
    if _classic_walk_test_active or control_lease.snapshot() is not None:
        raise HTTPException(status_code=409, detail='motion_control_busy')
    _classic_walk_test_active = True
    registry = get_goal_registry()
    context = replace(context, goal_revision=registry.advance(context.session_id))

    async def trial():
        result = {}
        try:
            prepared = await prepare_user_goal(context)
            if prepared.get('result') != 'ok':
                return prepared
            _acquire_motion(context)
            lease = control_lease.snapshot()
            allowed = lambda: (registry.is_current(context.goal_revision)
                and time.time() < context.expires_at
                and control_lease.allows(context.session_id, lease.generation))
            stopped = await go2.stop_and_confirm_motion(can_continue=allowed)
            if stopped.get('physical_stop') != 'confirmed':
                return stopped
            result['gait_request'] = await go2.enable_classic_walk(can_continue=allowed)
            if result['gait_request'].get('result') != 'accepted':
                result['result'] = 'blocked'
                return result
            result['before'] = dict(go2._robot_state)
            with use_context(context):
                result['movement'] = await execute_tool('go2_move', {
                    'direction': 'forward', 'distance_m': .3, 'speed': .3,
                }, context=context)
            result['after'] = dict(go2._robot_state)
            result['result'] = result['movement'].get('result', 'error')
            return result
        except (ValueError, RuntimeError, TimeoutError) as exc:
            result.update(result='blocked', error=type(exc).__name__, message=str(exc))
            return result
        finally:
            lease = control_lease.snapshot()
            if (lease is not None and lease.owner_session_id == context.session_id
                    and registry.is_current(context.goal_revision)):
                allowed = lambda: (registry.is_current(context.goal_revision)
                    and control_lease.allows(context.session_id, lease.generation))
                stopped = await go2.stop_and_confirm_motion(can_continue=allowed)
                result['stop'] = stopped
                if stopped.get('physical_stop') == 'confirmed':
                    control_lease.release(context.session_id, generation=lease.generation,
                                          stop_confirmed=True)
                else:
                    control_lease.hold_for_handoff(lease)

    try:
        task = asyncio.create_task(run_for_goal(trial(), context.goal_revision))
        session_tasks.track(context.session_id, task)
        try:
            result = await asyncio.wait_for(task, timeout=30.)
        except TimeoutError:
            result = {'result': 'blocked', 'error': 'classic_walk_test_timeout'}
        logging.info('[Go2/Gait] ClassicWalk bounded trial result=%s', result)
        return result
    finally:
        _classic_walk_test_active = False


class NavigationRecordingRequest(BaseModel):
    duration_s: float = 10.0


_navigation_recording_active = False


@router.post("/diagnostics/navigation-recording")
async def navigation_recording(req: NavigationRecordingRequest,
                               context: ExecutionContext = Depends(require_service_context)):
    """Record observations only; this endpoint never starts or stops movement."""
    from cloud.go2.connection.recording import record_navigation
    global _navigation_recording_active
    if context.actor != "admin" or not context.persist:
        raise HTTPException(status_code=403, detail="administrator persistence required")
    if not 0 < req.duration_s <= 60 or context.expires_at < time.time() + req.duration_s:
        raise HTTPException(status_code=400, detail="invalid recording duration or expiry")
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 not connected")
    if _navigation_recording_active:
        raise HTTPException(status_code=409, detail="recording already active")
    _navigation_recording_active = True
    try:
        return await record_navigation(go2, req.duration_s)
    finally:
        _navigation_recording_active = False


class VideoOffer(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    sdp: str = Field(min_length=1, max_length=128000)
    type: str = Field(pattern='^offer$')


@router.get('/video/config')
async def go2_video_config(context=Depends(require_authenticated_read)):
    try:
        config = playback_config()
    except PlaybackError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    return JSONResponse({'enabled': config['enabled'], 'ice_servers': config['ice_servers']},
                        headers={'Cache-Control': 'private, no-store'})


@router.get('/diagnostics/video-source')
async def go2_video_source(sample: bool = False, context=Depends(require_admin_read)):
    from cloud.go2.connection.video_probe import inspect_video_source
    try:
        result = await inspect_video_source(go2, sample=sample)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


@router.post('/video/offer')
async def go2_video_offer(offer: VideoOffer, request: Request, session: dict = Depends(require_csrf)):
    """Allocate video reception only; this does not issue a robot user goal."""
    async def disconnected():
        while not await request.is_disconnected():
            await asyncio.sleep(.2)

    negotiation = asyncio.create_task(playback_viewers.create_answer(go2, session, offer.sdp))
    gone = asyncio.create_task(disconnected())
    answer = None
    try:
        done, _ = await asyncio.wait({negotiation, gone}, return_when=asyncio.FIRST_COMPLETED)
        if gone in done:
            raise HTTPException(status_code=499, detail='video_request_closed')
        answer = negotiation.result()
        if not session_is_active(session) or await request.is_disconnected():
            await playback_viewers.close(answer['viewer_id'], owner=session['session_id'])
            raise HTTPException(status_code=401, detail='video_session_expired')
        return JSONResponse(answer, headers={'Cache-Control': 'private, no-store'})
    except PlaybackError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    except TimeoutError:
        raise HTTPException(status_code=504, detail='video_negotiation_timeout') from None
    except ValueError:
        raise HTTPException(status_code=422, detail='video_offer_invalid') from None
    finally:
        gone.cancel()
        if not negotiation.done():
            negotiation.cancel()
        results = await asyncio.gather(gone, negotiation, return_exceptions=True)
        # A cancelled/disconnected requester can lose an already-built answer.
        # Never leave that viewer waiting for an ICE connection that cannot come.
        result = results[1]
        if answer is None and isinstance(result, dict) and result.get('viewer_id'):
            await playback_viewers.close(result['viewer_id'], owner=session['session_id'])


@router.delete('/video/viewers/{viewer_id}')
async def go2_video_close(viewer_id: str, session: dict = Depends(require_csrf)):
    try:
        await playback_viewers.close(viewer_id, owner=session['session_id'])
    except PlaybackError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    return Response(status_code=204)


@router.get("/video")
async def go2_video(context=Depends(require_authenticated_read)):
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 not connected")
    return StreamingResponse(
        go2.mjpeg_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"},
    )


@router.websocket('/video/frames')
async def go2_video_frames(socket: WebSocket):
    from cloud.go2.connection.image_stream import stream_camera_images
    await stream_camera_images(socket, go2)


@router.get("/video/snapshot")
async def go2_video_snapshot(preview: bool = False, context=Depends(require_authenticated_read)):
    """Fresh JPEG fallback; preview uses the shared, smaller display image."""
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    snapshot = await go2.frame_snapshot(preview=preview)
    if snapshot is None:
        raise HTTPException(status_code=503, detail="暂无新鲜画面")
    frame, metadata = snapshot
    return Response(
        content=frame, media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no",
                 "X-Frame-Id": str(metadata['frame_id']),
                 "X-Frame-Timestamp": str(metadata['captured_at']),
                 "X-Frame-Age-Ms": str(max(0, int((time.monotonic() - metadata['received_at']) * 1000)))},
    )


@router.get("/activity-media/{activity_id}/{question_id}")
async def go2_activity_media(activity_id: str, question_id: str,
                             context=Depends(require_authenticated_read)):
    """Serve a captured question frame to an authenticated space member."""
    from cloud.go2.activity_media import load_snapshot
    frame = load_snapshot(activity_id, question_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="image not found")
    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.get("/connection/stream")
async def go2_state(context=Depends(require_authenticated_read)):
    async def sse_gen():
        q = go2.new_state_queue()
        try:
            while True:
                try:
                    state = await asyncio.wait_for(q.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    state = {}
                payload = {**go2.state_snapshot(), "state": go2._robot_state,
                           "video": go2.video_diagnostics(), "error": getattr(go2, "_last_error", None)}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            go2.remove_state_queue(q)

    return StreamingResponse(sse_gen(), media_type="text/event-stream")


class LifeRequest(BaseModel):
    action: str
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$")


@router.post('/life')
async def go2_life(req: LifeRequest, context: ExecutionContext = Depends(require_service_context)):
    from cloud.go2.tools.executor import execute_tool
    context = replace(_normalize_context(context), direct_control=True)
    return await execute_tool('go2_life', {'action': req.action}, context=context,
                              request_id=req.request_id)


class CommandRequest(BaseModel):
    cmd: str = ""
    action: str = ""   # 与 cmd 等价，通用 FSM 派发字段；两者取非空者
    params: dict = {}
    request_id: str | None = None
    trace_id: str | None = None
    deadline: float | None = None
    prepare_standing: bool = False


class VelocityRequest(BaseModel):
    vx: float = 0.0
    vy: float = 0.0
    vyaw: float = 0.0
    controller_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    sequence: int = Field(strict=True, ge=1, le=9007199254740991)


@dataclass
class VelocityController:
    goal_revision: int
    expires_at: float
    manual_control: bool
    sequence: int = 0
    closed: bool = False
    prepared: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# A completed gesture stays retired for its authenticated context's lifetime.
_velocity_sequences: dict[tuple[str, str], VelocityController] = {}


@router.post("/commands")
async def go2_command(req: CommandRequest, context: ExecutionContext = Depends(require_service_context)):
    from cloud.go2.tools.executor import execute_command_request
    from cloud.go2.actions import ACTIONS, SPORT_COMMANDS
    cmd = req.action or req.cmd
    if not cmd:
        raise HTTPException(status_code=400, detail="cmd or action required")
    context = replace(_normalize_context(context), direct_control=True)
    from cloud.go2.tools.executor import validate_execution_context
    validate_execution_context(context)
    if req.prepare_standing:
        from cloud.agents.go2.workflows.body_action import start_body_action
        return await start_body_action(cmd, req.params, context=context, request_id=req.request_id,
                                       trace_id=req.trace_id, deadline=req.deadline)
    try:
        manual_body = context.origin_kind == 'user_delegated' and cmd in SPORT_COMMANDS and cmd != 'StopMove'
        if manual_body:
            # Reuse the task registry/polling path so a gesture can outlive the
            # HTTP window without losing its physical completion receipt.
            from cloud.go2.tasks import chat_tasks, command_identity
            request_id = req.request_id or 'cmd_' + uuid.uuid4().hex
            identity = command_identity(context, request_id)
            task_id = 'command_' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
            trace_id = req.trace_id or 'tr_' + uuid.uuid4().hex
            if not re.fullmatch(r'tr_[A-Fa-f0-9]{32}', trace_id):
                raise ValueError('invalid_trace_id')
            deadline = time.time() + ACTIONS[cmd].timeout_s + 5
            if req.deadline is not None:
                if not time.time() < req.deadline <= time.time() + 300:
                    raise ValueError('invalid_request_deadline')
                deadline = min(deadline, req.deadline)
            if context.expires_at:
                deadline = min(deadline, context.expires_at)
            fingerprint = json.dumps([cmd, req.params], sort_keys=True, ensure_ascii=False)

            async def run_command():
                return await execute_command_request(cmd, req.params, context=context,
                    request_id=request_id, trace_id=trace_id, deadline=deadline, dispatch_only=True)

            replayed = chat_tasks.get(task_id, context.session_id) is not None
            record = chat_tasks.start(task_id, context.session_id, fingerprint, deadline,
                                      run_command, trace_id=trace_id)
            session_tasks.track(context.session_id, record.task)
            result = {**await chat_tasks.wait(record, .2), 'command_request_id': request_id}
            if replayed:
                result['replayed'] = True
        else:
            result = await execute_command_request(cmd, req.params, context=context,
                request_id=req.request_id, trace_id=req.trace_id, deadline=req.deadline)
    except ValueError as exc:
        raise HTTPException(status_code=409 if str(exc) in {"effect_call_id_conflict", "task_id_conflict"} else 400,
                            detail=str(exc)) from exc
    if result.get("result") == "blocked":
        status = (409 if result.get("error") == "control_lease_conflict" else
                  503 if result.get("message") == "Go2 未连接" else 400)
        detail = ({"code": "go2_control_busy", "message": "机器狗正在被其他体验者使用",
                   "owner_session_id": result.get("owner_session_id")} if status == 409 else
                  result.get("message") or result.get("error"))
        raise HTTPException(status_code=status, detail=detail, headers={
            "X-SSM-Command-Request-Id": result["command_request_id"],
            "X-SSM-Trace-Id": result["trace_id"],
        })
    if result.get("result") == "error":
        raise HTTPException(status_code=503, detail=result.get("message") or result.get("error"))
    return result


@router.get("/commands/{request_id}")
async def go2_command_result(request_id: str, context: ExecutionContext = Depends(require_service_context)):
    from cloud.go2.tasks import read_command_result
    context = _normalize_context(context)
    try:
        result = read_command_result(context, request_id, robot=go2)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="command_not_found")
    return result


@router.post("/velocity")
async def go2_velocity(req: VelocityRequest, context: ExecutionContext = Depends(require_service_context)):
    """Bind one gesture to one goal, then resample only its authorized targets."""
    from cloud.go2.service import prepare_user_goal
    from cloud.go2.tools.executor import validate_execution_context
    from cloud.space.user_goals import get_goal_registry
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    context = _normalize_context(context)
    validate_execution_context(context)
    if context.goal_revision <= 0:
        raise HTTPException(status_code=400, detail='trusted_user_goal_required')
    key = (context.session_id, req.controller_id)
    now = time.time()
    for expired in [item for item, scope in _velocity_sequences.items() if scope.expires_at <= now]:
        del _velocity_sequences[expired]
    controller = _velocity_sequences.get(key)
    if controller is None:
        if not any((req.vx, req.vy, req.vyaw)):
            if len(_velocity_sequences) >= 1024:
                raise HTTPException(status_code=429, detail='too many active controllers')
            _velocity_sequences[key] = VelocityController(
                context.goal_revision, context.expires_at, False,
                sequence=req.sequence, closed=True)
            return {'result': 'accepted', 'ignored': True, 'reason': 'unknown_controller_stop'}
        if req.sequence != 1:
            raise HTTPException(status_code=409, detail='controller_not_current')
        if len(_velocity_sequences) >= 1024:
            raise HTTPException(status_code=429, detail='too many active controllers')
        controller = VelocityController(context.goal_revision, context.expires_at,
                                        bool(getattr(go2, '_move_control_active', False)))
        _velocity_sequences[key] = controller
    async with controller.lock:
        validate_execution_context(context)
        if controller.goal_revision != context.goal_revision:
            raise HTTPException(status_code=409, detail='controller_goal_mismatch')
        if controller.closed:
            return {'result': 'accepted', 'ignored': True, 'reason': 'velocity_controller_closed'}
        if req.sequence <= controller.sequence:
            return {'result': 'accepted', 'ignored': True, 'reason': 'superseded_velocity'}
        if not controller.prepared:
            result = await prepare_user_goal(context, manual_control=controller.manual_control)
            validate_execution_context(context)
            if result.get('result') != 'ok':
                raise HTTPException(status_code=409, detail={'code':'go2_stop_unconfirmed', **result})
            controller.prepared = True
        command = 'Move' if any((req.vx, req.vy, req.vyaw)) else 'StopMove'
        _check_direct_motion(command, {'x':req.vx,'y':req.vy,'z':req.vyaw} if command=='Move' else {}, context)
        _cancel_pending_peer_requests(context)
        accepted_lease = control_lease.snapshot()
        def can_continue():
            return (not controller.closed and _velocity_sequences.get(key) is controller
                    and accepted_lease is not None
                    and control_lease.allows(context.session_id, accepted_lease.generation)
                    and get_goal_registry().is_current(controller.goal_revision)
                    and context.expires_at > time.time())
        try:
            if any((req.vx, req.vy, req.vyaw)) and getattr(go2, 'motion_preparation_required', False):
                await go2.prepare_motion()
                # Gait selection yields; the old gesture may have been revoked.
                validate_execution_context(context)
                if not can_continue():
                    raise ValueError('control_lease_lost')
            result = go2.manual_velocity(req.vx, req.vy, req.vyaw, can_continue=can_continue)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logging.error('[Go2/Velocity] move_velocity 异常: %s', exc)
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        controller.sequence = req.sequence
        if command == 'StopMove':
            controller.closed = True
        return result


class ChatRequest(BaseModel):
    message: str
    clarification_id: str | None = Field(default=None, max_length=256)
    selection: dict | None = None
    skill_id: str | None = None
    params: dict | None = None
    task_id: str | None = None
    deadline: float | None = None
    sync_window_s: float = 8.0
    trace_id: str | None = None
    parent_run_id: str | None = None
    training: ApplyTraining | None = None
    behavior_draft: dict | None = None
    manual_behavior: dict | None = None


def _training_context(req: ChatRequest, context: ExecutionContext) -> ExecutionContext:
    """Carry a versioned configuration through the authenticated HTTP adapter."""
    if req.behavior_draft is not None or req.manual_behavior is not None:
        from cloud.agents.common.training.board import prepare_saved, validate_draft
        from cloud.go2.card import _build_go2_card
        card = _build_go2_card()
        try:
            context = replace(context,
                behavior_draft=validate_draft(req.behavior_draft, card, actor=context.actor)
                    if req.behavior_draft is not None else None,
                manual_behavior=prepare_saved(req.manual_behavior, card, context, request_id=req.task_id)
                    if req.manual_behavior is not None else None)
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from exc
    if req.training is None:
        return context
    if req.training.unit_id != "go2":
        raise HTTPException(status_code=422, detail="training_target_mismatch")
    return replace(context, training_ref=req.training.teaching_id,
                   training_revision=req.training.revision,
                   training_overrides=req.training.overrides)


async def _stop_task_motion(context: ExecutionContext) -> dict:
    """Stop only motion still owned by this task's trusted session."""
    from cloud.space.user_goals import get_goal_registry
    if not get_goal_registry().is_current(context.goal_revision):
        return {'result': 'cancelled', 'error': 'user_goal_superseded'}
    lease = control_lease.snapshot()
    if lease is not None and lease.owner_session_id != context.session_id:
        return {"result": "accepted", "error": "control_lease_transferred",
                "owner_session_id": lease.owner_session_id}
    from cloud.go2.navigation.navigator import navigator
    try:
        result = await navigator.stop_and_confirm(owner_session_id=context.session_id)
    except Exception as exc:
        logging.warning("[Go2/Task] stop confirmation failed: %s", type(exc).__name__)
        return {"result": "accepted", "error": "stop_unconfirmed"}
    return result if isinstance(result, dict) else {"result": "accepted", "error": "stop_unconfirmed"}


@router.post("/chat")
async def go2_chat(req: ChatRequest, context: ExecutionContext = Depends(require_service_context)):
    from cloud.agents.go2.graph import run_go2_loop
    context = _training_context(req, _normalize_context(context))
    from dataclasses import asdict
    from cloud.api.intents import validate_training_selection
    selection = validate_training_selection(req.selection, asdict(context), unit_id="go2")
    if req.trace_id is not None and not re.fullmatch(r"tr_[A-Fa-f0-9]{32}", req.trace_id):
        raise HTTPException(status_code=400, detail="invalid trace_id")
    if req.parent_run_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", req.parent_run_id):
        raise HTTPException(status_code=400, detail="invalid parent_run_id")
    trace_id = req.trace_id or "tr_" + uuid.uuid4().hex
    if req.task_id is not None:
        from cloud.go2.tasks import chat_tasks
        if not req.task_id or len(req.task_id) > 128:
            raise HTTPException(status_code=400, detail="invalid task_id")
        from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
        # Natural-language CHAT can choose the search skill after admission.
        default_timeout = SEARCH_SERVER_TIMEOUT_S if req.skill_id in {
            None, "go2_chat", "go2_navigate"} else 45
        if req.skill_id == "go2_move":
            from cloud.go2.tools.registry import get_tool_spec
            default_timeout = get_tool_spec("go2_move").timeout_s + 10
        deadline = req.deadline if req.deadline is not None else time.time() + default_timeout
        deadline = min(deadline, context.expires_at or deadline)
        if not isinstance(deadline, (int, float)) or not time.time() < deadline <= time.time() + 300:
            raise HTTPException(status_code=400, detail="invalid deadline")
        if not 0 <= req.sync_window_s <= 30:
            raise HTTPException(status_code=400, detail="invalid sync_window_s")
        fingerprint = hashlib.sha256(json.dumps({
            "message": req.message, "skill_id": req.skill_id, "params": req.params, "selection": selection,
            "training": req.training.model_dump() if req.training else None,
            'manual_behavior': req.manual_behavior, 'behavior_draft': req.behavior_draft,
        }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        async def run_task():
            # Only new work needs a connection. Task deduplication may replay a receipt.
            if not go2.is_connected:
                return {"result": "blocked", "error": "device_offline"}
            return await run_go2_loop(
                context.session_id, req.message, skill_id=req.skill_id,
                params=req.params, context=context, run_id=req.task_id,
                deadline=deadline, trace_id=trace_id,
                parent_run_id=req.parent_run_id, selection=selection,
            )

        try:
            record = chat_tasks.start(
                req.task_id, context.session_id, fingerprint, deadline, run_task,
                on_timeout=lambda: _stop_task_motion(context),
                trace_id=trace_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session_tasks.track(context.session_id, record.task)
        result = await chat_tasks.wait(record, req.sync_window_s)
        return JSONResponse(result, status_code=202) if result.get("result") == "executing" else result
    if not go2.is_connected:
        raise HTTPException(status_code=409, detail="device_offline")
    task = asyncio.create_task(
        run_go2_loop(
            context.session_id, req.message, skill_id=req.skill_id,
            params=req.params, context=context,
            trace_id=trace_id, parent_run_id=req.parent_run_id, selection=selection,
        ),
        name=f"go2-chat-{context.session_id}",
    )
    session_tasks.track(context.session_id, task)
    return await task


@router.get("/tasks/{task_id}")
async def go2_task_status(task_id: str, context: ExecutionContext = Depends(require_service_context)):
    from cloud.go2.tasks import chat_tasks
    from cloud.agents.go2.graph import get_store, _result
    context = _normalize_context(context)
    record = chat_tasks.get(task_id, context.session_id)
    if record is None:
        run = get_store().get(task_id, context.session_id)
        if run is None:
            raise HTTPException(status_code=404, detail="task not found")
        return _result(run)
    result = record.snapshot()
    if result.get("result") == "executing" and record.task is not None and record.task.done():
        run = get_store().get(task_id, context.session_id)
        if run is not None:
            return _result(run)
    return JSONResponse(result, status_code=202) if result.get("result") == "executing" else result


@router.post("/tasks/{task_id}/resume")
async def go2_task_resume(task_id: str, req: ChatRequest,
                          context: ExecutionContext = Depends(require_service_context)):
    from cloud.agents.go2.graph import run_go2_loop, _result
    from cloud.agents.common.delegated_resume import resume_existing_run
    from cloud.go2.tasks import chat_tasks
    context = _training_context(req, _normalize_context(context))
    from dataclasses import asdict
    from cloud.api.intents import validate_training_selection
    selection = validate_training_selection(req.selection, asdict(context), unit_id="go2")
    async def resume(original):
        if not go2.is_connected:
            raise HTTPException(status_code=409, detail="device_offline")
        record = chat_tasks.get(task_id, context.session_id)
        if record is not None:
            record.result = {"result": "executing"}
        result = await run_go2_loop(context.session_id, req.message, context=context,
            run_id=task_id, resume=True, selection=selection, trace_id=original.trace_id,
            parent_run_id=original.parent_run_id)
        if record is not None:
            record.result = result
        return result
    return await resume_existing_run("go2", task_id, context, req.message,
        req.clarification_id, resume=resume, snapshot=_result)


@router.post("/tasks/{task_id}/cancel")
async def go2_task_cancel(task_id: str, context: ExecutionContext = Depends(require_intervening_service_context)):
    from cloud.go2.tasks import chat_tasks
    context = _normalize_context(context)
    record = chat_tasks.get(task_id, context.session_id)
    if record is None:
        from cloud.agents.go2.graph import get_store, _result

        view = get_store()
        async with view.index.async_session_lock("go2", context.session_id):
            run = view.get(task_id, context.session_id)
            if run is None:
                raise HTTPException(status_code=404, detail="task not found")
            if run.status in {"executing", "needs_clarification"}:
                recovered = await view.reconcile_interrupted(context.session_id, cancelled=run)
                if recovered is None:
                    # An older non-head checkpoint cannot cancel a newer run.
                    return {**_result(run), "result": "unknown", "task_id": task_id,
                            "error": "historical_run_unconfirmed"}
                run = recovered
            return {**_result(run), "task_id": task_id}

    return await chat_tasks.cancel(record, lambda: _stop_task_motion(context))


@router.post("/chat/stream")
async def go2_chat_stream(req: ChatRequest, context: ExecutionContext = Depends(require_service_context)):
    """SSE 流：逐步推送规划、工具执行、最终回复事件。"""
    from cloud.agents.go2.graph import run_go2_loop

    context = _training_context(req, _normalize_context(context))
    from dataclasses import asdict
    from cloud.api.intents import validate_training_selection
    selection = validate_training_selection(req.selection, asdict(context), unit_id="go2")

    if not go2.is_connected:
        raise HTTPException(status_code=409, detail="device_offline")

    async def sse_gen():
        stream_task = asyncio.current_task()
        if stream_task is not None:
            session_tasks.track(context.session_id, stream_task)
        try:
            queue = asyncio.Queue()
            task = asyncio.create_task(run_go2_loop(
                context.session_id, req.message, context=context,
                skill_id=req.skill_id, params=req.params,
                run_id=req.task_id, deadline=req.deadline,
                trace_id=req.trace_id, parent_run_id=req.parent_run_id, selection=selection,
                on_step=lambda step: queue.put_nowait({"type": "tool_done", "tool": step["tool"],
                                                       "step_id": step["step_id"], "result": step["result"]}),
            ))
            yield f"data: {json.dumps({'type': 'thinking', 'text': '正在理解指令…'}, ensure_ascii=False)}\n\n"
            while not task.done() or not queue.empty():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            result = await task
            yield f"data: {json.dumps({'type': 'response', 'text': result.get('response', ''), 'emotion': result.get('emotion', 'neutral')}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'done', **result}, ensure_ascii=False)}\n\n"
        finally:
            if 'task' in locals() and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    return StreamingResponse(
        sse_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/mind/last_decision")
async def go2_mind_last_decision(context=Depends(require_authenticated_read)):
    """返回统一自主流程最近一次任务决策。"""
    d = drive.last_decision
    if d is None:
        return {"decision": None}
    return {"decision": d}


@router.get("/vision")
async def go2_vision_latest(context=Depends(require_authenticated_read)):
    """返回最近一次 OpenCV 检测的结构化结果。"""
    frame = vision_loop.latest_frame_metadata()
    if frame is None:
        raise HTTPException(status_code=503, detail="暂无检测数据，请确认 Go2 已连接")
    return frame


@router.get('/diagnostics/perception')
async def go2_perception_diagnostics(context=Depends(require_authenticated_read)):
    from cloud.go2.perception.vision import frame_is_fresh
    from cloud.go2.perception.mediapipe_motion import motion_detector
    from cloud.go2.training_events import person_teachings
    motion = vision_loop.latest_motion
    evidence = (motion or {}).get('observation_frames') or {}
    fresh_by_observation = {event: bool(go2.is_connected and frame_is_fresh(evidence.get(event)))
                            for event in ('vision.hand_gesture', 'vision.body_posture')}
    return {'connected': go2.is_connected, 'motion': motion,
            'image': go2.perception_image_diagnostics(),
            'fresh': all(fresh_by_observation.values()),
            'fresh_by_observation': fresh_by_observation,
            'availability': motion_detector.availability(),
            'triggers': [worker.last_trigger for worker in person_teachings._motion_listeners
                         if worker.last_trigger is not None]}


@router.get('/diagnostics/perception/frame')
async def go2_perception_frame(
    observation_id: Literal['vision.hand_gesture', 'vision.body_posture'] = 'vision.hand_gesture',
    context=Depends(require_authenticated_read),
):
    """Read the exact original behind a motion result, without another capture."""
    from cloud.go2.perception.vision import frame_is_fresh, image_work
    motion = vision_loop.latest_motion or {}
    evidence = dict((motion.get('observation_frames') or {}).get(observation_id) or {})
    diagnostics = dict((motion.get('diagnostics') or {}).get(observation_id) or {})
    observation = (motion.get('observations') or {}).get(observation_id)
    frame_id = evidence.get('frame_id')
    sample = vision_loop.get_frame_sample(frame_id) if type(frame_id) is int else None
    session = getattr(go2, '_odom_session_id', None)

    def current():
        from cloud.space.user_goals import get_goal_registry
        return (go2.is_connected and evidence.get('camera_session_id') == session
                and getattr(go2, '_odom_session_id', None) == session
                and frame_is_fresh(evidence)
                and get_goal_registry().is_current(evidence.get('goal_revision')))

    if sample is None or not current():
        raise HTTPException(status_code=503, detail='暂无新鲜的识别原帧')
    jpeg = sample if isinstance(sample, bytes) else await image_work(sample.jpeg)
    if not current():
        raise HTTPException(status_code=503, detail='识别原帧已失效')
    media_type = 'image/png' if jpeg.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg'
    return Response(content=jpeg, media_type=media_type, headers={
        'Cache-Control': 'private, no-store',
        'X-Frame-Id': str(evidence['frame_id']),
        'X-Frame-Source': evidence.get('image_source', 'video'),
        'X-Frame-Timestamp': str(evidence['ts']),
        'X-Perception-Evidence': json.dumps({
            'observation_id': observation_id, 'frame': evidence,
            'diagnostics': diagnostics, 'observation': observation,
        }, ensure_ascii=True, separators=(',', ':')),
    })


@router.get("/vision/stream")
async def go2_vision_stream(context=Depends(require_authenticated_read)):
    """SSE：人／人脸重新检测后推送事实，不用未分析的原帧续期。"""
    q: asyncio.Queue = asyncio.Queue(maxsize=10)

    def on_frame(result):
        try:
            q.put_nowait(result)
        except asyncio.QueueFull:
            pass

    vision_loop.add_callback(on_frame)

    async def generate():
        try:
            while go2.is_connected:
                try:
                    result = await asyncio.wait_for(q.get(), timeout=5.0)
                    yield f"data: {json.dumps(result)}\n\n"
                except asyncio.TimeoutError:
                    yield "data: {}\n\n"
        finally:
            vision_loop.remove_callback(on_frame)

    return StreamingResponse(generate(), media_type="text/event-stream")


# ── 导航端点 ─────────────────────────────────────────────────────

class TagLocationRequest(BaseModel):
    name: str


class PatrolRequest(BaseModel):
    stops: list[str]


class LedRequest(BaseModel):
    color: str = "white"
    duration: int = 60


class AutonomyRequest(BaseModel):
    mode: str  # "manual" | "free_explore"




@router.post("/navigation/locations")
async def nav_tag_location(req: TagLocationRequest, context: ExecutionContext = Depends(require_intervening_service_context)):
    context = _normalize_context(context)
    _require_admin_persist(context)
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    odom = go2.odom
    if (not odom or go2.odom_received_at is None or
            time.monotonic() - go2.odom_received_at > 1.0 or
            go2.odom_frame_id != "odom"):
        raise HTTPException(status_code=503, detail="暂无 Odom 数据")
    from cloud.agents.go2.memory import spatial as spatial_memory
    with use_context(context):
        result = spatial_memory.tag_location(req.name, odom)
    return {"ok": True, "message": result}


@router.get("/navigation/locations")
async def nav_list_locations(context=Depends(require_authenticated_read)):
    from cloud.agents.go2.memory import spatial as spatial_memory
    return spatial_memory.list_locations()


@router.delete("/navigation/locations/{name}")
async def nav_delete_location(name: str, context: ExecutionContext = Depends(require_intervening_service_context)):
    context = _normalize_context(context)
    _require_admin_persist(context)
    from cloud.agents.go2.memory import spatial as spatial_memory
    with use_context(context):
        deleted = spatial_memory.delete_location(name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"地点「{name}」不存在")
    return {"ok": True}


@router.post("/navigation/patrol")
async def nav_start_patrol(req: PatrolRequest, context: ExecutionContext = Depends(require_intervening_service_context)):
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    if not req.stops:
        raise HTTPException(status_code=400, detail="stops 不能为空")
    context = _normalize_context(context)
    try:
        await prepare_user_interaction(context)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _acquire_motion(context)
    from cloud.go2.navigation.navigator import navigator
    result = await navigator.start_patrol(req.stops, owner_session_id=context.session_id)
    return {"ok": False, "stops": req.stops, **result}


@router.delete("/navigation/patrol")
async def nav_stop(context: ExecutionContext = Depends(require_intervening_service_context)):
    context = _normalize_context(context)
    from cloud.go2.navigation.navigator import navigator
    stopped = navigator.stop(owner_session_id=context.session_id)
    if not stopped and context.actor == "admin":
        navigator.stop()
        stopped = True
    return {"ok": True, "stopped": stopped}


@router.get("/control/lease")
async def go2_control_lease(context=Depends(require_authenticated_read)):
    lease = control_lease.snapshot()
    return asdict(lease) if lease is not None else None


@router.post("/control/lease/heartbeat")
async def go2_control_lease_heartbeat(context: ExecutionContext = Depends(require_service_context)):
    context = _normalize_context(context)
    try:
        return asdict(control_lease.heartbeat(context))
    except LeaseConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "go2_lease_not_owned", "owner_session_id": exc.owner_session_id},
        ) from exc


@router.get("/navigation/state")
async def nav_state(context=Depends(require_authenticated_read)):
    from cloud.go2.navigation.navigator import navigator
    s = navigator.state
    return {**s, "mode": s["mode"].value if hasattr(s["mode"], "value") else s["mode"]}


@router.get("/navigation/tasks/{task_id}")
async def nav_task_result(task_id: str, context=Depends(require_authenticated_read)):
    from cloud.agents.common.runner import invoke_blocking
    from cloud.go2.navigation.scope import navigation_result
    context = _normalize_context(context)
    overall = await invoke_blocking(navigation_result, context, task_id)
    if overall is not None:
        return overall
    from cloud.go2.navigation.navigator import navigator
    result = navigator.task_result(task_id)
    if result is None:
        raise HTTPException(status_code=404, detail="导航任务不存在")
    return result


@router.put("/led")
async def set_led(req: LedRequest, context: ExecutionContext = Depends(require_intervening_service_context)):
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    try:
        await go2.set_led(req.color, req.duration)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "color": req.color, "duration": req.duration}


@router.get("/drive/state")
async def go2_drive_state(context=Depends(require_authenticated_read)):
    return drive.state_snapshot


@router.get("/memory")
async def go2_memory(context=Depends(require_admin_read)):
    """返回 Go2 的成长资产、今日事件及近期每日摘要。"""
    context = _normalize_context(context)
    _require_admin_persist(context)
    from cloud.agents.go2.memory.episode import episode_memory
    from cloud.agents.go2.memory.daily_summary import get_recent_summaries
    from cloud.agents.go2.personality.profile import get_evolution_metadata
    return {"today": episode_memory.format_today(),
            "summaries": get_recent_summaries(7),
            "last_evolved": get_evolution_metadata().get("last_evolved")}


@router.get("/autonomy")
async def go2_autonomy_get(context=Depends(require_authenticated_read)):
    return {"mode": get_autonomy_mode()}


@router.put("/autonomy")
async def go2_autonomy_set(req: AutonomyRequest, context: ExecutionContext = Depends(require_intervening_service_context)):
    context = _normalize_context(context)
    _require_admin_persist(context)
    if req.mode not in ("manual", "free_explore"):
        raise HTTPException(status_code=400, detail=f"未知自主模式: {req.mode}")
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    if req.mode == "manual":
        from cloud.peers.gateway import cancel_pending
        cancel_pending(initiator_unit_id="go2", origin_kind="agent_autonomous",
                       reason="mode_changed")
    clear_activity_mode_owner()
    if req.mode == 'manual' and go2.runtime.data['life_state'] == 'rest':
        # Changing autonomy never wakes a resting robot.
        _configure_vision_consumers('manual')
        return {"ok": True, "mode": get_autonomy_mode()}
    result = await perform_life_control(
        'start_explore' if req.mode == 'free_explore' else 'stop_explore', context)
    return {"ok": result.get('result') == 'ok', "mode": get_autonomy_mode(), **result}


# ── 身份端点 ──────────────────────────────────────────────────────

@router.get("/identity")
async def go2_identity_get(context=Depends(require_authenticated_read)):
    return asdict(identity_skill.current)


@router.post("/identity/recognize")
async def go2_identity_recognize(context: ExecutionContext = Depends(require_intervening_service_context)):
    context = _normalize_context(context)
    with use_context(context):
        snapshot = await identity_skill.recognize_now()
    return asdict(snapshot)






@router.get("/debug/voxel_map")
async def go2_debug_voxel_map(context=Depends(require_admin_read)):
    context = _normalize_context(context)
    _require_admin_persist(context)
    """返回最近一帧体素地图原始消息，用于格式调研。"""
    import json

    raw = go2.voxel_raw
    if raw is None:
        raise HTTPException(status_code=503, detail="尚未收到体素地图数据，请确认 Go2 已连接")

    def _safe(obj, depth=0):
        if depth > 6:
            return str(obj)
        if isinstance(obj, dict):
            return {k: _safe(v, depth + 1) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            preview = obj[:20]
            result = [_safe(x, depth + 1) for x in preview]
            if len(obj) > 20:
                result.append(f"... ({len(obj)} total)")
            return result
        if isinstance(obj, bytes):
            return {"__bytes_len__": len(obj), "__hex_preview__": obj[:32].hex()}
        try:
            json.dumps(obj)
            return obj
        except Exception:
            return str(obj)

    return _safe(raw)


@router.put("/navigation/home")
async def nav_set_home(context: ExecutionContext = Depends(require_intervening_service_context)):
    """把当前位置重新标记为 home。"""
    context = _normalize_context(context)
    _require_admin_persist(context)
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    odom = go2.odom
    if not odom:
        raise HTTPException(status_code=503, detail="暂无 Odom 数据")
    from cloud.agents.go2.memory import spatial as spatial_memory
    with use_context(context):
        result = spatial_memory.tag_location("home", odom)
    return {"ok": True, "message": result}


@router.post("/sessions/{session_id}/cleanup")
async def cleanup_go2_session(
    session_id: str,
    context: ExecutionContext = Depends(require_service_context),
):
    """Release only resources owned by one expired/logged-out session."""
    context = _normalize_context(context)
    if context.actor != "admin" and context.session_id != session_id:
        raise HTTPException(status_code=403, detail="cannot clean another session")
    return await cleanup_session_resources(session_id)


async def cleanup_session_resources(session_id: str) -> dict:
    """Idempotently release only resources owned by one trusted session."""
    from cloud.go2.navigation.navigator import navigator
    playback_viewers.close_owner_soon(session_id)

    lease = control_lease.snapshot()
    owns_motion = lease is not None and lease.owner_session_id == session_id
    pending = set(session_tasks.owned(session_id))
    if getattr(navigator, 'owner_session_id', None) == session_id:
        task = getattr(navigator, '_task', None)
        if isinstance(task, asyncio.Task):
            pending.add(task)
    if getattr(drive, 'owner_session_id', None) == session_id:
        task = getattr(drive, '_task', None)
        if isinstance(task, asyncio.Task):
            pending.add(task)
    pending.discard(asyncio.current_task())
    if owns_motion:
        control_lease.hold_for_handoff(lease)
    tasks_cancelled = session_tasks.cancel(session_id)
    navigation_stopped = navigator.stop(owner_session_id=session_id)
    drive_stopped = drive.stop(owner_session_id=session_id)
    motion_stopped = False
    if owns_motion and go2.is_connected:
        try:
            # Cancellation of relative motion also reaches navigation cleanup.
            # Send a synchronous zero-velocity packet here as
            # the immediate safety boundary, without waiting for task teardown.
            go2.stop_velocity()
            motion_stopped = True
        except Exception:
            logging.warning("[Go2/Safety] failed to stop motion for session %s", session_id)
    if pending:
        done, still_running = await asyncio.wait(pending, timeout=5.)
        await asyncio.gather(*done, return_exceptions=True)
    else:
        still_running = set()
    stop = {'result': 'accepted', 'reason': 'stop_unconfirmed'} if owns_motion else None
    lease_released = False
    if owns_motion and not still_running:
        current = control_lease.snapshot()
        if current and (current.owner_session_id, current.generation) == (session_id, lease.generation):
            try:
                stop = await asyncio.wait_for(navigator.stop_and_confirm(
                    owner_session_id=session_id, lease_generation=lease.generation), timeout=5.)
            except Exception:
                stop = {'result': 'accepted', 'reason': 'stop_unconfirmed'}
            if stop.get('result') == 'ok':
                lease_released = control_lease.release(session_id, generation=lease.generation,
                                                      stop_confirmed=True)
    return {
        "ok": True,
        "session_id": session_id,
        "tasks_cancelled": tasks_cancelled,
        "navigation_stopped": navigation_stopped,
        "drive_stopped": drive_stopped,
        "motion_stopped": motion_stopped,
        "lease_released": lease_released,
        "stop": stop,
        "cleanup_pending": bool(still_running),
    }


@router.get("/map/debug")
async def go2_map_debug(context=Depends(require_admin_read)):
    context = _normalize_context(context)
    _require_admin_persist(context)
    """返回原始体素消息的结构，用于诊断数据格式。"""
    raw = go2.voxel_raw
    if raw is None:
        return {"error": "no voxel data yet"}

    import numpy as np

    def _summarize(obj, depth=0):
        if depth > 4:
            return "..."
        if isinstance(obj, dict):
            return {k: _summarize(v, depth + 1) for k, v in obj.items()}
        if isinstance(obj, list):
            length = len(obj)
            if length == 0:
                return []
            sample = obj[:6]
            return {"__len__": length, "__sample__": [_summarize(x, depth + 1) for x in sample]}
        if isinstance(obj, np.ndarray):
            return {"__shape__": list(obj.shape), "__dtype__": str(obj.dtype),
                    "__sample__": _summarize(obj.reshape(-1)[:6].tolist(), depth + 1)}
        if isinstance(obj, np.generic):
            return obj.item()
        return obj

    # Capture immutable map/pose and freshness together, before expensive work.
    grid_obj = go2.occupancy_grid
    odom = go2.odom
    diagnostics = _summarize(go2.sensor_diagnostics)

    def build_grid_summary():
        try:
            from cloud.go2.navigation.occupancy_grid import PATH_CLEARANCE_M, TURN_CLEARANCE_M
            grid_summary = ({"floor_z": grid_obj.measured_floor_z,
                             "has_free_space_evidence": grid_obj.has_free_space_evidence,
                             "free_cells": int(np.count_nonzero(grid_obj.cells == 1)),
                             "unknown_cells": int(np.count_nonzero(grid_obj.cells == 0)),
                             "occupied_cells": int(np.count_nonzero(grid_obj.cells == 2)),
                             "raw_obstacle_cells": int(np.count_nonzero(grid_obj.obstacles)),
                             "inflated_only_cells": int(np.count_nonzero(
                                 (grid_obj.cells == 2) & ~grid_obj.obstacles)),
                             "path_clearance_m": PATH_CLEARANCE_M,
                             "turn_clearance_m": TURN_CLEARANCE_M}
                            if grid_obj is not None else None)
            if grid_summary is not None and odom and grid_obj.has_free_space_evidence:
                from cloud.go2.navigation.frontier import (
                    select_observation_target, raycast_directions, reachable_summary,
                )
                grid_summary["reachable_directions_m"] = raycast_directions(grid_obj, odom)
                grid_summary.update(reachable_summary(grid_obj, odom))
                from cloud.go2.navigation.observation_coverage import ObservationCoverage
                bounds = (grid_obj.origin[0], grid_obj.origin[1],
                          grid_obj.origin[0] + grid_obj.width[0] * grid_obj.resolution,
                          grid_obj.origin[1] + grid_obj.width[1] * grid_obj.resolution)
                selection = select_observation_target(grid_obj, odom,
                    ObservationCoverage(grid_obj.map_session, bounds=bounds), bounds=bounds)
                grid_summary["observation_target"] = selection.target.as_dict() if selection.target else None
                grid_summary["body_clear"] = grid_obj.is_body_clear(
                    odom["x"], odom["y"], odom.get("heading", 0.0))
        except (ValueError, TypeError):
            grid_summary = None
        return grid_summary

    from cloud.agents.common.runner import invoke_blocking
    grid_summary = await invoke_blocking(build_grid_summary)
    return {"diagnostics": diagnostics, "voxel": _summarize(raw), "grid": grid_summary}


@router.get("/diagnostics/rgb-lidar/capture")
async def capture_rgb_lidar_target(target: str, context=Depends(require_admin_read)):
    """Capture a named target and its paired 3D voxel sample without moving Go2."""
    from cloud.observability import bind_context
    from cloud.go2.perception.rgb_lidar import save_paired_sample
    from cloud.go2.perception.visual_target import save_diagnostic_frame
    from cloud.go2.perception.visual_target import detect_visible_target

    if not target.strip() or len(target) > 100:
        raise HTTPException(status_code=400, detail="请提供画面中的目标描述")
    if not go2.is_connected:
        raise HTTPException(status_code=503, detail="Go2 未连接")
    captured = await go2.frame_snapshot()
    voxel = go2.voxel_raw
    voxel_received_at = go2.voxel_received_at
    if captured is None or voxel is None:
        raise HTTPException(status_code=503, detail="视频或雷达数据尚未就绪")
    jpeg, frame = captured
    session_id = (context.session_id if isinstance(context, ExecutionContext)
                  else context.get("session_id") if isinstance(context, dict) else None)
    with bind_context(session_id=session_id):
        image_path = save_diagnostic_frame(jpeg, frame)
        observation = await detect_visible_target(jpeg, target, frame)
        sample_path = save_paired_sample(image_path, frame, voxel, voxel_received_at,
                                         observation.get("bbox_1000"))
    return {"target": target, "frame_id": frame.get("frame_id"),
            "observation": observation, "image_artifact": str(image_path) if image_path else None,
            "lidar_artifact": str(sample_path) if sample_path else None,
            "lidar_status": "paired" if sample_path else "unpaired",
            "voxel_skew_s": round(voxel_received_at - frame["received_at"], 3)
            if isinstance(voxel_received_at, (int, float)) else None,
            "motion_command_sent": False}


_map_image_task: asyncio.Task | None = None
_MAP_MAX_AGE_S = 20.0


def _map_is_current(robot, session, grid, observed_at):
    return (robot.is_connected and getattr(robot, '_odom_session_id', None) == session
            and robot.voxel_received_at is not None
            and 0 <= time.monotonic() - robot.voxel_received_at <= _MAP_MAX_AGE_S
            and (observed_at is None or 0 <= time.monotonic() - observed_at <= _MAP_MAX_AGE_S)
            and getattr(grid, 'session_id', session) == session)


@router.get("/map.png")
async def go2_map_image(context=Depends(require_authenticated_read)):
    from cloud.agents.go2.memory import spatial as spatial_memory
    from cloud.go2.navigation.navigator import navigator
    from cloud.go2.navigation.map_image import render_map_png

    global _map_image_task
    robot = go2
    session = getattr(robot, '_odom_session_id', None)
    grid = robot.occupancy_grid
    observed_at = getattr(grid, 'observed_at', None)
    if grid is None or not _map_is_current(robot, session, grid, observed_at):
        raise HTTPException(status_code=503, detail="地图数据尚未就绪")

    if _map_image_task is None or _map_image_task.done():
        # SessionMap snapshots are immutable. Capture overlays before handing
        # drawing, memory reads and PNG compression to the worker. Concurrent
        # viewers share this one job instead of queuing multiple full renders.
        odom = robot.odom.copy()
        if (robot.odom_received_at is None
                or time.monotonic() - robot.odom_received_at > 1.0
                or robot.odom_frame_id != grid.frame_id):
            odom = {}
        path = tuple(dict(point) for point in robot.global_path)
        target = navigator.target

        async def build():
            def render():
                return render_map_png(grid, odom, path, spatial_memory.list_locations(), target, session)
            content = await asyncio.to_thread(render)
            return content, robot, session, grid, observed_at

        _map_image_task = asyncio.create_task(build(), name='go2-map-image')
        _map_image_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
    try:
        content, source, source_session, source_grid, stamp = await asyncio.wait_for(
            asyncio.shield(_map_image_task), timeout=5.0)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=503, detail="地图生成超时") from exc
    if source is not robot or not _map_is_current(robot, source_session, source_grid, stamp):
        raise HTTPException(status_code=503, detail="地图数据已过期")
    return Response(content=content, media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"})
