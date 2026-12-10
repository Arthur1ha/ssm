"""Shared measured motion, velocity output, feedback and stop confirmation.

Relative movement runs directly. Route navigation supplies planning and route
tracking callbacks, while using the same owner, velocity loop and stop proof.
"""
import asyncio
from asyncio import create_task as create_planning_task, gather as gather_planning_tasks
from cloud.agents.common.runner import invoke_blocking
import logging
import math
import time
from enum import Enum

from cloud.go2.state import runtime_for
from cloud.go2.connection import go2
from cloud.go2.connection.fsm import CommandBlocked
from cloud.go2.control import control_lease, LeaseConflict
from cloud.go2.actions import (VELOCITY_LIMITS, resolve_move_speed,
    MOVE_DISTANCE_TOLERANCE_M, MOVE_ANGLE_TOLERANCE_RAD)
from cloud.go2.motion import (COMMAND_TTL_S, CONTROL_INTERVAL_S, TurnProgress, VelocityProfile,
                             turn_velocity, STOP_EVIDENCE_FRESH_S, STOP_LINEAR_SPEED_M_S,
                             STOP_ANGULAR_SPEED_RAD_S, STOP_SETTLE_S)
from cloud.observability import emit_agent_event

logger = logging.getLogger(__name__)

NAV_TIMEOUT          = 60.0   # s
MAP_STALE_S          = 2.0    # s
STOP_CONFIRMATION_S = 3.0  # same bounded window for fresh stationary feedback
TELEMETRY_RECOVERY_S = 3.0    # s; hold still while fresh odom/map packets resume
ARRIVAL_THRESHOLD    = 0.3    # m，普通导航到目标附近即可
HEADING_THRESHOLD    = math.radians(10)  # 普通导航只要求大致朝向；显式相对转向另用其角度容差
WALK_SPEED           = 0.3    # m/s
MAX_RETRIES          = 6
MIN_LINEAR_VEL       = 0.1    # m/s，路径跟随最低线速度
MOTION_PROGRESS_TIMEOUT_S = 5.0
LOOKAHEAD_DIST       = 0.6    # m，前瞻距离
REPLAN_INTERVAL      = 1.0    # s，重规划间隔
MAX_PATH_DEVIATION   = 0.8    # m，偏离路径超过此值立即重规划
MAX_SPIN_TIME        = 10.0   # s，初始转向超时
# 明显偏航时停稳转正，转正后连续走；不同阈值避免在临界角反复切换。
PATH_HEADING_INHIBIT = 0.3    # rad (~17°)，进入纠正
PATH_HEADING_RELEASE = 0.08  # rad (~5°)，结束纠正


class _MotionProgress:
    """Count commanded time per dimension; phase changes cannot erase stalls."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.anchors = {}
        self.active_s = {'translation': 0., 'rotation': 0.}
        self.last_at = None
        self.last_phase = None
        self.overall_at = None

    def observe(self, pose, vx, vy, now):
        phase = 'translation' if vx or vy else 'rotation'
        if self.last_at is None:
            self.anchors = {kind: pose.copy() for kind in self.active_s}
            self.overall_at = now
        else:
            self.active_s[self.last_phase] += max(0., now - self.last_at)
        for kind, anchor in self.anchors.items():
            delta = (math.hypot(pose['x']-anchor['x'], pose['y']-anchor['y'])
                     if kind == 'translation' else
                     abs(_normalize_angle(pose['heading']-anchor['heading'])))
            if delta >= (.02 if kind == 'translation' else .04):
                self.anchors[kind] = pose.copy()
                self.active_s[kind] = 0.
                self.overall_at = now
        self.last_at, self.last_phase = now, phase
        stalled_for = max(self.active_s[phase], now - self.overall_at)
        if stalled_for >= MOTION_PROGRESS_TIMEOUT_S:
            return {'motion_phase': phase, 'without_progress_s': round(stalled_for, 3)}
        return None


class NavMode(str, Enum):
    IDLE       = "idle"
    GOING_TO   = "going_to"
    PATROLLING = "patrolling"


class MotionController:
    """One physical motion owner for both finite moves and navigation."""

    def __init__(self) -> None:
        self.mode = NavMode.IDLE
        self.target: str | None = None
        self.patrol_stops: list[str] = []
        self._task: asyncio.Task | None = None
        self.task_id: str | None = None
        self.status = "idle"
        self.reason: str | None = None
        self.message: str | None = None
        self.current_path: list[tuple[int, int]] | None = None
        self.current_grid_obj = None
        self.actual_goal: dict | None = None
        self.owner_session_id: str | None = None
        self.last_trusted_pose: dict | None = None
        self.task_records: dict[str, dict] = {}
        self._life_tokens = {}
        self.last_stop_diagnostics = {}
        self._stop_evidence = None
        self._stop_generation = 0

    @property
    def localization_session(self):
        return getattr(go2, '_odom_session_id', None)


    @property
    def state(self) -> dict:
        return {"mode": self.mode, "task_id": self.task_id, "status": self.status,
                "reason": self.reason, "message": self.message, "target": self.target,
                "actual_goal": self.actual_goal, "patrol_stops": self.patrol_stops,
                "last_trusted_pose": self.last_trusted_pose,
                "owner_session_id": self.owner_session_id}


    def _begin(self, name: str, owner_session_id: str, task: asyncio.Task) -> str:
        import uuid
        runtime = runtime_for(go2)
        if runtime is not None and (runtime.active_reason() or go2.body_ready_reason() or go2.body_state not in {'standing', 'moving'} or go2.pending_action):
            raise ValueError(runtime.active_reason() or 'body_not_ready')
        self.stop()
        self._stop_evidence = None
        self._stop_generation += 1
        self.task_id = uuid.uuid4().hex
        if runtime is not None and runtime.life_task_available:
            self._life_tokens[self.task_id] = runtime.begin_life('play', owner_session_id, self.task_id)
        self.status = "accepted"
        self.reason = None
        self.message = None
        self.last_trusted_pose = None
        self.actual_goal = None
        self.current_path = None
        self.current_grid_obj = None
        self.target = name
        self.mode = NavMode.GOING_TO
        self.owner_session_id = owner_session_id
        self._task = task
        if runtime is not None:
            runtime.commit('navigation_accepted', navigation_active=True)
            accepted_id, accepted_epoch = self.task_id, runtime.data['epoch']
            def finished(_task):
                if self.task_id == accepted_id and runtime.data['epoch'] == accepted_epoch:
                    runtime.commit('navigation_finished', navigation_active=False)
                    from cloud.go2.mode.free_explore import drive
                    drive.resume_after_user()
            task.add_done_callback(finished)
        self.task_records[self.task_id] = {"task_id": self.task_id, "status": "accepted",
                                           "target": name, "reason": None, "message": None}
        if len(self.task_records) > 50:
            self.task_records.pop(next(iter(self.task_records)))
        return self.task_id


    def task_result(self, task_id: str) -> dict | None:
        result = self.task_records.get(task_id)
        return result.copy() if result is not None else None


    async def move_relative(self, direction: str, *, distance_m: float | None = None,
                            angle_deg: float | None = None, speed: float | None = None,
                            context) -> dict:
        """Execute a body-axis distance or cumulative turn without a route."""
        from cloud.go2.tools.executor import validate_execution_context
        from cloud.go2.navigation.contact_push import current_contact_motion
        validate_execution_context(context)
        contact = current_contact_motion(context, direction)
        speed = resolve_move_speed(direction, speed)
        snapshot, reason = self.snapshot()
        if reason:
            return {"result": "blocked", "reason": reason,
                    "message": "定位或地图尚未就绪，未开始移动。"}
        start = snapshot[0].copy()
        session = getattr(go2, "_odom_session_id", None)
        if (not session or start.get("session_id") != session
                or not all(type(start.get(k)) in (int, float) and math.isfinite(start[k])
                           for k in ("x", "y", "heading"))):
            return {"result": "blocked", "reason": "localization_unavailable",
                    "message": "缺少当前定位会话的可靠位置，未开始移动。"}
        turning = direction in {"turn_left", "turn_right"}
        offsets = {"forward": 0., "backward": math.pi, "left": math.pi/2, "right": -math.pi/2}
        axis = start["heading"] + offsets.get(direction, 0.)
        sign = -1 if direction == "turn_right" else 1
        heading = _normalize_angle(start["heading"] + sign * math.radians(angle_deg)) if turning else start["heading"]
        x = start["x"] if turning else start["x"] + distance_m * math.cos(axis)
        y = start["y"] if turning else start["y"] + distance_m * math.sin(axis)
        loc = {"name": "相对移动", "x": x, "y": y, "heading": heading,
               "session_id": session, "frame_id": "odom", "relative_motion": True,
               "relative_direction": direction, "motion_axis": axis,
               "speed_limit": None if turning else speed,
               "arrival_tolerance_m": MOVE_DISTANCE_TOLERANCE_M,
               "context": context}
        if contact is not None:
            loc.update(contact_push=contact, heading=None)
        if turning:
            loc['turn_speed'] = speed
            loc['_turn_progress'] = TurnProgress(start['heading'], go2.odom_received_at,
                                                  sign * math.radians(angle_deg))
        if contact is not None:
            contact.check()
            lease = control_lease.heartbeat_session(context.session_id, generation=contact.lease_generation)
        else:
            lease = control_lease.acquire(context)
        task = asyncio.current_task()
        self._begin("相对移动", context.session_id, task)
        receipt = await self.run_goal("相对移动", loc)
        # EnterMoveControl and the admitted Move may advance the same user's
        # lease. Cleanup belongs to that admitted generation, not the lease
        # captured before those internal dispatches. Never reacquire here.
        lease = (loc.get('_move_control') or {}).get('lease') or lease
        owner = control_lease.snapshot()
        if (owner is None or (owner.owner_session_id, owner.generation) != (context.session_id, lease.generation)
                or getattr(go2, "_odom_session_id", None) != session):
            stop = {"result": "accepted", "reason": "control_or_session_changed"}
        else:
            stop = await self.stop_and_confirm(owner_session_id=context.session_id,
                                               _move_control=loc.get('_move_control'),
                                               lease_generation=lease.generation)
        final = self.last_trusted_pose if stop.get("result") == "ok" else receipt.get("last_trusted_pose")
        if not final or final.get("session_id") != session:
            final = None
        distance = ((final["x"] - start["x"]) * math.cos(axis)
                    + (final["y"] - start["y"]) * math.sin(axis)) if final else None
        angle = None
        if turning and final:
            turn = loc['_turn_progress']
            turn.observe(final['heading'], go2.odom_received_at)
            angle = sign * math.degrees(turn.angle)
        measured = angle if turning else distance
        requested = angle_deg if turning else distance_m
        tolerance = math.degrees(MOVE_ANGLE_TOLERANCE_RAD) if turning else MOVE_DISTANCE_TOLERANCE_M
        completed = (receipt["status"] == "succeeded" and stop.get("result") == "ok"
                     and measured is not None and abs(measured - requested) <= tolerance)
        status = "ok" if completed else "cancelled" if receipt["status"] == "cancelled" else "blocked"
        reason = None if completed else receipt.get("reason") or "distance_not_reached"
        if stop.get("result") != "ok":
            status, reason = "accepted", "stop_unconfirmed"
        labels = {"forward": "向前移动", "backward": "向后移动", "left": "向左移动",
                  "right": "向右移动", "turn_left": "向左转", "turn_right": "向右转"}
        unit = "度" if turning else "米"
        message = (f"{labels[direction]}约{measured:.2f}{unit}，目标{requested:g}{unit}。"
                   if measured is not None else "未取得可靠的实际位移反馈。")
        if completed:
            message += "已达到本次目标并确认停稳。"
        elif stop.get("result") != "ok":
            message += "尚未确认机身停稳，不能算完成。"
        else:
            detail = ("后续未观察到继续移动" if reason == "motion_not_observed"
                      and measured is not None and measured > tolerance else receipt.get('message') or reason)
            message += f"未完成本次目标，已确认停稳；{detail}。"
        result = {"result": status, "reason": reason, "message": message,
                  "task_id": receipt.get("task_id"), "direction": direction,
                  "requested_distance_m": distance_m, "distance_m": round(distance, 3) if distance is not None else None,
                  "requested_angle_deg": angle_deg, "angle_deg": round(angle, 2) if turning and angle is not None else None,
                  "start_pose": start, "last_trusted_pose": final, "stop": stop,
                  "navigation": receipt, "confirmation": "odometry_and_stop" if completed else None}
        if task.cancelling():
            raise asyncio.CancelledError
        return result


    async def run_goal(self, name: str, loc: dict | None = None, *, route=None) -> dict:
        task = asyncio.current_task()
        task_id = self.task_id
        run_owner = self.owner_session_id
        run_lease = control_lease.snapshot()
        velocity_profile = VelocityProfile()
        planning_task = None
        planning_pose = None

        def owns_run_lease():
            owner = control_lease.snapshot()
            return run_lease is None or bool(owner and
                (owner.owner_session_id, owner.generation) ==
                (run_lease.owner_session_id, run_lease.generation))

        def stop_motion(reason):
            # Safety stops bypass smoothing; the next move ramps from rest.
            if velocity_profile.sent_at is not None:
                watchdog = getattr(go2, '_last_velocity_watchdog', None)
                timed_out = bool(watchdog and watchdog['at'] >= velocity_profile.sent_at)
                emit_agent_event('navigation.progress', task_id=task_id,
                                 phase='motion_paused',
                                 reason='velocity_refresh_timeout' if timed_out else reason,
                                 **({'diagnostics': watchdog['diagnostics']} if timed_out else {}),
                                 last_command=dict(zip(('vx', 'vy', 'yaw'), velocity_profile.velocity)))
            velocity_profile.reset()
            if owns_run_lease():
                go2.move_velocity(0, 0, 0)

        try:
            if loc is None:
                return self._finish("blocked", "location_not_found", f"找不到地点「{name}」", task_id)
            if route is None and not loc.get('relative_motion'):
                return self._finish('blocked', 'route_required', '坐标运动需要导航路线', task_id)
            if not loc.get("session_id") or loc["session_id"] != getattr(go2, "_odom_session_id", None):
                return self._finish("blocked", "map_mismatch", "地点不属于当前 odom 会话", task_id)
            if (loc.get("frame_id") != "odom" or
                    not all(isinstance(loc.get(k), (int, float)) and math.isfinite(loc[k]) for k in ("x", "y")) or
                    (loc.get("heading") is not None and not math.isfinite(loc["heading"]))):
                return self._finish("blocked", "invalid_location", "地点坐标无效", task_id)
            bounds = loc.get("bounds")
            if bounds is not None and (len(bounds) != 4 or not all(math.isfinite(v) for v in bounds)
                                       or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
                return self._finish("blocked", "invalid_search_scope", "搜索范围无效", task_id)
            speed_limit = loc.get("speed_limit")
            if speed_limit is not None and (not isinstance(speed_limit, (int, float))
                                            or not math.isfinite(speed_limit)
                                            or not MIN_LINEAR_VEL <= speed_limit <= (
                                                max(VELOCITY_LIMITS['x'], VELOCITY_LIMITS['y'])
                                                if loc.get("relative_motion") else WALK_SPEED)):
                return self._finish("blocked", "invalid_speed_limit", "导航速度限制无效", task_id)
            turn_speed = loc.get("turn_speed", VELOCITY_LIMITS['z'])
            if (type(turn_speed) not in (int, float) or not math.isfinite(turn_speed)
                    or not 0 < turn_speed <= VELOCITY_LIMITS['z']):
                return self._finish("blocked", "invalid_speed_limit", "导航角速度无效", task_id)
            precise_tolerance = loc.get("arrival_tolerance_m")
            if precise_tolerance is not None and (type(precise_tolerance) not in (int, float)
                    or not math.isfinite(precise_tolerance) or not .05 <= precise_tolerance <= ARRIVAL_THRESHOLD):
                return self._finish("blocked", "invalid_arrival_tolerance", "导航到点容差无效", task_id)
            command_floor = loc.get("minimum_command_speed")
            if command_floor is None:
                command_floor = MIN_LINEAR_VEL
            if (type(command_floor) not in (int, float) or not math.isfinite(command_floor)
                    or not MIN_LINEAR_VEL <= command_floor <= (speed_limit or WALK_SPEED)):
                return self._finish("blocked", "invalid_command_floor", "导航指令下限无效", task_id)
            self.status = "executing"
            if task_id in self.task_records:
                self.task_records[task_id]["status"] = "executing"
            context = loc.get("context")
            deadline = time.monotonic() + min(NAV_TIMEOUT,
                max(0., context.expires_at - time.time()) if context and context.expires_at else NAV_TIMEOUT)
            last_replan = 0.0
            replan_count = 0
            path = None
            grid_obj = None
            goal = None
            sensor_gap_since = None
            sensor_gap_reason = None
            last_command = None
            start_pose = None
            progress = _MotionProgress()
            avoided_points = []
            # A cached pose can be used to inspect/plan, but never to refresh
            # movement. Every control iteration needs a subsequent odom packet.
            last_control_stamp = getattr(go2, 'odom_received_at', None)
            motion_gap_since = None
            body_gap_since = None
            turning_to_heading = True  # Align once before the first translation.
            aligning_at_goal = False
            settled_heading_error = math.inf
            settled_distance_error = math.inf
            translation_heading = None
            translation_axis = None
            iteration_started = time.monotonic()

            async def next_control_tick():
                # Processing time belongs inside the 50 ms period. Adding a
                # full sleep after it slows feedback and consumes the watchdog
                # budget on every iteration.
                await asyncio.sleep(max(0., CONTROL_INTERVAL_S -
                                        (time.monotonic() - iteration_started)))

            motion_started = False
            async def send_motion(vx, vy, yaw, pose):
                """Require progress in the dimension actually being commanded."""
                nonlocal last_command, motion_started, last_control_stamp, motion_gap_since, run_lease
                self._stop_evidence = None
                from cloud.go2.navigation.scope import check_navigation_motion
                try:
                    check_navigation_motion()
                except ValueError as exc:
                    stop_motion(str(exc))
                    return {'reason': str(exc)}
                stamp = getattr(go2, 'odom_received_at', None)
                if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                        or (last_control_stamp is not None and stamp <= last_control_stamp)):
                    # Never refresh a velocity command using the same cached
                    # sample. A duplicate packet is not a new stop/start action:
                    # withhold output; the unchanged .3s watchdog bounds motion.
                    now = time.monotonic()
                    if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                            or velocity_profile.sent_at is not None
                            and now - velocity_profile.sent_at >= COMMAND_TTL_S):
                        stop_motion('odometry_not_updated')
                        progress.reset()
                    if motion_gap_since is None:
                        motion_gap_since = now
                    if now - motion_gap_since >= TELEMETRY_RECOVERY_S:
                        return {'reason': 'localization_unavailable'}
                    return None
                last_control_stamp, motion_gap_since = stamp, None
                if ((not loc.get('relative_motion') and not motion_started)
                        or motion_started and getattr(go2, 'motion_preparation_required', False)):
                    # Native stops reset MCF's gait even within one task.
                    # Reprepare after a pause without replaying task admission.
                    prepare = getattr(go2, 'prepare_motion', None)
                    if callable(prepare):
                        await prepare()
                        motion_started = True
                        velocity_profile.reset()
                        progress.reset()
                        # Preparation yields. Recompute the pose, route and
                        # lease on the next iteration before sending speed.
                        return None
                    motion_started = True
                previous = velocity_profile.velocity
                previous_axis = next((i for i, value in enumerate(previous) if abs(value) > 1e-9), None)
                next_axis = next((i for i, value in enumerate((vx, vy, yaw)) if abs(value) > 1e-9), None)
                if any(previous) and previous_axis != next_axis:
                    # Walk and turn are separate body actions. Finish braking
                    # before changing between them, rather than blending a
                    # forward/sideways remnant into the next rotation.
                    stop_motion('walk_turn_transition')
                    if not await self._confirm_stopped(None, None):
                        return {'reason': 'stop_unconfirmed'}
                    progress.reset()
                    return None  # Recompute from the new pose and permissions.
                command_at = time.monotonic()
                vx, vy, yaw = velocity_profile.preview((vx, vy, yaw), command_at)
                if sum(abs(value) > 1e-9 for value in (vx, vy, yaw)) > 1:
                    stop_motion('mixed_motion_command')
                    return {'reason': 'mixed_motion_command'}
                # Smoothing retains momentum while changing direction. Check
                # that actual command as well as the requested path, using the
                # current shared map and keepout constraints. No cargo
                # association or map construction belongs in this loop.
                live, grid = pose, fresh_grid
                body_clear = getattr(grid, 'is_body_clear', None)
                if body_clear is not None and not loc.get('contact_push'):
                    c, s = math.cos(live['heading']), math.sin(live['heading'])
                    for horizon in (.1, .2, COMMAND_TTL_S):
                        px = live['x'] + (vx*c-vy*s) * horizon
                        py = live['y'] + (vx*s+vy*c) * horizon
                        keepout = loc.get('keepout')
                        if (keepout and math.hypot(px-keepout[0], py-keepout[1]) < keepout[2]
                                or not body_clear(px, py, live['heading']+yaw*horizon)):
                            stop_motion('body_clearance_unavailable')
                            return {'reason': 'body_clearance_unavailable',
                                    'command': {'vx': vx, 'vy': vy, 'yaw': yaw}}
                admitted_first_frame = False
                if loc.get("relative_motion") and not motion_started:
                    from cloud.go2.tools.executor import execute_action
                    restore_control = getattr(go2, '_move_control_active', None) is False
                    ready = await execute_action("EnterMoveControl", context=context)
                    if ready.get("result") not in {"ok", "accepted"}:
                        return {"reason": ready.get("error") or "motion_start_rejected", "start": ready}
                    loc['_move_control'] = {
                        'restore': restore_control, 'lease': control_lease.snapshot(),
                        'session': loc['session_id']}
                    started = await execute_action("Move", {"x": vx, "y": vy, "z": yaw}, context=context)
                    loc['_move_control']['lease'] = control_lease.snapshot()
                    if started.get("result") not in {"ok", "accepted"}:
                        return {"reason": started.get("error") or "motion_start_rejected", "start": started}
                    motion_started = True
                    run_lease = loc['_move_control']['lease']
                    admitted_first_frame = True
                    # Gateway calls yield; recheck sensor and task ownership
                    # before beginning the periodic stream of this same action.
                    _, changed = self._snapshot()
                    if changed or loc['session_id'] != getattr(go2, '_odom_session_id', None):
                        return {"reason": changed or "map_mismatch"}
                    control_lease.heartbeat_session(run_owner,
                        generation=run_lease.generation if run_lease else None)
                stalled = progress.observe(pose, vx, vy, time.monotonic())
                if stalled:
                    return {**stalled, 'last_command': last_command}
                try:
                    command_at = time.monotonic()
                    if not admitted_first_frame:
                        from cloud.go2.navigation.scope import (
                            current_navigation_context, current_navigation_goal,
                            navigation_started, navigation_preflight, mark_navigation_started,
                        )
                        navigation_context = current_navigation_context()
                        if (navigation_context is not None and not navigation_started(
                                navigation_context, current_navigation_goal(navigation_context))):
                            # Admission of the original event is checked at the
                            # first real velocity dispatch, not during perception.
                            await navigation_preflight(navigation_context)
                            _, changed = self._snapshot()
                            if changed:
                                stop_motion(changed)
                                return {'reason': changed}
                        check_navigation_motion()
                        go2.move_velocity(vx, vy, yaw, deadman_s=COMMAND_TTL_S, source='navigation')
                        if navigation_context is not None and any((vx, vy, yaw)):
                            mark_navigation_started(navigation_context)
                except CommandBlocked as exc:
                    if str(exc) != '等待有效设备反馈':
                        raise
                    # A planner/deadman pause may invalidate body confirmation
                    # after this iteration's snapshot. Yield to actual telemetry;
                    # the outer loop owns the bounded recovery and all rechecks.
                    stop_motion('posture_not_confirmed')
                    progress.reset()
                    return None
                last_command = {"vx": round(vx, 3), "vy": round(vy, 3), "yaw": round(yaw, 3)}
                velocity_profile.sent((vx, vy, yaw), command_at)
                return None

            while time.monotonic() < deadline:
                iteration_started = time.monotonic()
                if loc.get('contact_push') is not None:
                    loc['contact_push'].check()
                if self.owner_session_id != "system":
                    try:
                        control_lease.heartbeat_session(run_owner,
                            generation=run_lease.generation if run_lease else None)
                    except LeaseConflict:
                        return self._finish("cancelled", "control_lease_lost", "运动租约已失效", task_id)
                snapshot, reason = self._snapshot()
                if reason:
                    progress.reset()
                    now = time.monotonic()
                    recoverable = (reason in {"localization_unavailable", "map_unavailable"}
                                   and getattr(go2, "is_connected", False))
                    if sensor_gap_since is None or not recoverable:
                        try:
                            stop_motion(reason)
                        except (RuntimeError, ValueError):
                            pass
                    if recoverable:
                        if sensor_gap_since is None:
                            sensor_gap_since = now
                            sensor_gap_reason = reason
                            logger.warning("[Go2/Nav] telemetry paused reason=%s diagnostics=%s",
                                           reason, getattr(go2, "sensor_diagnostics", None))
                        if now - sensor_gap_since < TELEMETRY_RECOVERY_S:
                            await next_control_tick()
                            continue
                    diagnostics = {
                        "sensor": getattr(go2, "sensor_diagnostics", None),
                        "latest_reason": reason,
                        "last_command": last_command,
                        "gap_s": round(now - sensor_gap_since, 3) if sensor_gap_since is not None else None,
                        "displacement_m": round(math.hypot(
                            self.last_trusted_pose["x"] - start_pose["x"],
                            self.last_trusted_pose["y"] - start_pose["y"]), 3)
                            if self.last_trusted_pose and start_pose else None,
                    }
                    return self._finish("failed", sensor_gap_reason if recoverable else reason,
                                        "定位或地图数据中断，已停止导航", task_id,
                                        diagnostics=diagnostics)
                if sensor_gap_since is not None:
                    logger.info("[Go2/Nav] telemetry resumed after %.2fs; replanning",
                                time.monotonic() - sensor_gap_since)
                    sensor_gap_since = None
                    sensor_gap_reason = None
                    path = None
                if loc["session_id"] != getattr(go2, "_odom_session_id", None):
                    return self._finish("blocked", "map_mismatch", "定位会话已变化，导航已停止", task_id)
                body_check = getattr(go2, 'body_ready_reason', None)
                body_reason = body_check() if callable(body_check) else None
                if body_reason:
                    if body_reason != '等待有效设备反馈':
                        return self._finish('blocked', body_reason,
                                            '身体反馈不可用，未继续发送移动指令', task_id)
                    if body_gap_since is None:
                        body_gap_since = time.monotonic()
                        stop_motion('posture_not_confirmed')
                        logger.info('[Go2/Nav] waiting for body feedback after pause')
                    if time.monotonic() - body_gap_since >= TELEMETRY_RECOVERY_S:
                        return self._finish('blocked', 'posture_not_confirmed',
                            '暂停后的身体反馈尚未恢复，未继续发送移动指令', task_id,
                            diagnostics={'body_reason': body_reason,
                                         'gap_s': round(time.monotonic() - body_gap_since, 3)})
                    progress.reset()
                    await asyncio.sleep(.1)
                    continue
                if body_gap_since is not None:
                    logger.info('[Go2/Nav] body feedback resumed after %.2fs; replanning',
                                time.monotonic() - body_gap_since)
                    body_gap_since = None
                    path = None
                    progress.reset()
                odom, fresh_grid = snapshot
                if loc.get("relative_motion") and odom.get("session_id") != loc["session_id"]:
                    return self._finish("blocked", "map_mismatch", "定位会话已变化，移动已停止", task_id)
                if start_pose is None:
                    start_pose = odom.copy()
                    translation_heading = odom['heading']
                keepout = loc.get("keepout")
                if keepout and math.hypot(odom["x"] - keepout[0], odom["y"] - keepout[1]) < keepout[2]:
                    return self._finish("blocked", "target_keepout_breached", "目标安全距离不足", task_id)
                self.last_trusted_pose = odom.copy()
                near_radius = loc.get("stop_when_near_target_m")
                face_target = loc.get("face_target")
                if near_radius is not None and face_target is not None:
                    target_distance = math.hypot(
                        odom["x"] - face_target[0], odom["y"] - face_target[1])
                    if target_distance <= near_radius:
                        self.actual_goal = {"x": odom["x"], "y": odom["y"], "adjusted": True}
                        if await self._confirm_stopped((odom["x"], odom["y"], True), None):
                            return self._finish("succeeded", None, "已接近目标并停稳", task_id)
                        return self._finish("failed", "arrival_unconfirmed", "未能确认停稳抵达", task_id)
                now = time.monotonic()
                if (not loc.get('relative_motion') and not aligning_at_goal
                        and path is not None and planning_task is None
                        and now - last_replan >= REPLAN_INTERVAL):
                    # A periodic plan may be slow. Keep validating/controlling
                    # the current route against each live map while it runs.
                    planning_pose = odom.copy()
                    planning_task = create_planning_task(invoke_blocking(
                        route._plan_path, loc.copy(), fresh_grid, planning_pose, avoided_points.copy()))
                    last_replan = now
                if loc.get('relative_motion'):
                    # Basic movement follows its measured body-axis goal. It
                    # has no route, waypoint selection or background planner.
                    path, grid_obj = [], fresh_grid
                    goal = (loc['x'], loc['y'], False)
                    self.actual_goal = {'x': goal[0], 'y': goal[1], 'adjusted': False}
                if not aligning_at_goal and (path is None or planning_task is not None and planning_task.done()):
                    if path is None:
                        # A safety invalidation requires a new route from rest;
                        # a pending periodic result cannot undo that stop.
                        if planning_task is not None:
                            planning_task.cancel()
                            await gather_planning_tasks(planning_task, return_exceptions=True)
                            planning_task = None
                        planned_pose = odom.copy()
                        planned = await invoke_blocking(route._plan_path, loc, fresh_grid, odom, avoided_points)
                    else:
                        planned_pose = planning_pose
                        planned = planning_task.result()
                        planning_task = None
                    # Planning yields control. Its input may be stale or the
                    # device/session/owner may have changed before it returns.
                    latest, latest_reason = self._snapshot()
                    if latest_reason:
                        stop_motion(latest_reason)
                        progress.reset()
                        path = None
                        await asyncio.sleep(.1)
                        continue
                    odom, fresh_grid = latest
                    if loc['session_id'] != getattr(go2, '_odom_session_id', None):
                        return self._finish('blocked', 'map_mismatch', '定位会话已变化，导航已停止', task_id)
                    if self.owner_session_id != 'system':
                        try:
                            control_lease.heartbeat_session(run_owner,
                                generation=run_lease.generation if run_lease else None)
                        except LeaseConflict:
                            return self._finish('cancelled', 'control_lease_lost', '运动租约已失效', task_id)
                    if (math.hypot(odom['x']-planned_pose['x'], odom['y']-planned_pose['y']) > .10
                            or abs(_normalize_angle(odom['heading']-planned_pose['heading'])) > .15):
                        if path is None:
                            stop_motion('plan_pose_changed')
                            progress.reset()
                        # A stale replacement is discarded. The previous path
                        # is still subject to all live footprint checks.
                        await asyncio.sleep(.1)
                        continue
                    self.last_trusted_pose = odom.copy()
                    if keepout and math.hypot(odom['x']-keepout[0], odom['y']-keepout[1]) < keepout[2]:
                        return self._finish('blocked', 'target_keepout_breached', '目标安全距离不足', task_id)
                    if planned is None:
                        reason = "body_clearance_unavailable" if avoided_points else "no_known_free_path"
                        message = ("地图未确认机身可通行路线，已停止" if avoided_points
                                   else "目标不在已知可通行区域")
                        return self._finish("blocked", reason, message, task_id)
                    path, grid_obj, goal = planned
                    self.current_path = path
                    self.current_grid_obj = grid_obj
                    self.actual_goal = {"x": goal[0], "y": goal[1], "adjusted": goal[2]}
                    last_replan = now
                    replan_count += 1
                    route_x, route_y = route.lookahead(
                        path, grid_obj, odom['x'], odom['y'], odom['heading'],
                        {'x': goal[0], 'y': goal[1]}, front_only=not loc.get('strafe'))
                    emit_agent_event(
                        "navigation.progress", task_id=task_id,
                        replan_count=replan_count,
                        pose_odom_xy=[round(odom["x"], 3), round(odom["y"], 3)],
                        displacement_m=round(math.hypot(
                            odom["x"] - start_pose["x"],
                            odom["y"] - start_pose["y"]), 3),
                        goal_odom_xy=[round(goal[0], 3), round(goal[1], 3)],
                        last_command=last_command,
                        motion_mode=loc.get('relative_direction') or (
                            'body_axis_translation' if loc.get('strafe') else 'turn_then_forward'),
                        pose_heading_rad=odom['heading'],
                        lookahead_odom_xy=[round(route_x, 3), round(route_y, 3)],
                        route_heading_error_rad=_normalize_angle(
                            math.atan2(route_y-odom['y'], route_x-odom['x'])-odom['heading']),
                    )
                dx, dy = goal[0] - odom["x"], goal[1] - odom["y"]
                dist = math.hypot(dx, dy)
                relative_translation = loc.get('relative_direction') in {'forward', 'backward', 'left', 'right'}
                if loc.get('relative_direction') in {'turn_left', 'turn_right'}:
                    # A turn requests an angle, not a return to the exact XY
                    # origin after the feet/body shift slightly during rotation.
                    dist = 0.
                elif relative_translation:
                    # A body-axis distance request finishes on its measured
                    # projected distance, without adding another axis to chase
                    # a small lateral odometry/heading drift.
                    axis = loc['motion_axis']
                    dist = max(0., dx * math.cos(axis) + dy * math.sin(axis))
                stop_cell_tolerance = loc.get("stop_cell_tolerance_m")
                if (near_radius is not None and stop_cell_tolerance is not None
                        and 0 < stop_cell_tolerance <= 0.5
                        and dist <= stop_cell_tolerance):
                    body_clear = getattr(fresh_grid, "is_body_clear", None)
                    if body_clear is None or not body_clear(odom["x"], odom["y"], odom["heading"]):
                        return self._finish("blocked", "body_clearance_unavailable",
                                            "地图未确认当前停步位置安全，已停止", task_id)
                    self.actual_goal = {"x": odom["x"], "y": odom["y"], "adjusted": True}
                    if await self._confirm_stopped((odom["x"], odom["y"], True), None):
                        return self._finish("succeeded", None, "已在目标停靠点附近停稳", task_id)
                    return self._finish("failed", "arrival_unconfirmed", "未能确认停稳抵达", task_id)
                arrival_tolerance = ARRIVAL_THRESHOLD / 2 if near_radius is not None else ARRIVAL_THRESHOLD
                if precise_tolerance is not None:
                    arrival_tolerance = min(arrival_tolerance, precise_tolerance)
                heading_tolerance = (MOVE_ANGLE_TOLERANCE_RAD
                    if loc.get('relative_direction') in {'turn_left', 'turn_right'} else HEADING_THRESHOLD)
                arrival_stop_goal = None if loc.get('coarse_arrival') else goal
                if aligning_at_goal or dist < arrival_tolerance:
                    if not aligning_at_goal and not loc.get('relative_motion'):
                        aligning_at_goal = True
                        emit_agent_event('navigation.progress', task_id=task_id,
                            phase='arrival_alignment',
                            pose_odom_xy=[round(odom['x'], 3), round(odom['y'], 3)],
                            goal_odom_xy=[round(goal[0], 3), round(goal[1], 3)])
                        # Acquire the position from rest before choosing the
                        # final heading. Turning may shift odom across the
                        # arrival boundary; that must never reselect the route
                        # point immediately beside/behind the body.
                        if any(velocity_profile.velocity[:2]) and (
                                loc.get('heading') is not None or loc.get('face_target') is not None):
                            stop_motion('arrival_position')
                            if not await self._confirm_stopped(arrival_stop_goal, None, arrival_tolerance,
                                                               heading_tolerance):
                                return self._finish('failed', 'arrival_unconfirmed',
                                    '未能确认停稳抵达', task_id,
                                    diagnostics=dict(self.last_stop_diagnostics))
                            progress.reset()
                            await asyncio.sleep(CONTROL_INTERVAL_S)
                            continue  # Recheck live pose, map and ownership.
                    if (not loc.get('relative_motion') and not loc.get('coarse_arrival')
                            and dist >= arrival_tolerance):
                        stop_motion('arrival_position_drift')
                        if not await self._confirm_stopped(goal, None, arrival_tolerance,
                                                           heading_tolerance):
                            return self._finish('failed', 'arrival_unconfirmed',
                                '到点转向后位置超出容差，已停止', task_id,
                                diagnostics=dict(self.last_stop_diagnostics))
                        await next_control_tick()
                        continue
                    arrival_heading = loc.get('heading')
                    if arrival_heading is None and loc.get('face_target') is not None:
                        fx, fy = loc['face_target']
                        bias = loc.get('face_target_bias_rad', 0.)
                        arrival_heading = math.atan2(fy-odom['y'], fx-odom['x']) + (
                            bias() if callable(bias) else bias)
                    if arrival_heading is not None:
                        turn = loc.get('_turn_progress')
                        if turn is not None:
                            turn.observe(odom['heading'], go2.odom_received_at)
                        heading_error = (turn.remaining if turn is not None else
                                         _normalize_angle(arrival_heading - odom["heading"]))
                        # Crossing the target must brake to rest before a
                        # reverse correction, including a sample that skips
                        # over the entire tolerance band.
                        reversing_turn = (turn is not None and
                                          velocity_profile.velocity[2] * heading_error < 0)
                        braking_turn = turn is not None and turn.should_brake()
                        if (abs(heading_error) > heading_tolerance
                                and not reversing_turn and not braking_turn):
                            # Check the actual upcoming signed sweep. Wrapping
                            # a multi-turn endpoint would check the wrong arc.
                            sweep_heading = (odom['heading'] + math.copysign(
                                min(abs(heading_error), turn_speed * COMMAND_TTL_S), heading_error)
                                if turn is not None else arrival_heading)
                            details = self._turn_details(fresh_grid, odom, sweep_heading)
                            if not details["clear"]:
                                return self._finish("blocked", "turn_clearance_unavailable",
                                                    "转向扫掠空间未确认，已停止", task_id,
                                                    diagnostics=details)
                            yaw = turn_velocity(heading_error, turn_speed, heading_tolerance)
                            stalled = await send_motion(0, 0, yaw, odom)
                            if stalled:
                                return self._finish("blocked", stalled.get("reason") or "motion_not_observed",
                                                    "设备约束拒绝启动转向" if stalled.get("reason") else
                                                    "转向指令未产生可确认的转动，已停止", task_id,
                                                    diagnostics=stalled)
                            await next_control_tick()
                            continue
                    stop_goal = ((odom['x'], odom['y'], False) if loc.get('relative_motion')
                                 else arrival_stop_goal)
                    velocity_profile.reset()  # _confirm_stopped sends the immediate zero command.
                    turn = loc.get('_turn_progress')
                    stopped = await self._confirm_stopped(
                        None if turn is not None else stop_goal,
                        None if turn is not None else arrival_heading,
                        arrival_tolerance, heading_tolerance,
                        **({'_turn_progress': turn} if turn is not None else {}))
                    if turn is not None and stopped:
                        residual = abs(turn.remaining)
                        if residual > heading_tolerance:
                            # A native stop can coast past the requested angle.
                            # Correct in this same task only after real rest,
                            # retaining signed cumulative progress and the
                            # original deadline. Never reverse a live stream.
                            if residual < settled_heading_error - 1e-6:
                                settled_heading_error = residual
                                progress.reset()
                                emit_agent_event('navigation.progress', task_id=task_id,
                                    phase='arrival_heading_correction',
                                    target_heading_rad=arrival_heading,
                                    heading_error_rad=turn.remaining,
                                    stop=dict(self.last_stop_diagnostics))
                                await next_control_tick()
                                continue
                            return self._finish('failed', 'arrival_unconfirmed',
                                '停稳后转角纠偏未收敛，已停止', task_id,
                                diagnostics={**self.last_stop_diagnostics,
                                    'heading_error_rad': turn.remaining})
                    if relative_translation and stopped:
                        # Stop confirmation at the current body position is
                        # not proof of the original requested distance. Native
                        # braking/settling can move the odom pose back outside
                        # the band that triggered braking. Correct only from
                        # confirmed rest, under this same goal and deadline.
                        pose = self.last_trusted_pose
                        remaining = ((loc['x'] - pose['x']) * math.cos(loc['motion_axis'])
                                     + (loc['y'] - pose['y']) * math.sin(loc['motion_axis']))
                        if abs(remaining) > arrival_tolerance:
                            if (remaining > 0 and
                                    remaining < settled_distance_error - 1e-6):
                                settled_distance_error = remaining
                                progress.reset()
                                emit_agent_event('navigation.progress', task_id=task_id,
                                    phase='arrival_distance_correction',
                                    remaining_distance_m=remaining,
                                    stop=dict(self.last_stop_diagnostics))
                                await next_control_tick()
                                continue
                            return self._finish('failed', 'distance_not_reached',
                                '停稳后实际距离仍超出容差，已停止', task_id,
                                diagnostics={**self.last_stop_diagnostics,
                                             'remaining_distance_m': remaining})
                    if stopped:
                        suffix = "停靠点" if goal[2] else f"「{name}」"
                        message = ('已完成相对转向并确认停稳' if loc.get('_turn_progress') is not None
                                   else '已完成相对移动并确认停稳' if loc.get('relative_motion')
                                   else f"已到达{suffix}")
                        return self._finish("succeeded", None, message, task_id)
                    diagnostics = dict(self.last_stop_diagnostics)
                    # Braking can carry the heading beyond its tolerance.
                    # Correct only a measured, improving angular residual from
                    # a confirmed stationary position, within the same task.
                    # An unchanged/worsening residual terminates rather than
                    # oscillating forever. Relative turns above use their
                    # cumulative residual instead of a wrapped endpoint.
                    if (not loc.get('relative_motion') and arrival_heading is not None
                            and diagnostics.get('near_goal') and diagnostics.get('still')
                            and diagnostics.get('heading_ok') is False):
                        residual = abs(_normalize_angle(
                            arrival_heading - self.last_trusted_pose['heading']))
                        if residual < settled_heading_error - 1e-6:
                            settled_heading_error = residual
                            progress.reset()  # Stable stop time is not commanded rotation time.
                            emit_agent_event('navigation.progress', task_id=task_id,
                                phase='arrival_heading_correction',
                                target_heading_rad=arrival_heading,
                                heading_error_rad=residual, stop=diagnostics)
                            await asyncio.sleep(CONTROL_INTERVAL_S)
                            continue
                    return self._finish("failed", "arrival_unconfirmed", "未能确认停稳抵达", task_id,
                                        diagnostics=diagnostics)
                if (not loc.get('relative_motion')
                        and route.distance_to_path(path, grid_obj, odom["x"], odom["y"]) > MAX_PATH_DEVIATION):
                    stop_motion('path_deviation')
                    progress.reset()
                    path = None
                    continue
                if relative_translation:
                    lx, ly = loc["x"], loc["y"]
                else:
                    lx, ly = route.lookahead(path, grid_obj, odom["x"], odom["y"], odom["heading"],
                                                   {"x": goal[0], "y": goal[1]}, front_only=not loc.get('strafe'))
                heading_error = _normalize_angle(math.atan2(ly - odom["y"], lx - odom["x"]) - odom["heading"])
                if relative_translation:
                    speed = speed_limit
                    vx, vy = {
                        'forward': (speed, 0.), 'backward': (-speed, 0.),
                        'left': (0., speed), 'right': (0., -speed),
                    }[loc['relative_direction']]
                    yaw_error = (0. if loc.get('contact_push') else
                                 _normalize_angle(loc['heading'] - odom['heading']))
                elif loc.get('strafe'):
                    c, s = math.cos(odom['heading']), math.sin(odom['heading'])
                    components = ((lx-odom['x'])*c + (ly-odom['y'])*s,
                                  -(lx-odom['x'])*s + (ly-odom['y'])*c)
                    candidate = max(range(2), key=lambda axis: abs(components[axis]))
                    # Geometry hysteresis prevents adjacent grid cells from
                    # alternating the selected axis. Each actual axis change
                    # still brakes and confirms rest through send_motion.
                    if (translation_axis is None or abs(components[candidate]) >
                            abs(components[translation_axis]) + getattr(grid_obj, 'resolution', .05)):
                        translation_axis = candidate
                    speed = min(speed_limit or WALK_SPEED, max(command_floor, dist * .8))
                    vx, vy = (math.copysign(speed, components[0]), 0.) if translation_axis == 0 else (
                        0., math.copysign(speed, components[1]))
                    yaw_error = _normalize_angle(translation_heading - odom['heading'])
                else:
                    vx = min(speed_limit or WALK_SPEED, max(command_floor, dist * 0.8))
                    vy = 0.0
                    yaw_error = heading_error
                # Turn to a useful heading, then walk without perpetual tiny
                # yaw corrections. Separate thresholds prevent chatter at a
                # path bend. Relative movement keeps its requested body axis;
                # absolute navigation faces the route, then aligns at arrival.
                turning_to_heading = abs(yaw_error) > (
                    PATH_HEADING_RELEASE if turning_to_heading else PATH_HEADING_INHIBIT)
                if turning_to_heading:
                    vx, vy = 0., 0.
                    yaw = turn_velocity(yaw_error, turn_speed, PATH_HEADING_RELEASE)
                else:
                    yaw = 0.
                body_clear = getattr(fresh_grid, "is_body_clear", None)
                if body_clear is not None and not loc.get('contact_push'):
                    if not body_clear(odom["x"], odom["y"], odom["heading"]):
                        return self._finish("blocked", "body_clearance_unavailable",
                                            "地图未确认当前机身周围可通行空间，已停止", task_id)
                    if vx == 0 and vy == 0 and yaw != 0:
                        details = self._turn_details(fresh_grid, odom, odom["heading"] + yaw_error)
                        if not details["clear"]:
                            return self._finish("blocked", "turn_clearance_unavailable",
                                                "转向扫掠空间未确认，已停止", task_id,
                                                diagnostics=details)
                    c, s = math.cos(odom["heading"]), math.sin(odom["heading"])
                    predicted_x = odom["x"] + (vx * c - vy * s) * 0.3
                    predicted_y = odom["y"] + (vx * s + vy * c) * 0.3
                    if keepout and math.hypot(predicted_x - keepout[0], predicted_y - keepout[1]) < keepout[2]:
                        return self._finish("blocked", "target_keepout_breached", "下一步会进入目标安全区", task_id)
                    if not body_clear(predicted_x, predicted_y, odom["heading"] + yaw * 0.3):
                        try:
                            blocked_cell = fresh_grid.odom_to_grid(predicted_x, predicted_y)
                            current_cell = fresh_grid.odom_to_grid(odom["x"], odom["y"])
                            previous_cells = {fresh_grid.odom_to_grid(x, y)
                                              for x, y in avoided_points}
                        except (ValueError, AttributeError):
                            blocked_cell = current_cell = None
                            previous_cells = set()
                        emit_agent_event(
                            "navigation.progress", task_id=task_id,
                            phase="blocked_step", reason="body_clearance_unavailable",
                            pose_odom_xy=[round(odom["x"], 3), round(odom["y"], 3)],
                            predicted_odom_xy=[round(predicted_x, 3), round(predicted_y, 3)],
                            predicted_heading=round(odom["heading"] + yaw * 0.3, 3),
                            command={"vx": round(vx, 3), "vy": round(vy, 3),
                                     "yaw": round(yaw, 3)},
                            goal_odom_xy=[round(goal[0], 3), round(goal[1], 3)],
                            reroute=bool(blocked_cell is not None and blocked_cell != current_cell
                                         and blocked_cell not in previous_cells),
                        )
                        if (not loc.get("relative_motion") and blocked_cell is not None and blocked_cell != current_cell
                                and blocked_cell not in previous_cells):
                            stop_motion('body_clearance_replan')
                            progress.reset()
                            avoided_points.append((predicted_x, predicted_y))
                            path = None
                            continue
                        return self._finish("blocked", "body_clearance_unavailable",
                                            "地图未确认下一步机身可通行空间，已停止", task_id)
                stalled = await send_motion(vx, vy, yaw, odom)
                if stalled:
                    return self._finish("blocked", stalled.get("reason") or "motion_not_observed",
                                        "设备约束拒绝启动移动" if stalled.get("reason") else
                                        "运动指令未产生可确认的位移，已停止", task_id,
                                        diagnostics=stalled)
                await next_control_tick()
            return self._finish(
                "failed", "navigation_timeout", "导航超时，已停止", task_id,
                diagnostics={
                    "sensor": getattr(go2, "sensor_diagnostics", None),
                    "last_command": last_command,
                    "replan_count": replan_count,
                    "displacement_m": round(math.hypot(
                        self.last_trusted_pose["x"] - start_pose["x"],
                        self.last_trusted_pose["y"] - start_pose["y"]), 3)
                        if self.last_trusted_pose and start_pose else None,
                })
        except asyncio.CancelledError:
            return self._finish("cancelled", "cancelled", "导航已取消", task_id)
        except CommandBlocked as exc:
            return self._finish('blocked', str(exc), '移动被设备状态拒绝，未继续发送移动指令',
                                task_id, diagnostics={'error_type': type(exc).__name__, 'error': str(exc)})
        except (RuntimeError, ValueError) as exc:
            logger.warning("[Go2/Nav] navigation failed: %s", exc)
            if loc and loc.get('contact_push') is not None:
                return self._finish('blocked', str(exc) or type(exc).__name__,
                                    '接触推送条件已变化，已停止', task_id)
            return self._finish("failed", "control_error", "控制连接异常，已停止", task_id)
        finally:
            try:
                owner = control_lease.snapshot() if loc and loc.get("relative_motion") else None
                from cloud.go2.navigation.scope import current_navigation_context, check_navigation_lease
                navigation_context = current_navigation_context()
                owns_navigation = True
                if navigation_context is not None:
                    try:
                        check_navigation_lease(navigation_context)
                    except ValueError:
                        owns_navigation = False
                if owns_run_lease() and owns_navigation and (not loc or not loc.get("relative_motion") or (
                        owner and owner.owner_session_id == self.owner_session_id
                        and (not loc.get('_move_control') or self._owns_move_control(loc['_move_control']))
                        and loc["session_id"] == getattr(go2, "_odom_session_id", None))):
                    self._request_stop()
            except (RuntimeError, ValueError):
                logger.warning("[Go2/Nav] stop packet could not be sent")
            if planning_task is not None:
                planning_task.cancel()
                await gather_planning_tasks(planning_task, return_exceptions=True)
            if self._task is task:
                runtime = runtime_for(go2)
                if runtime is not None:
                    runtime.commit('navigation_finished', navigation_active=False)
                self._task = None
                self.mode = NavMode.IDLE
                self.owner_session_id = None
                self.current_path = None
                self.current_grid_obj = None
            if runtime_for(go2) is not None:
                from cloud.go2.mode.free_explore import drive
                drive.resume_after_user()


    def snapshot(self):
        """Read one consistent, fresh map/pose pair without rebuilding voxels."""
        return self._snapshot()


    async def confirm_stopped(self, goal, heading=None):
        return await self._confirm_stopped(goal, heading)


    @staticmethod
    def _owns_move_control(scope):
        expected, current = scope.get('lease'), control_lease.snapshot()
        return bool(expected and current
                    and (expected.owner_session_id, expected.generation) ==
                        (current.owner_session_id, current.generation)
                    and scope['session'] == getattr(go2, '_odom_session_id', None))


    async def stop_and_confirm(self, owner_session_id=None, *, _move_control=None, lease_generation=None):
        expected = None
        if lease_generation is not None:
            expected = control_lease.snapshot()
            if (expected is None or expected.generation != lease_generation
                    or owner_session_id is not None and expected.owner_session_id != owner_session_id):
                return {'result': 'blocked', 'status': 'blocked', 'reason': 'control_owner_mismatch'}
        if owner_session_id is not None and self.owner_session_id not in {None, owner_session_id}:
            return {"result": "blocked", "status": "blocked", "reason": "control_owner_mismatch"}
        if _move_control and not self._owns_move_control(_move_control):
            return {"result": "blocked", "status": "blocked", "reason": "control_owner_mismatch"}
        self.stop(owner_session_id=None)
        pose = go2.odom
        if not getattr(go2, 'is_connected', False) or not pose:
            return {"result": "accepted", "status": "failed", "reason": "stop_unconfirmed"}
        try:
            # Cancellation confirms rest wherever braking finished. Arrival
            # separately supplies its goal and heading below; the request pose
            # is not an arrival target and may change while the robot stops.
            stopped = await self._confirm_stopped(None, None, _move_control=_move_control, _lease=expected)
            # Only the relative move that entered control may leave it. A
            # same-session command, new lease or reconnect invalidates scope.
            # Pose confirmation above does not manufacture a standing posture.
            if (stopped and _move_control and _move_control['restore']
                    and self._owns_move_control(_move_control)):
                go2.stop_velocity()
        except (RuntimeError, ValueError, KeyError) as exc:
            stopped = False
            self.last_stop_diagnostics = {"reason": "stop_command_or_pose_error",
                                          "error_type": type(exc).__name__}
        return {"result": "ok" if stopped else "accepted",
                "status": "succeeded" if stopped else "failed",
                "reason": None if stopped else "stop_unconfirmed",
                "diagnostics": self.last_stop_diagnostics.copy()}


    @staticmethod
    def _turn_details(grid, pose, heading):
        sweep = getattr(grid, 'turn_sweep_details', None)
        if callable(sweep):
            return sweep(pose['x'], pose['y'], pose['heading'], heading)
        check = getattr(grid, 'is_turn_clear', None)
        return {"clear": bool(callable(check) and check(pose['x'], pose['y'])),
                "blockers": ["turn_evidence_unavailable"]}


    def _snapshot(self):
        if not getattr(go2, "is_connected", False):
            return None, "disconnected"
        pose_age = getattr(go2, "odom_received_at", None)
        map_age = getattr(go2, "voxel_received_at", None)
        now = time.monotonic()
        if (type(pose_age) not in (int, float) or not math.isfinite(pose_age)
                or pose_age > now):
            return None, "localization_unavailable"
        if (type(map_age) not in (int, float) or not math.isfinite(map_age)
                or not 0 <= now - map_age <= MAP_STALE_S):
            logger.info("[Go2/Nav] map unavailable: %s",
                        "no_voxel_packet" if map_age is None else
                        "voxel_stale age=%.1fs" % (now - map_age))
            return None, "map_unavailable"
        pose_frame = getattr(go2, "odom_frame_id", None)
        map_frame = getattr(go2, "voxel_frame_id", None)
        if not pose_frame or not map_frame or pose_frame != map_frame or pose_frame != "odom":
            return None, "frame_mismatch"
        odom = go2.odom
        if not odom or not all(type(odom.get(k)) in (int, float) and math.isfinite(odom[k])
                               for k in ("x", "y", "heading")):
            return None, "localization_unavailable"
        try:
            grid = go2.occupancy_grid
        except (ValueError, TypeError) as exc:
            logger.info("[Go2/Nav] map unavailable: grid_build_%s", type(exc).__name__)
            return None, "map_unavailable"
        if grid is None or grid.frame_id != map_frame or not getattr(grid, "has_free_space_evidence", False):
            logger.info("[Go2/Nav] map unavailable: %s", "grid_missing" if grid is None else
                        "grid_frame_mismatch" if grid.frame_id != map_frame else
                        "no_free_space_evidence")
            return None, "map_unavailable"
        if getattr(grid, "session_id", getattr(go2, "_odom_session_id", None)) != getattr(go2, "_odom_session_id", None):
            return None, "map_mismatch"
        # Receiving a new voxel packet does not invalidate the last completed
        # map while its replacement builds. Judge that map by its own original
        # observation time, retaining the existing two-second freshness bound.
        if now - getattr(grid, "observed_at", map_age) > MAP_STALE_S:
            return None, "map_unavailable"
        return (odom, grid), None


    def _stop_identity(self):
        from cloud.space.execution import current_context
        context = current_context()
        owner = control_lease.snapshot()
        return (id(go2), id(getattr(go2, '_conn', None)),
                getattr(go2, '_odom_session_id', None), getattr(go2, '_motion_epoch', None),
                context.session_id, context.goal_revision,
                (owner.owner_session_id, owner.generation) if owner else None,
                self._stop_generation)

    @staticmethod
    def _pose_speeds(previous, pose, dt):
        if not previous or dt <= 0:
            return math.inf, math.inf
        return (math.hypot(pose['x'] - previous['x'], pose['y'] - previous['y']) / dt,
                abs(_normalize_angle(pose['heading'] - previous['heading'])) / dt)

    @staticmethod
    def _sport_speeds():
        # Pose-only adapters use timestamped odometry. A sport-capable adapter
        # must supply fresh complete velocities rather than silently downgrade.
        if not hasattr(go2, '_sport_state_observed_at') and not hasattr(go2, '_robot_state'):
            return None
        stamp = getattr(go2, '_sport_state_observed_at', None)
        sport = getattr(go2, '_robot_state', {})
        velocity, yaw = sport.get('velocity'), sport.get('yaw_speed')
        if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                or not 0 <= time.monotonic() - stamp <= STOP_EVIDENCE_FRESH_S
                or not isinstance(velocity, (list, tuple)) or len(velocity) < 2
                or not all(type(v) in (int, float) and math.isfinite(v) for v in velocity[:2])
                or type(yaw) not in (int, float) or not math.isfinite(yaw)):
            return math.inf, math.inf
        return math.hypot(*velocity[:2]), abs(yaw)

    def _usable_stop_evidence(self):
        evidence = self._stop_evidence
        if evidence is None:
            return False
        from cloud.space.execution import current_context
        from cloud.space.user_goals import get_goal_registry
        context = current_context()
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        stamp = getattr(go2, 'odom_received_at', None)
        pose = go2.odom
        runtime = runtime_for(go2)
        usable = (evidence['identity'] == self._stop_identity()
                  and getattr(go2, '_motion_epoch', None) is not None
                  and getattr(go2, 'is_connected', False)
                  and getattr(go2, 'odom_frame_id', None) == 'odom'
                  and (not context.expires_at or context.expires_at > time.time())
                  and (not context.goal_revision or get_goal_registry().is_current(context.goal_revision))
                  and not (task and task.cancelling())
                  and type(stamp) in (int, float) and math.isfinite(stamp)
                  and 0 <= time.monotonic() - stamp <= STOP_EVIDENCE_FRESH_S
                  and stamp >= evidence['stamp']
                  and pose and all(type(pose.get(k)) in (int, float) and math.isfinite(pose[k])
                                   for k in ('x', 'y', 'heading'))
                  and getattr(go2, 'pending_action', None) is None
                  and not getattr(go2, '_velocity_command_active', False)
                  and (runtime is None or (
                      runtime.data.get('body_state') == 'standing'
                      and runtime.data.get('body_confirmation') == 'observed'
                      and runtime.data.get('body_telemetry_fresh') is True)))
        if usable:
            if stamp == evidence['stamp']:
                usable = all(pose[k] == evidence['pose'][k] for k in ('x', 'y', 'heading'))
            else:
                linear, angular = self._pose_speeds(evidence['pose'], pose, stamp - evidence['stamp'])
                usable = linear <= STOP_LINEAR_SPEED_M_S and angular <= STOP_ANGULAR_SPEED_RAD_S
            sport = self._sport_speeds()
            if sport is not None:
                usable = usable and sport[0] <= STOP_LINEAR_SPEED_M_S and sport[1] <= STOP_ANGULAR_SPEED_RAD_S
        if not usable:
            self._stop_evidence = None
        return bool(usable)

    def _request_stop(self):
        if not self._usable_stop_evidence():
            go2.move_velocity(0, 0, 0)


    async def _confirm_stopped(self, goal, heading, arrival_tolerance=ARRIVAL_THRESHOLD,
                               heading_tolerance=HEADING_THRESHOLD,
                               *, _move_control=None, _turn_progress=None, _lease=None):
        owner = control_lease.snapshot()
        if ((_lease is not None and (owner is None or
                (owner.owner_session_id, owner.generation) != (_lease.owner_session_id, _lease.generation)))
                or _move_control and not self._owns_move_control(_move_control)):
            self._stop_evidence = None
            self.last_stop_diagnostics = {'reason': 'control_owner_changed', 'samples': 0}
            return False
        if self._usable_stop_evidence():
            pose = go2.odom
            near_goal = goal is None or math.hypot(pose['x'] - goal[0], pose['y'] - goal[1]) < arrival_tolerance
            heading_ok = heading is None or abs(_normalize_angle(pose['heading'] - heading)) <= heading_tolerance
            if near_goal and heading_ok:
                self.last_trusted_pose = pose.copy()
                if _turn_progress is not None:
                    _turn_progress.observe(pose['heading'], go2.odom_received_at)
                self.last_stop_diagnostics = {**self._stop_evidence['diagnostics'], 'reused': True}
                return True
        self._stop_evidence = None
        started = time.monotonic()
        self.last_stop_diagnostics = {"reason": "awaiting_fresh_pose", "samples": 0}
        go2.move_velocity(0, 0, 0)
        motion_epoch = getattr(go2, '_motion_epoch', None)
        stop_identity = self._stop_identity()
        previous_stamp = getattr(go2, "odom_received_at", None)
        previous_pose = go2.odom
        previous_sport_stamp = getattr(go2, '_sport_state_observed_at', None)
        expected_session = getattr(go2, "_odom_session_id", None)
        samples = 0
        stable_since = None
        deadline = started + STOP_CONFIRMATION_S
        # Movement starts from observed standing. Reaching an odom goal alone
        # cannot finish before the body's own feedback has settled as well.
        require_standing = runtime_for(go2) is not None and (
            goal is not None or _move_control is not None or _turn_progress is not None)

        def standing_confirmed():
            runtime = runtime_for(go2)
            return not require_standing or bool(runtime and
                runtime.data.get('body_state') == 'standing'
                and runtime.data.get('body_confirmation') == 'observed'
                and runtime.data.get('pending_action') is None)

        def diagnostic(reason, **values):
            self.last_stop_diagnostics = {"reason": reason, "samples": samples,
                "elapsed_s": round(time.monotonic() - started, 3), **values}

        while time.monotonic() < deadline and (samples < 3 or not standing_confirmed()):
            await asyncio.sleep(0.1)
            if _lease is not None:
                owner = control_lease.snapshot()
                if (owner is None or (owner.owner_session_id, owner.generation) !=
                        (_lease.owner_session_id, _lease.generation)):
                    diagnostic('control_owner_changed')
                    return False
            if _move_control and (not self._owns_move_control(_move_control)
                    or motion_epoch != getattr(go2, '_motion_epoch', None)):
                diagnostic('control_owner_changed')
                return False
            stamp = getattr(go2, "odom_received_at", None)
            if not getattr(go2, "is_connected", False):
                diagnostic("disconnected")
                return False
            if getattr(go2, "_odom_session_id", None) != expected_session:
                diagnostic("map_session_changed")
                return False
            if getattr(go2, "odom_frame_id", None) != "odom":
                diagnostic("odom_frame_mismatch")
                return False
            if self._stop_identity() != stop_identity:
                diagnostic('motion_or_control_changed')
                return False
            age = None if stamp is None else time.monotonic() - stamp
            if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                    or not 0 <= age <= STOP_EVIDENCE_FRESH_S):
                # Zero velocity is already sent. A receiver scheduling gap may
                # recover within the original stop window, but earns no proof.
                samples = 0
                stable_since = None
                unchanged = stamp == previous_stamp
                previous_stamp, previous_pose = stamp, None
                diagnostic('awaiting_new_pose' if unchanged else 'localization_unavailable', pose_age_s=age)
                continue
            if previous_stamp is not None and stamp <= previous_stamp:
                diagnostic("awaiting_new_pose", pose_age_s=age)
                continue
            pose = go2.odom
            if (not pose or not all(type(pose.get(key)) in (int, float)
                                    and math.isfinite(pose[key]) for key in ("x", "y", "heading"))):
                diagnostic("invalid_pose")
                return False
            self.last_trusted_pose = pose.copy()
            if _turn_progress is not None:
                _turn_progress.observe(pose['heading'], stamp)
            if not previous_pose:
                previous_stamp, previous_pose = stamp, pose
                diagnostic("awaiting_stable_pose")
                continue
            near_goal = goal is None or math.hypot(pose["x"] - goal[0], pose["y"] - goal[1]) < arrival_tolerance
            heading_ok = (heading is None or
                          abs(_normalize_angle(pose["heading"] - heading)) <= heading_tolerance)
            dt = stamp - previous_stamp if previous_stamp is not None else 0.
            linear_speed, angular_speed = self._pose_speeds(previous_pose, pose, dt)
            sport = self._sport_speeds()
            if sport is not None:
                linear_speed, angular_speed = sport
                sport_stamp = getattr(go2, '_sport_state_observed_at', None)
                if (math.isfinite(linear_speed) and math.isfinite(angular_speed)
                        and previous_sport_stamp is not None and sport_stamp <= previous_sport_stamp):
                    diagnostic('awaiting_new_velocity', pose_age_s=age)
                    previous_stamp, previous_pose = stamp, pose
                    continue
                observation_stamp = sport_stamp
                previous_sport_stamp = sport_stamp
            else:
                observation_stamp = stamp
            still = linear_speed <= STOP_LINEAR_SPEED_M_S and angular_speed <= STOP_ANGULAR_SPEED_RAD_S
            if _turn_progress is not None:
                # A small angle between samples is not a stationary angular
                # velocity: .03 rad per .1 s still means .3 rad/s. Use the
                # observed rate before allowing a reverse correction, with
                # the same angular motion boundary as body telemetry.
                still = still and abs(_turn_progress.angular_velocity) <= STOP_ANGULAR_SPEED_RAD_S
            stable_since = (observation_stamp if stable_since is None else stable_since) if (
                near_goal and heading_ok and still) else None
            samples = min(3, samples + 1) if stable_since is not None else 0
            if samples == 3 and observation_stamp - stable_since < STOP_SETTLE_S - 1e-9:
                samples = 2
            diagnostic(("confirmed" if standing_confirmed() else "standing_unconfirmed")
                       if samples == 3 else "awaiting_stable_pose",
                       near_goal=near_goal, heading_ok=heading_ok, still=still,
                       linear_velocity_m_s=linear_speed if math.isfinite(linear_speed) else None,
                       angular_velocity_rad_s=angular_speed if math.isfinite(angular_speed) else None,
                       velocity_source='sport' if sport is not None else 'odometry')
            previous_stamp, previous_pose = stamp, pose
        confirmed = samples == 3 and standing_confirmed()
        if confirmed:
            self._stop_evidence = {'identity': stop_identity, 'connection': getattr(go2, '_conn', None),
                                   'stamp': previous_stamp, 'pose': self.last_trusted_pose.copy(),
                                   'diagnostics': self.last_stop_diagnostics.copy()}
        if not confirmed:
            logger.warning("[Go2/Nav] stop confirmation unavailable: %s", self.last_stop_diagnostics)
        return confirmed


    def _finish(self, status: str, reason: str | None, message: str, task_id: str | None,
                diagnostics: dict | None = None) -> dict:
        runtime = runtime_for(go2)
        token = self._life_tokens.pop(task_id, None)
        if runtime is not None and token:
            runtime.finish_life(token)
        result = {"task_id": task_id, "status": status, "reason": reason, "message": message,
                  "last_trusted_pose": self.last_trusted_pose, "actual_goal": self.actual_goal}
        if diagnostics is not None:
            result["diagnostics"] = diagnostics
        if self.task_id == task_id:
            self.status, self.reason, self.message = status, reason, message
        if task_id in self.task_records:
            self.task_records[task_id] = result.copy()
        from cloud.go2.navigation.scope import record_navigation_receipt
        record_navigation_receipt(result)
        return result


    def stop(self, owner_session_id: str | None = None) -> bool:
        if owner_session_id is not None and self.owner_session_id != owner_session_id:
            return False
        if self._task and not self._task.done():
            self._stop_evidence = None
            self._stop_generation += 1
            if not self._task.cancelling():
                self._task.cancel()
            self.status, self.reason, self.message = "cancelled", "cancelled", "导航已取消"
            if self.task_id in self.task_records:
                self.task_records[self.task_id].update(status="cancelled", reason="cancelled", message="导航已取消")
        runtime = runtime_for(go2)
        token = self._life_tokens.pop(self.task_id, None)
        if runtime is not None and token:
            runtime.finish_life(token)
        self.mode = NavMode.IDLE
        self.target = None
        self.patrol_stops = []
        self.owner_session_id = None
        try:
            self._request_stop()
        except (RuntimeError, ValueError):
            pass
        return True


def _normalize_angle(angle: float) -> float:
    """将角度归一化到 [-π, π] 范围。"""
    return math.atan2(math.sin(angle), math.cos(angle))


motion_controller = MotionController()
