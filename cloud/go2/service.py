"""Go2 behavior and mode side effects, shared by HTTP and model tools.

The connection runtime owns mode and behavior facts. This module wires vision,
navigation and user handoff; it does not infer physical completion.
"""
import asyncio
import logging
import time
from contextlib import nullcontext
from dataclasses import replace

from cloud.go2.state import runtime_for
from cloud.go2.connection import go2
from cloud.go2.mode.free_explore import drive
from cloud.go2.perception.vision import vision_loop
from cloud.go2.perception.mediapipe_motion import motion_detector
from cloud.go2.perception.identity import IdentityEvent, identity_skill
from cloud.agents.go2.memory.episode import EventType, episode_memory
from cloud.go2.control import control_lease
from cloud.space.execution import ExecutionContext, SYSTEM_CONTEXT, current_context, use_context
from cloud.go2.card import _publish_go2_card
from cloud.go2.training_events import person_teachings

_active_rule_cb = None
_active_drive_cb = None
_active_identity_cb = None
_active_camera_cb = None
_active_motion_cb = None
_activity_mode_owner: str | None = None
_training_behaviors: dict[str, dict] = {}


def finite_training_result(action, params, result):
    """Keep a finite task's completion proof before Graph acceptance mapping."""
    from cloud.go2.tools.registry import navigation_complete
    status = result.get('result')
    stop = result.get('stop')
    if status == 'accepted' or isinstance(stop, dict) and stop.get('result') != 'ok':
        return {**result, 'result': 'unknown', 'device_result': status,
                'error': result.get('error') or result.get('reason') or 'task_completion_unconfirmed'}
    if status != 'ok':
        return result
    if action == 'MOVE':
        complete = (result.get('confirmation') == 'odometry_and_stop'
                    and isinstance(stop, dict) and stop.get('result') == 'ok')
    elif action == 'NAVIGATE':
        complete = navigation_complete(result, params)
    else:
        complete = True
    return {**result, 'confirmation_scope': 'completion'} if complete else {
        **result, 'result': 'blocked', 'device_result': status, 'error': 'task_completion_unconfirmed'}


def interrupt_training_behavior(context: ExecutionContext) -> None:
    """A new authorized user command ends pending taught transitions."""
    if context.training_run_id:
        return
    if context.origin_kind == 'user_delegated':
        from cloud.agents.common.training.graph_runtime import cancel_active_behavior
        cancel_active_behavior('go2', space_id=context.space_id)
    for entry in tuple(_training_behaviors.values()):
        if context.actor != 'admin' and entry['session_id'] != context.session_id:
            continue
        entry['interrupted'] = True
        task = entry['task']
        if task is not asyncio.current_task() and not task.done():
            task.cancel()


def training_behavior_busy(context: ExecutionContext) -> bool:
    return any(key != (context.training_graph_run_id or context.training_run_id) and not entry['task'].done()
               for key, entry in _training_behaviors.items())


def note_training_lease(context: ExecutionContext, lease) -> None:
    entry = _training_behaviors.get(context.training_graph_run_id or context.training_run_id)
    if (entry is not None and not entry['interrupted']
            and entry['session_id'] == context.session_id):
        entry['lease_generation'] = lease.generation


async def run_training_behavior(prepared: dict, context: ExecutionContext, *,
                                run_id: str, availability=None) -> dict:
    """Execute a confirmed Go2 behavior through the original state boundaries."""
    from cloud.agents.common.training.workflow import run_training_workflow
    from cloud.agents.common.training.events import training_event_scope
    from cloud.go2.actions import SPORT_COMMANDS
    from cloud.go2.tools.executor import execute_tool
    from cloud.go2.tools.registry import CARD_SKILLS
    from cloud.go2.control import session_tasks

    if prepared['unit_id'] != 'go2':
        return {'result': 'rejected', 'error': 'training_target_mismatch'}
    existing = _training_behaviors.get(run_id)
    if existing is not None and existing['task'] is not asyncio.current_task() and not existing['task'].done():
        return {'result': 'accepted', 'error': 'training_already_running', 'training_run_id': run_id}
    if training_behavior_busy(replace(context, training_run_id=run_id)):
        return {'result': 'blocked', 'error': 'training_behavior_busy'}
    task = asyncio.current_task()
    entry = {'session_id': context.session_id, 'task': task, 'interrupted': False,
             'epoch': go2.state_snapshot().get('epoch'), 'lease_generation': None}
    _training_behaviors[run_id] = entry
    session_tasks.track(context.session_id, task)
    own_life = None
    last_result = {'result': 'unknown'}
    last_step = None
    completed_steps = 0
    step_inflight = False
    lifecycle_event = prepared.get('trigger_event') or context.trigger_event

    def publish_step(resolved, trusted, *, result=None, phase=None):
        from cloud.api.intents import publish_agent_event
        from cloud.agents.common.progress_facts import training_step_facts
        autonomous = trusted.origin_kind == 'agent_autonomous'
        action = resolved['action']
        tool = ('go2_sport' if action in SPORT_COMMANDS else next(
            (spec.get('tool_name') for spec in CARD_SKILLS.values()
             if (spec.get('invoke') or {}).get('action') == action), action))
        arguments = ({'cmd': action, **resolved['params']} if action in SPORT_COMMANDS
                     else resolved['params'])
        try:
            from cloud.agents.common.training.graph_definition import execution_record
            record = execution_record(prepared, trusted)
            facts = training_step_facts(record, resolved, run_id=trusted.training_run_id or run_id,
                phase=phase or ('result' if result is not None else 'call'),
                result=result, observation=trusted.training_graph_event or prepared.get('observation'),
                observation_id=((trusted.training_graph_event or {}).get('id')
                                or trusted.trigger_observation_id or (trusted.trigger_event or {}).get('id')))
            if phase == 'observation' and not facts.get('observation_event_id'):
                return
            publish_agent_event('agent_progress', agent_id='go2',
                session_id='' if autonomous else trusted.session_id,
                scope='space' if autonomous else 'session', space_id=trusted.space_id,
                source='autonomous' if autonomous else 'training',
                **facts, device_epoch=entry['epoch'], goal_revision=trusted.goal_revision,
                response_policy_id=trusted.response_policy_id,
                response_policy_revision=trusted.response_policy_revision,
                tool=tool, arguments=arguments, activity_id=(trusted.session_id if autonomous
                    and trusted.session_id.startswith('act_') else None))
        except Exception:
            logging.warning('Go2 training progress unavailable', exc_info=True)

    async def before_step(resolved, trusted):
        nonlocal own_life, last_step, step_inflight
        last_step = resolved
        current = go2.state_snapshot()
        if (entry['interrupted'] or not go2.is_connected
                or current.get('epoch') != entry['epoch']):
            return {'result': 'cancelled', 'error': 'training_interrupted'}
        lease = control_lease.snapshot()
        if ((lease is not None and lease.owner_session_id != trusted.session_id)
                or entry['lease_generation'] is not None and
                (lease is None or lease.generation != entry['lease_generation'])):
            return {'result': 'cancelled', 'error': 'control_lease_transferred'}
        if (current.get('control_mode') == 'remote' or current.get('pending_action')
                or current.get('navigation_active') or current.get('velocity_requested')):
            return {'result': 'blocked', 'error': 'device_busy'}
        from cloud.go2.dispatch_guard import validate_semantic_dispatch
        try:
            validate_semantic_dispatch(resolved['action'], current, trusted, resolved['params'])
        except ValueError as exc:
            return {'result': 'blocked', 'error': str(exc)}
        waking = resolved['action'] == 'LIFE' and resolved['params'].get('action') == 'wake'
        if current.get('life_state') in {None, 'rest'} and not waking:
            return {'result': 'blocked', 'error': 'device_resting'}
        if availability is not None and not availability(trusted):
            reason = prepared.get('availability_reason')
            return {'result': 'blocked', 'error': reason(trusted) if callable(reason)
                    else 'autonomy_unavailable'}
        if resolved['action'] == 'LIFE' and resolved['params'].get('action') == 'request_rest' and own_life:
            with use_context(trusted), training_event_scope(lifecycle_event):
                go2.runtime.finish_life(own_life)
            own_life = None
        if resolved['step_index'] == 0:
            publish_step(resolved, trusted, phase='observation')
        if not resolved.get('skip'):
            publish_step(resolved, trusted)
            step_inflight = True
        return None

    async def refresh_observation(trusted):
        refresh = prepared.get('refresh_observation')
        if not callable(refresh):
            return None
        if (entry['interrupted'] or not go2.is_connected
                or go2.state_snapshot().get('epoch') != entry['epoch']):
            return {'result': 'cancelled', 'error': 'training_interrupted'}
        observation = await refresh(trusted)
        if not isinstance(observation, dict):
            return {'result': 'blocked', 'error': 'training_observation_unavailable'}
        prepared['observation'] = {**(prepared.get('observation') or {}), **observation}
        return None

    async def execute(action, params, trusted, request_id):
        if action in SPORT_COMMANDS:
            name, arguments = 'go2_sport', {'cmd': action, **params}
        else:
            name = next((spec['tool_name'] for spec in CARD_SKILLS.values()
                         if spec.get('tool_name') and (spec.get('invoke') or {}).get('action') == action), '')
            arguments = params
        if not name:
            return {'result': 'rejected', 'error': 'training_action_unavailable'}
        result = await execute_tool(name, arguments, context=trusted, request_id=request_id)
        if any(spec.get('composable') and (spec.get('invoke') or {}).get('action') == action
               for spec in CARD_SKILLS.values()):
            return finite_training_result(action, params, result)
        return result

    async def after_step(resolved, trusted, result):
        nonlocal own_life, completed_steps, step_inflight, lifecycle_event
        lifecycle_event = trusted.training_graph_event or trusted.trigger_event or lifecycle_event
        step_inflight = False
        if result.get('result') == 'ok':
            completed_steps = resolved['step_index'] + 1
        publish_step(resolved, trusted, result=result)
        runtime = runtime_for(go2)
        if (result.get('result') == 'ok' and runtime is not None
                and resolved['step_index'] + 1 < len(prepared['steps'])
                and not runtime.active_reason() and runtime.life_task_available):
            own_life = runtime.begin_life('play', trusted.session_id, run_id)

    def observe(receipt):
        from cloud.go2.tasks import read_command_result
        return read_command_result(context, receipt['request_id'], robot=go2)

    async def heartbeat():
        while True:
            await asyncio.sleep(min(5.0, control_lease.ttl_s / 3))
            lease = control_lease.snapshot()
            if (not entry['interrupted'] and lease is not None
                    and lease.owner_session_id == context.session_id
                    and lease.generation == entry['lease_generation']):
                control_lease.heartbeat_session(context.session_id,
                                                generation=entry['lease_generation'])

    renewal = asyncio.create_task(heartbeat(), name='go2-teaching-lease')
    try:
        from cloud.go2.space_context import prompt_space_context
        scope = nullcontext()
        observation_receipt = prepared.get('response_observation_receipt')
        if observation_receipt is not None:
            from cloud.go2.dispatch_guard import semantic_observation_scope
            from cloud.agents.go2.workflows.response_observation import response_observation_current
            occurrence = context.trigger_event or {}

            def observation_current(trusted, snapshot):
                return (isinstance(observation_receipt, dict)
                    and observation_receipt.get('training_graph_run_id') == run_id
                    and observation_receipt.get('session_id') == trusted.session_id
                    and observation_receipt.get('goal_revision') == trusted.goal_revision
                    and observation_receipt.get('event_id') == occurrence.get('event_id')
                    and response_observation_current(observation_receipt, occurrence, snapshot))

            scope = semantic_observation_scope(run_id, observation_current)
        with scope:
            last_result = await run_training_workflow(
                prepared, context, run_id=run_id, snapshot=go2.state_snapshot,
                execute=execute, before_step=before_step, after_step=after_step, observe=observe,
                refresh_observation=refresh_observation, decision_space=prompt_space_context)
        return last_result
    except asyncio.CancelledError:
        last_result = {'result': 'unknown' if step_inflight else 'cancelled',
                       'error': 'training_interrupted', 'step_count': completed_steps}
        raise
    except Exception:
        last_result = {'result': 'unknown' if step_inflight else 'error',
                       'error': 'training_execution_failed', 'step_count': completed_steps}
        raise
    finally:
        if not last_result.get('replayed'):
            is_graph = bool(prepared['record']['definition'].get('graph'))
            index = (last_step['step_index'] if is_graph and last_step else
                     max(0, min(last_result.get('step_index', completed_steps), len(prepared['steps']) - 1)))
            resolved = last_step if last_step and last_step['step_index'] == index else {
                'step_index': index, 'transition_id': None, 'action': '', 'params': {}}
            terminal = {**last_result, 'training_run_finished': not last_result.get('behavior_graph_waiting', False),
                        'step_index': index, 'total_steps': last_result.get('total_steps', len(prepared['steps'])),
                        'step_count': last_result.get('step_count', completed_steps)}
            # Completion of a skipped goal is an observation, never a dispatch.
            if resolved.get('skip'):
                terminal['skipped'] = True
            publish_step(resolved, replace(context, training_run_id=run_id,
                                          training_step_index=index,
                                          training_graph_run_id=run_id if is_graph else None,
                                          training_graph_event=prepared.get('graph_resume_event') or context.training_graph_event),
                         phase='finish', result=terminal)
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)
        if own_life is not None:
            with use_context(context), training_event_scope(lifecycle_event):
                go2.runtime.finish_life(own_life)
        if _training_behaviors.get(run_id) is entry:
            _training_behaviors.pop(run_id, None)
        if last_result.get('result') not in {'accepted', 'executing', 'timeout', 'unknown'}:
            if entry['lease_generation'] is not None:
                control_lease.release(context.session_id, generation=entry['lease_generation'])
        elif entry['lease_generation'] is not None:
            lease = control_lease.snapshot()
            if lease is not None and lease.generation == entry['lease_generation']:
                control_lease.hold_for_handoff(lease)
        from cloud.agents.common.training.execution_events import reconcile_execution_result
        from cloud.agents.common.runner import invoke_blocking
        await invoke_blocking(reconcile_execution_result, prepared, context, run_id, last_result,
                             physical_idle=not step_inflight)


def get_autonomy_mode() -> str:
    runtime = runtime_for(go2)
    return runtime.data['autonomy_mode'] if runtime is not None else 'manual'


def clear_activity_mode_owner() -> None:
    global _activity_mode_owner
    _activity_mode_owner = None


def get_activity_mode_owner() -> str | None:
    return _activity_mode_owner


async def set_activity_mode(mode: str, activity_id: str) -> dict:
    """Switch Go2 autonomy for a server-validated space activity.

    This in-process path never accepts a model-supplied actor. Ownership is
    checked again on release so a later direct user choice is not overwritten.
    """
    global _activity_mode_owner
    if not activity_id.startswith("act_") or mode not in {"manual", "free_explore"}:
        raise ValueError("invalid activity mode request")
    if mode == "manual":
        if _activity_mode_owner != activity_id:
            return {"ok": False, "mode": get_autonomy_mode(), "reason": "not_activity_owned"}
        context = ExecutionContext(activity_id, 'agent', False, origin_kind='agent_autonomous')
        stopped = await _settle_owned_motion(context, owner=activity_id)
        if _activity_mode_owner == activity_id:
            _activity_mode_owner = None
            _configure_vision_consumers('manual')
        from cloud.peers.gateway import cancel_pending
        cancel_pending(initiator_unit_id='go2', origin_kind='agent_autonomous', reason='activity_ended')
        return {'ok': True, 'mode': get_autonomy_mode(),
                'physical_stop': stopped.get('physical_stop', 'unknown'),
                **({'reason': stopped['reason']} if stopped.get('reason') else {})}
    if not go2.is_connected:
        return {"ok": False, "mode": get_autonomy_mode(), "reason": "offline"}
    if get_autonomy_mode() != "manual" and _activity_mode_owner != activity_id:
        return {"ok": False, "mode": get_autonomy_mode(), "reason": "mode_owned_elsewhere"}
    lease = control_lease.snapshot()
    if lease is not None and lease.owner_session_id != activity_id:
        return {"ok": False, "mode": get_autonomy_mode(), "reason": "motion_busy"}
    if lease is not None and not control_lease.allows(activity_id, lease.generation):
        return {"ok": False, "mode": get_autonomy_mode(), "reason": "stop_unconfirmed"}
    if _activity_mode_owner == activity_id and get_autonomy_mode() == mode:
        return {"ok": True, "mode": mode, "owner": activity_id}
    activity_context = ExecutionContext(activity_id, "agent", False,
                                        "main", "agent_autonomous", 0)
    from cloud.space.activity import get_activity_store
    activity = get_activity_store().current()
    if (not activity or activity.get("activity_id") != activity_id
            or activity.get("status") not in {"starting", "active", "partial"}):
        return {"ok": False, "mode": get_autonomy_mode(), "reason": "activity_not_current"}
    activity_request = {"activity_id": activity_id,
                        "source_event_id": activity.get("source_event_id"),
                        "content": activity.get("context") or activity.get("text") or ""}
    _activity_mode_owner = activity_id
    try:
        _configure_vision_consumers(mode, owner_session_id=activity_id, context=activity_context,
                                    activity_request=activity_request)
    except Exception:
        _activity_mode_owner = None
        try:
            _configure_vision_consumers("manual")
        except Exception:
            logging.exception("[Go2/Activity] failed to roll back autonomous consumers")
        raise
    return {"ok": get_autonomy_mode() == mode, "mode": get_autonomy_mode(), "owner": activity_id}

# Demand-driven identity vision is global device activity, not an administrator
# request. It must inherit a non-persistent context. Explicit admin-triggered
# recognition still uses that request's trusted context and may be remembered.
_IDENTITY_VISION_CONTEXT = ExecutionContext(
    "go2-identity-vision", "agent", False, origin_kind="agent_autonomous",
)


def _on_identity_event(event: IdentityEvent) -> None:
    person_teachings.on_identity_event(event)
    current = event.current
    previous = event.previous
    execution = current_context()
    # Fail closed for process-global callbacks. SYSTEM_CONTEXT is a convenient
    # default for trusted maintenance code, but it is not proof that an admin
    # request caused this visual event.
    may_record_episode = (
        execution.actor == "admin"
        and execution.persist
        and execution.session_id != SYSTEM_CONTEXT.session_id
    )
    identity_changed = (
        current.status == "recognized"
        and (previous.status != "recognized" or previous.person_id != current.person_id)
    )
    identity_absent = (previous.status == "recognized" and current.status == "idle"
                       and current.error_code == "face_absent")
    if identity_changed and may_record_episode:
        episode_memory.add(
            EventType.IDENTITY_CHANGE,
            f"识别到{current.name}（{current.role}，置信分 {current.score:.1f}）",
        )
    elif identity_absent and may_record_episode:
        episode_memory.add(EventType.IDENTITY_CHANGE, f"画面中已未再检测到{previous.name}的人脸")

    if identity_changed and current.role == "owner":
        from cloud.space.activity import get_activity_store
        activity = get_activity_store().current()
        if (activity and (activity.get("devices") or {}).get("go2", {}).get("status") == "joined"):
            get_activity_store().record_event(
                activity["activity_id"], "person_identified", unit_id="go2",
                text=f"已确认看到主人{current.name}", source="identity_recognition",
                confidence=current.score)


async def _on_identity_vision_frame(frame) -> None:
    """Extend person observations only when enabled teachings need identity.

    Disk/configuration and catalog work must stay off the WebRTC/control loop,
    including the checks made before and after a provider request. The existing
    person/face lane awaits this callback; other perception lanes run independently.
    """
    generation = vision_loop._generation
    with use_context(_IDENTITY_VISION_CONTEXT):
        try:
            demand = await asyncio.to_thread(person_teachings.identity_demand)
        except Exception:
            logging.exception('[Go2/Vision] failed to read identity observation demand')
            demand = ()
        if generation != vision_loop._generation:
            return
        revision = frame.get('goal_revision')
        if type(revision) is int:
            from cloud.space.user_goals import get_goal_registry
            if not get_goal_registry().is_current(revision):
                return

        async def demand_is_current():
            return await asyncio.to_thread(person_teachings.identity_demand) == demand

        identity_skill.on_vision_frame(frame, demand=demand, demand_is_current=demand_is_current)


identity_skill.add_callback(_on_identity_event)


async def _initialize_identity_vision() -> None:
    """连接后先验证人员库，再决定是否启动身份视觉消费者。"""
    await identity_skill.check_provider()
    _publish_go2_card()
    _configure_vision_consumers(get_autonomy_mode())


async def initialize_motion_vision() -> None:
    """Load local perception models off the shared network/motion event loop."""
    from cloud.agents.common.runner import invoke_blocking
    try:
        await invoke_blocking(motion_detector.prepare)
    except Exception:
        logging.exception('[Go2/Vision] local motion models failed to initialize')
    _publish_go2_card()


async def close_motion_vision() -> None:
    """Revoke sampled results before releasing serialized model resources."""
    from cloud.agents.common.runner import invoke_blocking
    vision_loop.stop()
    await vision_loop.wait_idle()
    await invoke_blocking(motion_detector.close)


def _configure_vision_consumers(mode: str, owner_session_id: str = "system", context: ExecutionContext | None = None,
                                *, activity_request: dict | None = None) -> None:
    """教学与身份独立于巡游模式，只有 Drive 消费者跟随自由探索。"""
    global _active_rule_cb, _active_drive_cb, _active_identity_cb, _active_camera_cb, _active_motion_cb
    drive.stop()
    runtime = runtime_for(go2)
    if runtime is not None:
        runtime.commit('autonomy_config', autonomy_mode=mode)
    for callback in (_active_rule_cb, _active_drive_cb, _active_identity_cb):
        if callback is not None:
            vision_loop.remove_callback(callback)
    _active_rule_cb = _active_drive_cb = _active_identity_cb = None
    if _active_camera_cb is not None:
        vision_loop.remove_camera_callback(_active_camera_cb)
    _active_camera_cb = None
    if _active_motion_cb is not None:
        vision_loop.remove_motion_callback(_active_motion_cb)
    _active_motion_cb = None
    person_teachings.configure(connected=go2.is_connected, owner_session_id=owner_session_id)

    if not go2.is_connected:
        vision_loop.stop()
        identity_skill.clear_transient()
        return
    _active_rule_cb = person_teachings.on_vision_frame
    vision_loop.add_callback(_active_rule_cb)
    _active_camera_cb = person_teachings.on_camera_frame
    vision_loop.add_camera_callback(_active_camera_cb)
    _active_motion_cb = person_teachings.on_motion_frame
    vision_loop.add_motion_callback(_active_motion_cb)
    if identity_skill.enabled:
        _active_identity_cb = _on_identity_vision_frame
        vision_loop.add_callback(_active_identity_cb)
    if mode == "free_explore" and (runtime is None or not runtime.active_reason()):
        _active_drive_cb = drive.on_vision_frame
        vision_loop.add_callback(_active_drive_cb)
        drive.start(owner_session_id=owner_session_id, context=context,
                    activity_request=activity_request)

    if any((_active_identity_cb, _active_rule_cb, _active_drive_cb)):
        vision_loop.start(go2.capture_perception_sample)
    else:
        vision_loop.stop()


_motion_handoff_lock = asyncio.Lock()
_prepared_goal_revision = 0


def _goal_current(context: ExecutionContext) -> bool:
    from cloud.space.user_goals import get_goal_registry
    return get_goal_registry().is_current(context.goal_revision)


async def _settle_owned_motion(context: ExecutionContext, *, owner: str | None = None,
                               supersede: bool = False, manual_control: bool = False) -> dict:
    """Drain old cleanup before releasing the exact lease that was stopped."""
    from cloud.go2.control import session_tasks
    from cloud.go2.navigation.navigator import navigator
    global _prepared_goal_revision
    async with _motion_handoff_lock:
        if not _goal_current(context):
            return {'result': 'cancelled', 'physical_stop': 'unknown', 'reason': 'user_goal_superseded'}
        if supersede and _prepared_goal_revision == context.goal_revision:
            return {'result': 'ok', 'physical_stop': 'not_required'}
        lease = control_lease.snapshot()
        if owner and lease and lease.owner_session_id != owner:
            return {'result': 'ok', 'physical_stop': 'unknown', 'reason': 'control_lease_transferred'}
        runtime = runtime_for(go2)
        prior_owner = (lease.owner_session_id if lease else owner
                       or getattr(navigator, 'owner_session_id', None)
                       or getattr(drive, 'owner_session_id', None)
                       or (runtime.data.get('life_owner') if runtime is not None else None))
        if (not supersede and prior_owner not in (None, context.session_id)
                and context.actor != 'admin'):
            raise ValueError('exploration_owned_by_another_session')
        current_task = asyncio.current_task()
        owners = {prior_owner} if prior_owner else set()
        if supersede:
            owners.update(value for value in (getattr(drive, 'owner_session_id', None),
                          getattr(navigator, 'owner_session_id', None),
                          runtime.data.get('life_owner') if runtime is not None else None) if value)
        # A child tool runs beneath its session's current Graph task. Only a
        # newly admitted goal may cancel that parent; an in-goal preflight must
        # drain navigation/drive cleanup without cancelling its own caller.
        tasks = ({task for previous in owners for task in session_tasks.owned(previous)}
                 if supersede else set())
        for controller in (drive, navigator):
            task = getattr(controller, '_task', None)
            if (getattr(controller, 'owner_session_id', None) in owners
                    and isinstance(task, asyncio.Task) and task is not current_task and not task.done()):
                tasks.add(task)
        if (not supersede and owner is None and not tasks
                and not (runtime and (runtime.exploration_enabled or runtime.data.get('life_state') == 'explore'))):
            return {'result': 'ok', 'physical_stop': 'not_required'}
        moving = (getattr(go2, 'body_state', None) == 'moving'
                  or getattr(go2, '_velocity_command_active', False)
                  or getattr(go2, '_manual_velocity_handle', None) is not None
                  or bool(getattr(go2, 'pending_action', None))
                  or bool(runtime and runtime.data.get('control_mode') == 'remote'))
        if not lease and not tasks and not moving and not getattr(drive, 'owner_session_id', None):
            if supersede:
                if runtime is not None:
                    runtime.set_exploration(False)
                    runtime.commit('user_goal_intervention', autonomy_mode='manual')
                _prepared_goal_revision = context.goal_revision
            return {'result': 'ok', 'physical_stop': 'not_required'}
        if lease is None:
            lease = control_lease.acquire(context)
        if not control_lease.hold_for_handoff(lease):
            return {'result': 'blocked', 'physical_stop': 'unknown', 'reason': 'control_owner_changed'}
        def owns_scope():
            current = control_lease.snapshot()
            return bool(current and (current.owner_session_id, current.generation) ==
                        (lease.owner_session_id, lease.generation) and _goal_current(context))
        drive._user_handoff_in_progress = True
        try:
            if go2.is_connected:
                try:
                    if manual_control:
                        go2.move_velocity(0, 0, 0)
                    else:
                        go2.stop_velocity()
                except (ValueError, RuntimeError):
                    pass  # Cleanup and subsequent fresh proof still decide handoff.
            interrupt_training_behavior(context)
            person_teachings.interrupt()
            for previous in owners:
                drive.stop(owner_session_id=previous)
                navigator.stop(owner_session_id=previous)
                if supersede:
                    session_tasks.cancel(previous)
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
            if supersede and runtime is not None:
                runtime.commit('user_goal_intervention', autonomy_mode='manual',
                               exploration_enabled=False, exploration_owner=None)
            if tasks:
                _, pending = await asyncio.wait(tasks, timeout=2.0)
                if pending:
                    return {'result': 'blocked', 'physical_stop': 'unknown', 'reason': 'motion_cleanup_unconfirmed'}
            if not owns_scope():
                return {'result': 'cancelled', 'physical_stop': 'unknown', 'reason': 'user_goal_superseded'}
            if not go2.is_connected:
                return {'result': 'blocked', 'physical_stop': 'unknown', 'reason': 'disconnected'}
            try:
                stopped = await go2.stop_and_confirm_motion(
                    can_continue=owns_scope, preserve_remote_control=manual_control)
            except (ValueError, RuntimeError) as exc:
                logging.warning('[Go2/Handoff] stop failed: %s', type(exc).__name__)
                return {'result': 'blocked', 'physical_stop': 'unknown', 'reason': 'stop_unconfirmed'}
            if stopped.get('physical_stop') != 'confirmed' or not owns_scope():
                return {**stopped, 'result': 'blocked', 'physical_stop': 'unknown'}
            if not control_lease.release(lease.owner_session_id, generation=lease.generation,
                                         stop_confirmed=True):
                return {'result': 'blocked', 'physical_stop': 'unknown', 'reason': 'control_owner_changed'}
            if supersede:
                _prepared_goal_revision = context.goal_revision
            return stopped
        finally:
            drive._user_handoff_in_progress = False


async def prepare_user_goal(context: ExecutionContext, *, manual_control: bool = False) -> dict:
    """A new API-issued goal may stop previous control across user sessions."""
    if context.origin_kind != 'user_delegated' or context.goal_revision <= 0:
        raise ValueError('trusted_user_goal_required')
    return await _settle_owned_motion(context, supersede=True, manual_control=manual_control)


async def prepare_user_interaction(context: ExecutionContext):
    """Within a goal, keep the same owner and real-stop handoff contract."""
    result = await _settle_owned_motion(context)
    if result.get('result') != 'ok':
        raise ValueError(result.get('reason') or 'stop_unconfirmed')


async def perform_life_control(action: str, context: ExecutionContext, *, request_id: str | None = None):
    """Life buttons and tools use the same confirmed teaching boundary."""
    from cloud.agents.common.effects import FileEffectLedger, current_effect, use_effect
    from cloud.go2.tasks import command_identity
    from cloud.go2.tools.executor import _training_preflight, _training_result, validate_execution_context
    import uuid
    validate_execution_context(context)
    effect = current_effect()
    own = effect is None
    if own:
        identity = command_identity(context, request_id or 'life_' + uuid.uuid4().hex)
        ledger = FileEffectLedger()
        reservation = ledger.reserve(*identity, 'LIFE', {'action': action})
        if reservation['reservation'] == 'existing':
            return {**(reservation.get('result') or {'result': 'accepted', 'error': 'command_result_unconfirmed'}),
                    'command_request_id': identity[3], 'replayed': True}
    else:
        ledger, identity = effect
    with use_effect(ledger, identity):
        checked = await _training_preflight('LIFE', {'action': action}, context)
        if checked['allowed']:
            checked = await _training_preflight('LIFE', {'action': action}, context, reserve=True)
        if not checked['allowed']:
            result = {'result': 'blocked', 'error': 'training_blocked', **_training_result(checked)}
        else:
            try:
                result = await _perform_life_control(action, context)
            except Exception:
                if own:
                    ledger.mark_result(*identity, {'result': 'error', 'error': 'life_control_failed'})
                raise
            result = {**result, **_training_result(checked),
                      'confirmation_scope': 'completion' if result.get('result') == 'ok' else 'request'}
        if own:
            result = {**result, 'command_request_id': identity[3]}
            ledger.mark_result(*identity, result)
        return result


async def _perform_life_control(action: str, context: ExecutionContext):
    from cloud.go2.state import LIFE_ACTIONS
    from cloud.go2.navigation.navigator import navigator
    if action not in LIFE_ACTIONS:
        raise ValueError('unknown life action')
    if not go2.is_connected:
        raise ValueError('Go2 未连接')
    runtime = go2.runtime
    # Authorize the requested transition before cleanup or control takeover.
    if action == 'start_explore' and (context.actor != 'admin' or not context.persist):
        return {'result': 'rejected', 'error': 'admin_only_tool_denied'}
    reason = runtime.life_reasons(navigation_busy=(navigator.mode.value != 'idle' or
             (isinstance(getattr(navigator, '_task', None), asyncio.Task) and not navigator._task.done())))[action]
    if action == 'start_explore':
        reason = reason or go2.body_ready_reason()
    if reason:
        raise ValueError(reason)
    if action == 'stop_explore':
        owner = runtime.data['life_owner'] or drive.owner_session_id
        if owner not in (None, context.session_id) and context.actor != 'admin':
            raise ValueError('exploration_owned_by_another_session')
    if action == 'start_explore':
        snapshot, navigation_reason = navigator._snapshot()
        if snapshot is None:
            raise ValueError(navigation_reason or 'navigation_unavailable')
    if action in {'request_rest', 'stop_explore'}:
        await prepare_user_interaction(context)
        if action == 'request_rest':
            reason = runtime.life_reasons(require_settled=True,
                navigation_busy=(navigator.mode.value != 'idle' or
                    (isinstance(getattr(navigator, '_task', None), asyncio.Task)
                     and not navigator._task.done())))['request_rest'] or go2.body_ready_reason()
            if reason:
                raise ValueError(reason)
    if context.origin_kind == 'user_delegated':
        person_teachings.interrupt()
    acquired = control_lease.acquire(context)
    note_training_lease(context, acquired)
    if action == 'request_rest':
        runtime.request_rest(navigation_busy=(navigator.mode.value != 'idle' or
             (isinstance(getattr(navigator, '_task', None), asyncio.Task) and not navigator._task.done())))
        drive.stop()
    elif action == 'wake':
        runtime.wake()
    elif action == 'start_explore':
        global _activity_mode_owner
        _activity_mode_owner = None
        _configure_vision_consumers('free_explore', context.session_id, context)
    else:
        owner = runtime.data['life_owner'] or drive.owner_session_id
        if owner not in (None, context.session_id) and context.actor != 'admin':
            raise ValueError('exploration_owned_by_another_session')
        _activity_mode_owner = None
        _configure_vision_consumers('manual')
        runtime.exploration_enabled = False
        runtime.commit('stop_explore', life_state='idle', life_owner=None, life_task_id=None)
    return {'result': 'ok', 'action': action, **go2.state_snapshot()}
