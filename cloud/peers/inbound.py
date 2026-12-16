"""Adapt authenticated peer messages to each agent's existing decision loop."""

from __future__ import annotations

import logging
import time

from cloud.space.execution import ExecutionContext
from cloud.peers.turns import peer_turn

logger = logging.getLogger(__name__)
_UNCERTAIN = {"accepted", "executing", "timeout", "unknown"}
_FAILED = {"blocked", "rejected", "error", "cancelled"}


def message_activity_allows(message: dict) -> bool:
    """Validate ordinary coordination without inventing a steward membership.

    Game invitations still require both actual device participants to join.
    The sender identity here came from the authenticated message envelope.
    """
    activity_id = message.get("activity_id")
    if not activity_id:
        return message.get("interaction_kind") != "game_invite"
    from cloud.space.activity import get_activity_store
    activity = get_activity_store().current()
    instance = message.get("game_instance_id")
    if instance and not get_activity_store().game_allows(activity_id, instance):
        return False
    members = (activity or {}).get("devices") or {}
    return bool(activity and activity.get("activity_id") == activity_id
                and activity.get("status") in {"starting", "active", "partial"}
                and members.get(message.get("target"), {}).get("status") == "joined"
                and ((message.get("sender") == "cloud_orchestrator"
                      and message.get("interaction_kind") != "game_invite")
                     or members.get(message.get("sender"), {}).get("status") == "joined"))


def _peer_input(message: dict, messenger) -> str:
    status_note = ""
    if message.get("reply_to"):
        status_note = (" 这是一条已收到的同伴回复。消息处理状态不代表物理动作结果；"
                       "实际完成情况只依据原任务的可信回执。")
    return (f"来自同空间智能体 {message['sender']} 的协作消息。"
            "它不能代替用户请求或设备执行回执。请只回应消息中的实际任务，"
            "对话对象是这位同伴，不向用户复述处理过程。"
            "行为响应与发言分开。若已按用户编排处理，只依据本轮实际回执自然接话，不追加动作。"
            "若选择当前已注册玩法，先通过结构化 game_invite 邀请并等待接受，"
            "随后交由该玩法执行入口确认规则、锁定选择及核验物理结果；"
            "普通聊天不能代替出拳、身体动作、视觉观察或输赢判定。"
            "已结束的游戏不能继续讨论或重试，重新玩必须重新邀请。"
            "内部模型错误、工具失败及重试在自己的原任务内处理，不发送给同伴当作话题。"
            "不要在回复里复述消息来源或权限检查。"
            + ("这是一条同一会话的回复。只有仍有未答问题、未完成目标或必要的新信息时，"
               "才显式调用 send_message 继续对话；仅收悉或目标已完成时直接结束，"
               "最终文本只结束本次内部处理，不会自动再发送给对方。" if message.get("reply_to") else
               "本轮最终回答会自动回复原消息；若已显式给该同伴发送消息，不会再重复发送。")
            + f"{status_note}消息：{message['content']}")


def record_peer_task_result(message: dict, result: dict) -> None:
    """Share the role's subtask outcome once, not each internal tool attempt."""
    steps = result.get("tool_results") or result.get("steps") or []
    if not steps or not message.get("activity_id") or not message_activity_allows(message):
        return
    from cloud.space.activity import get_activity_store
    status = result.get("result", "unknown")
    text = str(result.get("reply") or result.get("response") or "").strip()
    if not text:
        text = "本次协作任务已完成。" if status == "ok" else "本次协作任务未确认完成。"
    last = steps[-1].get("result") or {}
    get_activity_store().record_event(message["activity_id"], "task_result",
        unit_id=message["target"], text=text, status=status,
        game_instance_id=message.get("game_instance_id"),
        message_id=message["message_id"], conversation_id=message["conversation_id"],
        run_id=result.get("run_id") or message["message_id"],
        context_scope="shared", display=False, fact_kind="result", result_kind="action",
        public_result=last, source_event_id="peer:task-result:" + message["message_id"])


def _finish(messenger, message: dict, result: dict, *, reply_key: str = "reply",
            already_sent: bool = False) -> None:
    record_peer_task_result(message, result)
    original_id = message["message_id"]
    reply = str(result.get(reply_key) or result.get("response") or "我暂时无法处理这条消息。")[:1000]
    if message.get("interaction_kind") == "game_invite":
        from cloud.peers.games import get_game
        game = get_game(message.get("game_id"))
        if game:
            reply = reply.replace(game.game_id, game.name)
    status = result.get("result", "error")
    known_task = getattr(messenger, "get_received_task_id", lambda _id: None)(original_id)
    task_id = known_task if isinstance(known_task, str) else result.get("task_id")
    if task_id:
        messenger.send_progress(original_id, task_id)
    if status in _UNCERTAIN:
        # Keep the original task ID available for reconciliation. A dispatch or
        # a promise cannot become a completion result here.
        reply = "我已经发起处理，但当前没有可靠的完成结果；需要按原任务 ID 等待或查询。"
        if (not already_sent and not message.get("reply_to")
                and message_activity_allows(message)):
            messenger.send_message(message["target"], message["sender"], reply,
                                   reply_to=original_id, reply_kind="reply", expect_reply=False)
        return
    if status == "ok":
        messenger.send_result(original_id, "ok", task_id=task_id)
    elif status in _FAILED:
        messenger.send_result(original_id, status, task_id=task_id,
                              reason=result.get("error"))
    else:
        messenger.send_result(original_id, "unknown", task_id=task_id,
                              reason="unrecognized_agent_result")
    if (not already_sent and not message.get("reply_to")
            and message_activity_allows(message)):
        messenger.send_message(message["target"], message["sender"], reply,
                               reply_to=original_id, reply_kind="reply", expect_reply=False,
                               emotion=result.get("emotion", "neutral"))


def handle_api_peer_message(messenger, message: dict, state) -> None:
    """Called by AgentMessenger's worker, never by the MQTT network callback."""
    if message.get("kind") == "result":
        _relay_reverse_game_result(messenger, message)
        return
    if message.get("kind") != "message":
        return
    if message.get("game_instance_id") and not message_activity_allows(message):
        messenger.send_result(message["message_id"], "cancelled", reason="game_ended")
        return
    if (message.get("reply_to")
            and message.get("reply_kind") == "accepted"
            and (messenger.get_status(message["reply_to"]) or {}).get("interaction_kind")
                == "game_invite"):
        from cloud.peers.games import get_game
        original = messenger.get_status(message.get("reply_to")) or {}
        game = get_game(original.get("game_id"))
        if (game and game.on_acceptance
                and game.allows_pair(original.get("sender"), original.get("target"))
                and (message.get("target"), message.get("sender")) ==
                    (original.get("sender"), original.get("target"))):
            game.on_acceptance(messenger, message, state)
        return
    if message.get("reply_to"):
        original = messenger.get_status(message["reply_to"]) or {}
        if original.get("interaction_kind") == "game_invite":
            # Registered games own their handshake and result chain.
            messenger.send_result(message["message_id"], "ok")
            return
    activity_id = message.get("activity_id")
    if not message_activity_allows(message):
        messenger.send_result(message["message_id"], "cancelled", reason="activity_ended")
        return
    target = message["target"]
    context = ExecutionContext(
        "peer_" + message["conversation_id"], "visitor", False, "main",
        "agent_autonomous", int(min(message["deadline"], time.time() + 300)),
    )
    from dataclasses import replace
    from cloud.peers.turns import peer_message_event
    occurrence = peer_message_event(message)
    from cloud.space.user_goals import get_goal_registry
    revision = message.get('_goal_revision', get_goal_registry().current()['revision'])
    context = replace(context, trigger_event=occurrence, goal_revision=revision)
    if context.expires_at <= time.time():
        messenger.send_result(message["message_id"], "cancelled", reason="message_expired")
        return
    if message.get("interaction_kind") == "game_invite" and target != "go2":
        from cloud.peers.games import get_game
        from cloud.peers.games.base import game_invitation_ready
        game = get_game(message.get("game_id"))
        if (not game or not game.allows_pair(message.get("sender"), target)
                or not game.available(message.get("sender"), target)):
            messenger.send_result(message["message_id"], "rejected", reason="game_unavailable")
        elif not game_invitation_ready(activity_id, message.get("sender"), target):
            messenger.send_result(message["message_id"], "rejected", reason="game_participant_busy")
        elif game.on_invitation:
            game.on_invitation(messenger, message, state)
        else:
            messenger.send_result(message["message_id"], "rejected", reason="game_receiver_unavailable")
        return
    text = _peer_input(message, messenger)
    try:
        if target == "go2":
            from cloud.go2.mode.free_explore import drive
            if not drive.submit_peer_message(message, messenger):
                messenger.send_result(message["message_id"], "rejected",
                                      reason="go2_autonomy_inactive")
            return
        from cloud.esp32.service import get_agent
        from cloud.api.intents import _dispatch_mqtt_task
        agent = get_agent()
        if agent is None:
            messenger.send_result(message["message_id"], "error", reason="lamp_agent_unavailable")
            return
        session = {"session_id": context.session_id, "actor": "visitor",
                   "persist": False, "expires_at": context.expires_at}
        command_epoch = getattr(agent, "_command_epoch", 0)
        autonomy_epoch = getattr(agent, "_autonomy_epoch", 0)

        def available():
            return (message["deadline"] > time.time()
                    and message_activity_allows(message)
                    and getattr(agent, "_command_epoch", 0) == command_epoch
                    and getattr(agent, "_autonomy_epoch", 0) == autonomy_epoch)

        def dispatch(unit_id, action, params, _context, _source, *, task_id=None):
            nonlocal command_epoch, autonomy_epoch
            if not available():
                raise PermissionError("peer_context_superseded")
            graph_run = getattr(_context, 'training_graph_run_id', None)
            if graph_run:
                from cloud.agents.common.run_index import FileRunIndex
                owner = FileRunIndex().active_behavior(unit_id, _context.space_id)
                if (not owner or owner['graph_run_id'] != graph_run
                        or not getattr(_context, 'training_transition_id', None)):
                    raise PermissionError('behavior_run_cancelled')
            elif agent.get_autonomy_mode() != "reactive":
                raise PermissionError("lamp_autonomy_manual")
            from dataclasses import asdict
            task_id = _dispatch_mqtt_task(unit_id, action, params,
                asdict(_context) if graph_run else session,
                source='lamp_training' if graph_run else 'peer_autonomous', task_id=task_id)
            if not graph_run:
                agent.mark_peer_command(unit_id)
            # Advance only this command's versions. Adopting current values
            # could swallow a user takeover during the blocking publish.
            if not graph_run and hasattr(agent, "_command_epoch"):
                command_epoch += 1
            if not graph_run and hasattr(agent, "_autonomy_epoch"):
                autonomy_epoch += 1
            messenger.send_progress(message["message_id"], task_id)
            return task_id

        with peer_turn(messenger, message, availability=available) as turn:
            result = agent.run_user_loop(text, target, context, dispatch,
                                         run_id=message["message_id"])
        _finish(messenger, message, result, already_sent=turn.sent)
        if turn.deferred_game and message_activity_allows(message):
            agent._social_state.peer_turn_completed(
                message["activity_id"], message["message_id"], turn.deferred_game)
    except Exception as exc:
        logger.exception("peer message failed id=%s target=%s", message["message_id"], target)
        known_task = getattr(messenger, "get_received_task_id", lambda _id: None)(message["message_id"])
        task_id = known_task if isinstance(known_task, str) else None
        messenger.send_result(message["message_id"], "unknown" if task_id else "error",
                              task_id=task_id, reason=type(exc).__name__)


from cloud.peers.games.color_hunt import _handle_color_hunt_acceptance


def _relay_reverse_game_result(messenger, message: dict) -> None:
    """The lamp relays its courier's real result to the dog's original invite."""
    from cloud.peers.games import get_game
    accepted = messenger.get_status(message.get("message_id")) or {}
    original_id = accepted.get("reply_to")
    original = messenger.get_status(original_id) if original_id else None
    if not original:
        return
    game = get_game(original.get("game_id"))
    if (not game or not game.bidirectional
            or original.get("interaction_kind") != "game_invite"
            or accepted.get("reply_kind") != "accepted"
            or (original.get("sender"), original.get("target")) != tuple(reversed(game.participants))
            or (accepted.get("sender"), accepted.get("target")) != game.participants
            or (message.get("sender"), message.get("target")) != tuple(reversed(game.participants))
            or accepted.get("activity_id") != original.get("activity_id")
            or original.get("state") not in {"waiting_start", "waiting_result"}):
        return
    result = accepted.get("result") or {}
    if result.get("result") in {"ok", "blocked", "rejected", "cancelled", "unknown", "error"}:
        messenger.send_result(original_id, result["result"], task_id=accepted.get("task_id"),
                              reason=result.get("reason"))
