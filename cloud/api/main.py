import asyncio
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from cloud.observability import configure_logging, emit_agent_event

logging.getLogger("cloud").setLevel(logging.INFO)

logger = logging.getLogger(__name__)

_LOG_DIR = Path(__file__).parent.parent.parent / "logs"


class _DropSnapshotLogs(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "video/snapshot" not in record.getMessage()

import paho.mqtt.client as _mqtt_lib
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

from cloud.esp32 import service as esp32_agent_mod
from cloud.esp32.router import router as esp32_router, internal_router as esp32_internal_router
from cloud.esp32.state import ESP32State
from cloud.go2 import router as go2_router_module
from cloud.go2.card import GO2_STATUS_TOPIC
from cloud.go2.router import router as go2_router
from cloud.api.training import router as training_router
from cloud.api.response_policies import router as response_policies_router
from cloud.api.workboards import router as workboards_router
from cloud.api.response_preview import router as response_preview_router
from cloud.agents.common.training import service as training_service
from cloud.api.people import router as people_router
from cloud.api.devices import router as devices_router
from cloud.api.games import router as games_router
from cloud.api.sessions import router as sessions_router
from cloud.api.activity import router as activity_router, reconcile_current_activity
from cloud.api.personality import router as personality_router
from cloud.api import intents as intents_module
from cloud.api.intents import router as intents_router
from cloud.cards.registry import get_registry
from cloud.peers import gateway as peer_gateway
from cloud.peers.messaging import AgentMessenger
from cloud.peers.inbound import handle_api_peer_message
from cloud.space.constraints import CURRENT_CONSTRAINTS_TOPIC, get_constraint_store
from cloud.space.activity import CURRENT_ACTIVITY_TOPIC, get_activity_store
from cloud.mqtt_signing import sign_message
from cloud.space.registry import DEFAULT_SPACE_ID, get_space_registry

_esp32_state: ESP32State = ESP32State()
_esp32_mqtt_client = None
_agent_messenger: AgentMessenger | None = None
_peer_status_seen: dict[str, bool] = {}
_shared_event_loop = None
_shared_event_tasks = set()
_shared_event_started_at = None


def _event_reservation(task_id):
    """Missing optional event attribution cannot interrupt receipt handling."""
    from cloud.esp32.physical_tasks import reservation_metadata
    try:
        return reservation_metadata(task_id)
    except (OSError, ValueError, TypeError):
        logger.warning('Shared event task attribution unavailable')
        return None


async def _deliver_shared_event(item):
    """One trusted ingress for source facts and server timer occurrences."""
    from cloud.space.user_goals import get_goal_registry
    if not get_goal_registry().is_current(item.get('goal_revision')):
        return {'status': 'blocked', 'reason': 'newer_user_goal'}
    source = item.get('source_unit_id')
    target = item.get('target_unit_id')
    timer = item.get('id') == 'system.timer'
    agent = esp32_agent_mod.get_agent()
    lamp_id = agent._find_led_unit() if agent is not None else None
    if timer and target not in {lamp_id, 'go2'}:
        return {'status': 'blocked', 'reason': 'timer_target_unavailable'}
    lamp_result = None
    if agent is not None and source != lamp_id and (not timer or target == lamp_id):
        lamp_result = agent.push_training_event(item)
        if timer:
            return {'status': 'dispatched' if lamp_result else 'blocked',
                    'reason': 'lamp_event_queued' if lamp_result else 'lamp_timer_unavailable',
                    'target_unit_id': lamp_id}
    if source != 'go2' and (not timer or target == 'go2'):
        from cloud.go2.shared_events import handle_shared_event
        return await handle_shared_event(item)
    return {'status': 'dispatched' if lamp_result else 'skipped'}


def _queue_shared_events(events):
    """Schedule the same ingress from the MQTT callback thread."""
    loop = _shared_event_loop
    if loop is None or loop.is_closed():
        return
    from cloud.space.user_goals import get_goal_registry
    revision = get_goal_registry().current()['revision']
    for occurrence in events:
        event = {**occurrence, 'goal_revision': occurrence.get('goal_revision', revision)}

        def start(item=event):
            task = asyncio.create_task(_deliver_shared_event(item))
            _shared_event_tasks.add(task)

            def finished(done):
                _shared_event_tasks.discard(done)
                if not done.cancelled() and done.exception() is not None:
                    logger.error('Shared teaching event failed', exc_info=done.exception())

            task.add_done_callback(finished)

        loop.call_soon_threadsafe(start)


def get_mqtt_client():
    """返回 API 层共享的 MQTT 客户端，供 go2 模块 publish 使用。"""
    return _esp32_mqtt_client


def get_agent_messenger() -> AgentMessenger | None:
    return _agent_messenger


def _on_esp32_connect(client, userdata, flags, rc):
    if rc == 0:
        client.subscribe([
            ("ssm/agents/+/state",  0),
            ("ssm/agents/+/event",  0),
            ("ssm/result/+/+",      1),
            ("ssm/task/+/+",        0),
            ("ssm/feedback/+",      0),
            ("ssm/peer/result/+",   0),
            ("ssm/agents/+/message", 0),
            (CURRENT_CONSTRAINTS_TOPIC, 0),
            (CURRENT_ACTIVITY_TOPIC, 0),
        ])
        # card 和 manifest topic 由 CardRegistry 统一管理订阅
        get_registry().subscribe(client)
        # Card/status 表达服务发现；WebRTC 连接投影在独立 state 中。
        go2_router_module._publish_go2_card()
        go2_router_module._publish_go2_state()
        go2_router_module._publish_go2_status()
        logger.info("[ESP32Agent MQTT] Connected and subscribed")


def _notify_peer_status(unit_id: str, online: bool) -> None:
    if _peer_status_seen.get(unit_id, False) == online:
        return
    _peer_status_seen[unit_id] = online
    agent = esp32_agent_mod.get_agent()
    if agent and agent.get_autonomy_mode() == "reactive":
        agent.push_sensor_event(f"peer_{unit_id}", {"online": online, "ts": int(time.time())},
                                event_kind="status")


def _expire_device_links() -> None:
    # No MQTT message arrives when the last valid connection observation ages out.
    for uid, online in get_registry().get_link_statuses().items():
        if not online and _peer_status_seen.get(uid):
            _notify_peer_status(uid, False)
            intents_module.broadcast_device_status(uid)


def _on_esp32_message(client, userdata, msg):
    topic = msg.topic
    raw = msg.payload.decode()
    try:
        payload = json.loads(raw)
    except Exception:
        payload = {}

    # CardRegistry 处理 card 和 manifest topic（更新设备注册表）
    received_at = time.time() if not getattr(msg, "retain", False) else None
    change = get_registry().handle_message(topic, raw, retained=bool(getattr(msg, "retain", False)),
                                           received_at=received_at)
    snapshot_events = []
    if change:
        from cloud.space.events import extract_snapshot_events
        cause = None
        reservation = None
        source_verified = True
        source_task = (change.get('current') or {}).get('task_id')
        if change.get('unit_id') == os.getenv('ESP32_LED_UNIT_ID', 'esp32_desk_led'):
            reservation = _event_reservation(source_task) if source_task else None
            source_verified = bool(reservation and reservation.get('unit_id') == change['unit_id'])
            if reservation and reservation.get('unit_id') == change['unit_id']:
                training = reservation.get('training') or {}
                cause = training.get('trigger_event')
                if not cause:
                    effective = training.get('effective_params')
                    source_verified = isinstance(effective, dict)
                    if source_verified:
                        cause = {'goal_revision': training.get('goal_revision', 0),
                                 'causal_chain': [{'unit_id': reservation['unit_id'],
                                     'action': reservation['action'], 'params': effective}]}
        if source_verified:
            snapshot_events = extract_snapshot_events(change, cause=cause,
                reservation=reservation, live_since=_shared_event_started_at)
    get_constraint_store().handle_message(topic, raw)
    get_activity_store().handle_message(topic, raw)
    if _agent_messenger is not None and _agent_messenger.handle_message(topic, raw):
        return
    if peer_gateway.handle_peer_result(topic, raw):
        return
    intents_module.handle_mqtt_message(topic, raw)

    parts = topic.split("/")
    if len(parts) == 4 and parts[0] == "ssm" and parts[1] == "agents":
        unit_id  = parts[2]
        msg_type = parts[3]
        if msg_type == "status" and raw.strip() != "online":
            from cloud.space.registry import card_device_id
            from cloud.agents.common.training.graph_runtime import cancel_active_behavior
            device_cards = get_registry().get_all_cards()
            affected = {unit_id} | {card['unit_id'] for card in device_cards.values()
                if card.get('unit_id') and card_device_id(card) == unit_id}
            for member in affected:
                cancel_active_behavior(member)
            activity = get_activity_store().current()
            if activity:
                for card in device_cards.values():
                    member = card.get("unit_id")
                    state = activity.get("devices", {}).get(member)
                    if (state and state.get("status") == "joined"
                            and (member == unit_id or card_device_id(card) == unit_id)):
                        get_activity_store().set_device(
                            activity["activity_id"], member, mode=state.get("mode", ""),
                            status="offline", owner=state.get("owner", ""),
                            error="device_offline")
                        get_activity_store().activate(activity["activity_id"])
        if unit_id == "go2" and msg_type == "status" and raw.strip() != "online":
            peer_gateway.cancel_pending(target_unit_id="go2", reason="target_offline")
        if msg_type in {"status", "card", "manifest"} or change:
            for uid, online in get_registry().get_link_statuses(unit_id).items():
                _notify_peer_status(uid, online)
        if unit_id == "esp32_desk" and msg_type == "status" and raw.strip() != "online":
            peer_gateway.cancel_pending(target_unit_id=os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"),
                                        reason="target_offline")
        if unit_id == "cloud_orchestrator" and msg_type == "status" and raw.strip() != "online":
            peer_gateway.cancel_pending(target_unit_id="cloud_orchestrator", reason="target_offline")
        if msg_type == "manifest" and isinstance(payload, dict):
            _esp32_state.on_manifest(unit_id, payload)
        if msg_type in ("state", "event") and isinstance(payload, dict):
            if msg_type == 'state' and change is None:
                return
            agent = esp32_agent_mod.get_agent() if unit_id.endswith("_light") else None
            light_was_available = bool(agent and (agent._sense() or {}).get("light_available"))
            _esp32_state.on_agent_msg(
                unit_id, msg_type, payload,
                received_at=received_at,
            )
            if (msg_type == "state" and agent and not light_was_available
                    and (agent._sense() or {}).get("light_available")):
                agent.push_sensor_event(unit_id, payload, event_kind='state')
            if msg_type == "state" and unit_id == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led"):
                agent = esp32_agent_mod.get_agent()
                if agent:
                    agent.push_sensor_event(unit_id, payload, event_kind='state')
        if msg_type == "event":
            suffix = unit_id.split("_")[-1]
            if suffix in ("light", "ir", "sound"):
                agent = esp32_agent_mod.get_agent()
                if agent:
                    agent.push_sensor_event(unit_id, payload, event_kind='event' if received_at is not None else 'baseline')
        if snapshot_events:
            _queue_shared_events(snapshot_events)

    elif len(parts) == 4 and parts[1] == "result":
        task_id = parts[3]
        reservation = _event_reservation(task_id)
        if (isinstance(payload, dict)
                and payload.get("task_id") in (None, task_id)
                and payload.get("unit_id") in (None, parts[2])
                and parts[2] == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")
                and intents_module.record_lamp_task_result(task_id, payload)):
            _esp32_state.store_task_result(task_id, payload)
            if received_at is not None and reservation:
                from cloud.space.events import extract_lamp_action_events
                _queue_shared_events(extract_lamp_action_events(
                    reservation, reservation.get('result') or {}, payload))
            emit_agent_event("device.result", task_id=task_id, target_unit_id=parts[2],
                             session_id=payload.get("session_id"), transport="mqtt",
                             status=payload.get("result"), result=payload,
                             completion_basis=("edge_result" if payload.get("result") == "ok"
                                               else "unconfirmed"))
        else:
            emit_agent_event("device.receipt_rejected", task_id=task_id,
                             target_unit_id=parts[2], transport="mqtt",
                             reason="receipt_identity_or_reservation_mismatch")

    elif len(parts) == 4 and parts[1] == "task":
        # Orchestrator dispatches can arrive directly over MQTT. Track them
        # alongside local sends; validated result handling above releases them.
        if (parts[2] == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")
                and re.fullmatch(r"task_[A-Fa-f0-9]{32}", parts[3])
                and isinstance(payload, dict)
                and payload.get("task_id") in (None, parts[3])
                and payload.get("unit_id") in (None, parts[2])):
            from cloud.esp32.physical_tasks import observed_result
            try:
                recorded = observed_result(parts[3])
            except (OSError, ValueError, TypeError):
                recorded = None
                logger.warning("Lamp task receipt unavailable for %s", parts[3])
            if recorded and (recorded.get("result") in {"ok", "blocked", "rejected", "error", "cancelled"}
                             or (recorded.get("result") == "unknown"
                                 and recorded.get("error") == "receipt_unavailable"
                                 and recorded.get("execution_active") is False)):
                # A delayed QoS duplicate can outlive the bounded in-memory
                # result cache. Reuse its durable receipt before marking busy.
                _esp32_state.store_task_result(parts[3], recorded)
            _esp32_state.mark_task_pending(parts[3])
        # 识别用户/编排器命令；灯自身的游戏设色与变色不能触发用户让位，
        # reactive 模式触发让位窗口，避免自主调光立刻翻掉用户设置。
        if (parts[2] == os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")
                and isinstance(payload, dict)
                and payload.get("session_id") not in (None, "agent_auto", "auto")
                and payload.get("source") not in {
                    "peer_autonomous", "peer_game_color", "peer_game_twist"}):
            agent = esp32_agent_mod.get_agent()
            if agent:
                from cloud.esp32.physical_tasks import is_training_dispatch
                if not is_training_dispatch(parts[3], parts[2], payload.get('session_id'),
                                            payload.get('action'), payload.get('params')):
                    agent.mark_user_command(parts[2])


@asynccontextmanager
async def lifespan(app):
    configure_logging("api")
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _DropSnapshotLogs) for item in access.filters):
        access.addFilter(_DropSnapshotLogs())

    global _esp32_mqtt_client, _agent_messenger, _shared_event_loop, _shared_event_started_at
    _shared_event_loop = asyncio.get_running_loop()
    _shared_event_started_at = time.time()
    from cloud.agents.common.training.execution_events import configure_event_sink
    configure_event_sink(_queue_shared_events)
    broker_host = os.getenv("MQTT_BROKER_HOST", "127.0.0.1")
    broker_port = int(os.getenv("MQTT_BROKER_PORT", "1883"))

    _esp32_mqtt_client = _mqtt_lib.Client(client_id="esp32_agent", clean_session=True)
    _esp32_mqtt_client.username_pw_set(
        os.getenv("MQTT_API_USER") or os.getenv("MQTT_USER", ""),
        os.getenv("MQTT_API_PASSWORD") or os.getenv("MQTT_PASSWORD", ""),
    )
    _esp32_mqtt_client.on_connect = _on_esp32_connect
    _esp32_mqtt_client.on_message = _on_esp32_message
    _esp32_mqtt_client.reconnect_delay_set(min_delay=5, max_delay=30)
    go2_router_module.init_mqtt(_esp32_mqtt_client)
    intents_module.init_mqtt(_esp32_mqtt_client)
    def publish_activity(snapshot):
        signed = sign_message(CURRENT_ACTIVITY_TOPIC, snapshot)
        info = _esp32_mqtt_client.publish(CURRENT_ACTIVITY_TOPIC,
                                          json.dumps(signed, ensure_ascii=False), qos=1, retain=True)
        if getattr(info, "rc", 0) != 0:
            raise RuntimeError("failed to publish retained activity")

    get_activity_store().configure(publish=publish_activity,
                                   emit=lambda event: intents_module._events.emit_space(event["space_id"], event))
    def emit_peer_message(message):
        from cloud.agents.common.emotions import normalize_emotion
        intents_module._events.emit_space(DEFAULT_SPACE_ID, {
            "type": "peer_message", "event_id": "evt_" + message["message_id"],
            "message_id": message["message_id"], "sender": message["sender"],
            "target": message["target"], "text": message["content"],
            "emotion": normalize_emotion(message.get("emotion")),
            "reply_to": message.get("reply_to"), "ts": time.time(),
            **{key: message[key] for key in
               ("activity_id", "interaction_kind", "game_id", "decision_basis")
               if key in message},
        })

    peer_gateway.init(_esp32_mqtt_client, _esp32_state)
    _agent_messenger = AgentMessenger(
        _esp32_mqtt_client, get_registry(), get_space_registry(),
        {"go2", os.getenv("ESP32_LED_UNIT_ID", "esp32_desk_led")},
        lambda message: handle_api_peer_message(_agent_messenger, message, _esp32_state),
        task_result_lookup=_esp32_state.get_task_result,
        on_visible_message=emit_peer_message,
    )

    # LWT：api 进程意外崩溃时把 Go2 标记离线（能力卡 retained 保留，靠 online=false 表达失活，
    # 与 ESP32 的 status/LWT 模型一致）。paho 单客户端仅一个 will，故选 status 离线。
    _esp32_mqtt_client.will_set(GO2_STATUS_TOPIC, "offline", retain=True, qos=1)

    try:
        _esp32_mqtt_client.connect(broker_host, broker_port, keepalive=60)
        _esp32_mqtt_client.loop_start()
        logger.info("[ESP32Agent MQTT] Connecting to %s:%s...", broker_host, broker_port)
    except Exception as e:
        logger.error("[ESP32Agent MQTT] Connection failed: %s", e)

    agent = esp32_agent_mod.init(_esp32_state)
    agent.start()

    async def reconcile_activity_once():
        await asyncio.sleep(2)
        await reconcile_current_activity()

    activity_reconcile = asyncio.create_task(reconcile_activity_once())

    async def publish_go2_heartbeat():
        from cloud.esp32.presentation import publish_control_change
        last_control = None
        last_go2_heartbeat = time.monotonic()
        while True:
            await asyncio.sleep(1)
            _expire_device_links()
            last_control = publish_control_change(last_control)
            from cloud.esp32.physical_tasks import observed_result, receipt_query
            for task_id in _esp32_state.receipt_queries_due():
                try:
                    recorded = observed_result(task_id)
                    if recorded:
                        _esp32_state.store_task_result(task_id, recorded)
                    if not _esp32_state.has_pending_tasks(task_id):
                        continue
                    query = receipt_query(task_id)
                    if query:
                        intents_module._mqtt_publish(
                            f"ssm/task_query/{query['unit_id']}/{task_id}", query)
                except Exception:
                    logger.warning("Lamp receipt query failed for %s", task_id)
            if time.monotonic() - last_go2_heartbeat >= 30:
                go2_router_module._publish_go2_state()
                last_go2_heartbeat = time.monotonic()

    go2_heartbeat = asyncio.create_task(publish_go2_heartbeat())
    from cloud.agents.go2.workflows.daily_maintenance import maintenance_loop
    go2_memory_maintenance = asyncio.create_task(maintenance_loop())
    from cloud.space.timers import TimerRuntime
    teaching_timers = TimerRuntime(emit=_deliver_shared_event)
    teaching_timers.start()
    from cloud.go2.service import initialize_motion_vision, close_motion_vision
    motion_models = asyncio.create_task(initialize_motion_vision(), name='go2-motion-models')

    try:
        yield
    finally:
        # A cancelled async waiter does not terminate native model loading;
        # close() serializes behind it before freeing the resources.
        from cloud.go2.connection.playback import playback_viewers
        await playback_viewers.close_all()
        if not motion_models.done():
            motion_models.cancel()
        await asyncio.gather(motion_models, return_exceptions=True)
        try:
            await close_motion_vision()
        except Exception:
            logger.exception('Go2 local perception cleanup failed')
        await teaching_timers.stop()
        _shared_event_loop = None
        _shared_event_started_at = None
        configure_event_sink(None)
        shared_tasks = tuple(_shared_event_tasks)
        for task in shared_tasks:
            task.cancel()
        if shared_tasks:
            await asyncio.gather(*shared_tasks, return_exceptions=True)
        activity_reconcile.cancel()
        go2_heartbeat.cancel()
        go2_memory_maintenance.cancel()
        try:
            await asyncio.gather(go2_heartbeat, go2_memory_maintenance)
        except asyncio.CancelledError:
            pass

        go2_router_module._publish_go2_status(False)
        _esp32_mqtt_client.loop_stop()
        _esp32_mqtt_client.disconnect()
        intents_module.init_mqtt(None)
        get_activity_store().configure()
        peer_gateway.shutdown()
        if _agent_messenger is not None:
            _agent_messenger.close()
            _agent_messenger = None
        logger.info("[ESP32Agent MQTT] Disconnected")


app = FastAPI(lifespan=lifespan)
app.include_router(go2_router)
app.include_router(people_router)
app.include_router(esp32_router)
app.include_router(esp32_internal_router)
app.include_router(training_router)
app.include_router(response_policies_router)
app.include_router(workboards_router)
app.include_router(response_preview_router)
app.include_router(devices_router)
app.include_router(games_router)
app.include_router(sessions_router)
app.include_router(intents_router)
app.include_router(activity_router)
app.include_router(personality_router)


def _emit_training(event_type, **context):
    """Only identifiers/cursors reach SSE; private utterances stay in snapshots."""
    safe = {key: value for key, value in context.items() if key in {
        'space_id', 'session_id', 'unit_id', 'proposal_id', 'teaching_id', 'board_id', 'revision', 'cursor',
        'transition_id', 'status', 'reasons'}}
    event = {'type': event_type, 'event_id': 'evt_' + uuid.uuid4().hex,
             'ts': time.time(), **safe}
    if event_type == 'training.proposed':
        intents_module._events.emit(context['session_id'], event)
    else:
        intents_module._events.emit_space(context['space_id'], event)


training_service.configure_events(_emit_training)

_allowed_origins = [
    origin.strip() for origin in os.getenv("SSM_ALLOWED_ORIGINS", "").split(",") if origin.strip()
]
if _allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response
