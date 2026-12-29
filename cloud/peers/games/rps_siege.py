"""猜拳攻灯: role-owned choices, locked throws and receipt-gated progress.

The graph below only coordinates the game protocol. Each choice and execution
subtask enters the device's existing Graph and retains its normal tool policy,
task ledger, lease and hardware completion checks.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
import uuid
from dataclasses import replace
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from cloud.agents.common.checkpoint import FileCheckpointSaver
from .base import Game, activity_allows
from .role_graph import run_device_task
from .rps_decisions import Go2Setup, LampSetup, decide, gesture_options
from .rps_lifecycle import on_acceptance, on_invitation

GAME_ID = "rps_siege"
LAMP = "esp32_desk_led"
CHOICES = {"rock": "石头", "scissors": "剪刀", "paper": "布"}
logger = logging.getLogger(__name__)


def round_winner(lamp: str, dog: str) -> str:
    if lamp not in CHOICES or dog not in CHOICES:
        raise ValueError("invalid_rps_choice")
    if lamp == dog:
        return "draw"
    return "go2" if (dog, lamp) in {
        ("rock", "scissors"), ("scissors", "paper"), ("paper", "rock")
    } else "lamp"


class SiegeState(TypedDict, total=False):
    identification: dict
    observation: dict
    target_identification: dict
    proposals: dict
    terms: dict
    round: int
    history: list[dict]
    choices: dict
    winner: str
    arrived: bool
    result: str
    reason: str


class GameStopped(Exception):
    pass


def _available(sender: str, target: str) -> bool:
    return {sender, target} == {LAMP, "go2"}


def _device_receipt(outcome, tool):
    """A successful Graph or an accepted command cannot confirm a game step."""
    steps = outcome.get("tool_results") or outcome.get("steps") or []
    receipt = next((entry.get("result") for entry in reversed(steps)
                    if entry.get("tool") == tool), None)
    if not receipt:
        return {"result": "unknown", "error": outcome.get("error") or "game_subtask_unconfirmed"}
    if receipt.get("device_result") == "accepted":
        return {**receipt, "result": "accepted"}
    return receipt


async def _execute(drive, event: dict, task_id: str) -> dict | None:
    from cloud.esp32.service import get_agent
    from cloud.go2.connection import go2
    from cloud.go2.navigation.navigator import navigator
    from cloud.space.activity import get_activity_store
    from cloud.space.context import get_space_context
    from cloud.api.intents import _dispatch_mqtt_task
    from cloud.peers.game_settings import load_rps

    messenger = event["messenger"]
    activity_id = event.get("activity_id")
    invitation_id = event.get("original_invitation_id") or event["message_id"]
    deadline = event["deadline"]

    def blocked(reason, text):
        # Drive has already announced task_id before entering the game.
        # Omitting it makes AgentMessenger reject even a preflight failure.
        logger.info("RPS game blocked invitation=%s task=%s reason=%s",
                    invitation_id, task_id, reason)
        get_activity_store().record_event(activity_id, "action_result", unit_id="go2",
            text=text, game_id=GAME_ID, trigger_message_id=invitation_id,
            task_id=task_id, status="blocked")
        messenger.send_result(event["message_id"], "blocked", task_id=task_id, reason=reason)

    agent = get_agent()
    if agent is None:
        blocked("lamp_agent_unavailable", "猜拳暂时无法开局：灯的智能体服务不可用。")
        return
    try:
        settings = await asyncio.to_thread(load_rps)
    except (ValueError, OSError):
        blocked("game_settings_unavailable", "猜拳暂时无法开局，请检查已保存的游戏编排。")
        return
    context = replace(drive._context, expires_at=int(deadline), persist=False)
    lamp_epoch = agent._autonomy_epoch, agent._command_epoch
    # Guessing and performing do not require a navigation map. The full
    # search tool checks fresh mapping/localization if the dog wins.
    odom_session = getattr(go2, "_odom_session_id", None)
    owner = "rps:" + invitation_id
    adjudicated_winner = None
    lamp_prize_confirmed = False
    confirmed_feedback = []

    def check():
        from .scope import game_scope_available
        if not game_scope_available():
            raise GameStopped("game_ended")
        if time.time() >= deadline:
            raise GameStopped("game_expired")
        if (not activity_allows(activity_id, LAMP, "go2")
                or drive._activity_id() != activity_id):
            raise GameStopped("activity_ended")
        if (drive.user_interrupt or not go2.is_connected or not agent._should_act()
                or not agent._device_online()
                or getattr(agent, "_peer_game_id", None) != owner
                or lamp_epoch != (agent._autonomy_epoch, agent._command_epoch)):
            raise GameStopped("autonomy_interrupted_or_offline")
        # Fresh maps are required again by the settlement movement tool.
        # A temporarily stale map while thinking/dancing is not a new epoch.
        if odom_session is not None and getattr(go2, "_odom_session_id", None) != odom_session:
            raise GameStopped("odom_session_changed")

    def check_action():
        check()
        if adjudicated_winner is not None:
            # The agreement binds this game to one snapshot. Do not replace
            # an edited branch with either its new actions or the defaults.
            try:
                current = load_rps()
            except (ValueError, OSError) as exc:
                raise GameStopped("game_settings_unavailable") from exc
            if current != settings:
                raise GameStopped("game_settings_changed")

    event_counts = {}

    def record(kind: str, text: str, *, role="go2", **facts):
        if kind == "message" and not str(text or "").strip():
            return None
        identity = (kind, role, facts.get("task_id", task_id), facts.get("stage", ""), facts.get("action", ""))
        ordinal = event_counts.get(identity, 0)
        event_counts[identity] = ordinal + 1
        source_id = "evt_" + uuid.uuid5(uuid.NAMESPACE_URL, repr((invitation_id, identity, ordinal))).hex
        fact_kind = {"action": "call", "action_progress": "call", "action_result": "result",
                     "observation": "observation"}.get(kind, "observation")
        return get_activity_store().record_event(activity_id, kind,
            unit_id=LAMP if role == "lamp" else "go2", text=text,
            **{"game_id": GAME_ID, "game_instance_id": invitation_id, "trigger_message_id": invitation_id,
               "task_id": task_id, "source_event_id": source_id,
               "context_scope": "shared" if kind == "message" else "process",
               "fact_kind": fact_kind, "result_kind": "action", **facts})

    def facts(state=None, role="go2"):
        state = state or {}
        return {"game": GAME.metadata(), "space": get_space_context(LAMP if role == "lamp" else "go2", state=agent._state),
                "invitation": event["message"].get("content", ""),
                "canonical_terms": state.get("terms"), "proposals": state.get("proposals"),
                "settlement": settings,
                "setup_observation": state.get("observation"),
                "lamp_identification": state.get("identification"),
                "target_identification": state.get("target_identification"),
                "round": state.get("round", 1), "history": state.get("history", []),
                "winner": state.get("winner")}

    async def decision(role, phase, state=None):
        check()
        answer = await decide(role, phase, facts(state, role),
            thread_id=f"rps:{invitation_id}:{role}:{phase}:{(state or {}).get('round', 0)}",
            deadline=deadline, availability=available)
        check()
        return answer

    def available():
        try:
            check()
        except GameStopped:
            return False
        return True

    async def dog_task(tool, params, request_id, *, observation_after=None):
        """A locked game action still executes inside Go2's original Graph."""
        check()

        def guard(name, arguments):
            check_action()
            if name != tool or arguments != params:
                return {"result": "rejected", "error": "game_action_changed"}
            return None

        attempts = 0
        issued_request_ids = set()
        def options(_name, _arguments, step_id):
            nonlocal attempts
            values = {"request_id": request_id if attempts == 0 else
                      request_id + "_" + uuid.uuid5(uuid.NAMESPACE_URL, step_id).hex}
            attempts += 1
            issued_request_ids.add(values['request_id'])
            if observation_after is not None:
                values["observation_after"] = observation_after
            return values

        def completion(name, arguments, receipt):
            complete = receipt.get("result") == "ok"
            if name == "go2_observe":
                complete = complete and bool(str(receipt.get("message") or "").strip())
            elif name == "go2_navigate":
                from cloud.go2.tools.registry import navigation_complete
                complete = navigation_complete(receipt, arguments) and receipt.get('request_id') in issued_request_ids
            # Object search already owns its observations, moves and recovery.
            # Once it terminates, preserve that receipt instead of asking the
            # outer model to rewrite the locked target and replay the search.
            terminal_search = name == "go2_navigate" and receipt.get("result") in {
                "error", "blocked", "rejected"}
            return {**receipt, "final": complete or terminal_search or receipt.get("result") in {"accepted", "cancelled"}}

        result = await run_device_task(
            "go2", "执行本局已经锁定的动作；不改变本局约定或补充其他动作。",
            context=context, run_id=request_id, deadline=deadline,
            allowed_tools=frozenset({tool}), tool_guard=guard,
            initial_tool=(tool, {**params, "final": True}),
            execution_options=options, availability=available,
            result_transform=completion,
            parent_run_id=invitation_id,
            share_result=False, reply_required=False,
            instructions="内部失败在原任务中处理，未知物理结果不得重发；过程无需向同伴报幕。")
        receipt = _device_receipt(result, tool)
        check()
        if tool == 'go2_navigate' and receipt and receipt.get('result') == 'ok' and receipt.get('request_id') not in issued_request_ids:
            return {**receipt, 'result': 'blocked', 'error': 'game_navigation_request_mismatch'}
        return receipt

    async def physical(action, params, step):
        nonlocal lamp_prize_confirmed
        check()
        physical_id = "task_" + uuid.uuid5(uuid.NAMESPACE_URL, owner + ":" + step).hex

        def dispatch(unit_id, cmd, arguments, ctx, source, *, task_id=None):
            check_action()
            if unit_id != LAMP or cmd != action or arguments != params:
                raise PermissionError("game_action_changed")
            return _dispatch_mqtt_task(unit_id, cmd, arguments,
                {"session_id": ctx.session_id, "actor": ctx.actor, "persist": False,
                 "expires_at": ctx.expires_at}, source="peer_autonomous", task_id=task_id)

        tool = {"TURN_OFF": "turn_off_led", "SET_STEADY": "set_led_steady", "BLINK": "blink_led"}[action]
        def guard(name, arguments):
            check_action()
            if name != tool or arguments != params:
                return {"result": "rejected", "error": "game_action_changed"}
            return None
        outcome = await run_device_task(
            "lamp", "执行本局已经锁定的灯光动作，不改变已确认的映射。",
            context=context, run_id=physical_id, deadline=deadline,
            allowed_tools=frozenset({tool}), tool_guard=guard,
            initial_tool=(tool, {**params, "final": True}), dispatch=dispatch,
            result_transform=lambda _name, _params, receipt: {
                **receipt, "final": receipt.get("result") in {"ok", "accepted", "cancelled"}},
            availability=available, parent_run_id=invitation_id,
            share_result=False, reply_required=False,
            instructions="内部失败在原任务内处理，未知结果不得重复派发；无需逐步发言。")
        result = _device_receipt(outcome, tool)
        record("action_result", "", public_result=result,
               role="lamp", action=action, arguments=params, status=result.get("result", "unknown"),
               task_id=result.get("task_id", physical_id))
        if result.get("result") != "ok":
            raise GameStopped("lamp_action_unconfirmed:" + str(result.get("error") or result.get("result")))
        if adjudicated_winner is not None and action in {"SET_STEADY", "TURN_OFF"}:
            # Keep this receipt even if a user intervenes immediately after it.
            lamp_prize_confirmed = True
        check()
        return result

    async def identify(state):
        answer = await decision("lamp", "identify", state)
        await physical("SET_STEADY", answer["color"], "identify:color")
        # The cue follows the one confirmed steady-color command.
        confirmed_at = time.monotonic()
        record("message", answer["speech"], emotion=answer.get("emotion"), role="lamp", stage="identification")
        return {"identification": {"shape": "圆球灯", "color": answer["color"],
                "speech": answer["speech"], "confirmed_at": confirmed_at}}

    async def recognize(state):
        check()
        cue = state["identification"]
        observation = await dog_task("go2_observe", {
            "question": "用户提供的外形线索：灯是蓝紫色球体，用户会放在狗的视野内；这不是已看见的证明。"
                        "参与游戏的圆球灯已经确认亮出识别色。它告诉你："
                        + cue["speech"] + "。已确认的RGB颜色为" + str(cue["color"]) + "。"
                        "请综合球形外观、蓝紫色线索、实际发光和当前识别色找出候选，描述画面位置、外观或灯旁固定标记。"
                        "蓝紫色是用户提供的外观线索，不要求发光后仍保持蓝紫色；相机呈色与指令RGB也可能不同，"
                        "不要仅因色调不完全相同就排除，但不能仅凭颜色认定身份。"
                        "找不到、外形证据不足或有多个无法区分的候选就明确说明。"
                        "同伴自述不是观察事实，不能把其他同色物品当成灯。"
                        "后续灯会为出拳变色，请同时描述不依赖当前颜色的固定特征。"},
            "rps_" + invitation_id + "_recognize",
            observation_after=cue["confirmed_at"])
        if observation.get("result") != "ok":
            raise GameStopped("game_observation_unavailable")
        text = str(observation.get("message") or "").strip()
        if not text:
            raise GameStopped("game_observation_unavailable")
        observed = record("observation", text[:800], source="go2.camera")
        check()
        observed_state = {**state, "identification": cue,
                         "observation": {"text": text[:1600], "source": "go2.camera",
                         "as_of": time.time(), "ref": (observed or {}).get("event_id")}}
        dog = await decision("go2", "identify", observed_state)
        record("message", dog.get("speech"), emotion=dog.get("emotion"), stage="recognition")
        if not dog["target_visible"] or not dog.get("target"):
            return {**observed_state, "result": "rejected", "reason": "game_target_not_visible"}
        return {**observed_state, "target_identification": dog}

    async def setup(state):
        lamp, dog = await asyncio.gather(decision("lamp", "setup", state),
                                         decision("go2", "setup", state))
        # Validate both proposals before publishing either; these public rules
        # are not private throws and must be visible even if agreement fails.
        lamp = LampSetup.model_validate(lamp).model_dump()
        dog = Go2Setup.model_validate(dog).model_dump()
        check()
        terms = {"lamp_mapping": lamp["mapping"], "lamp_color_names": lamp["color_names"],
                 "go2_mapping": dog["mapping"]}
        gestures = gesture_options()
        for role, answer in (("lamp", lamp), ("go2", dog)):
            labels = (lamp["color_names"] if role == "lamp" else
                      {choice: gestures[command]["label"] for choice, command in dog["mapping"].items()})
            record("message" if answer.get("speech") else "action_result", answer.get("speech") or "", role=role,
                   stage="mapping_proposal", emotion=answer.get("emotion"),
                   result_kind="query", fact_kind="result", public_result={"game_rules": {
                       "mapping": [{"choice": choice, "label": labels[choice]} for choice in CHOICES],
                       "rule_id": GAME_ID, "status": "proposed"}})
        return {"proposals": {"lamp": lamp, "go2": dog}, "terms": terms,
                "round": 1, "history": [], "arrived": False}

    async def agree(state):
        lamp, dog = await asyncio.gather(decision("lamp", "agree", state),
                                         decision("go2", "agree", state))
        for role, answer in (("lamp", lamp), ("go2", dog)):
            if not answer["accepted"]:
                record("message", answer.get("speech"), emotion=answer.get("emotion"),
                       role=role, stage="agreement", status="rejected")
        if not lamp["accepted"] or not dog["accepted"]:
            return {"result": "rejected", "reason": "game_terms_not_agreed"}
        record("action_result", "", stage="terms_confirmed", fact_kind="result", result_kind="query",
               public_result={"game_rules": {"rule_id": GAME_ID, "status": "confirmed"}})
        return {}

    async def choose(state):
        # Both receive only PUBLIC history. Neither receives the opponent's
        # current choice, even if its model call happens to finish first.
        lamp, dog = await asyncio.gather(decision("lamp", "throw", state),
                                         decision("go2", "throw", state))
        check()
        return {"choices": {"lamp": lamp, "go2": dog}}

    async def reveal(state):
        nonlocal adjudicated_winner
        check()
        choices, terms, number = state["choices"], state["terms"], state["round"]
        color = terms["lamp_mapping"][choices["lamp"]["choice"]]
        command = terms["go2_mapping"][choices["go2"]["choice"]]
        async def dog_gesture():
            check()
            result = await dog_task("go2_sport", {"cmd": command},
                                    f"rps_{invitation_id}_{number}_gesture")
            record("action_result", "", public_result=result,
                   action="go2_sport", arguments={"cmd": command}, status=result.get("result", "unknown"),
                   task_id=result.get("command_request_id") or task_id)
            if result.get("result") != "ok":
                raise GameStopped("go2_gesture_unconfirmed:" + str(result.get("error") or result.get("result")))
            check()

        record("action_progress", "", stage="reveal", status="executing",
               public_result={"game_rules": {"rule_id": GAME_ID, "status": "revealing", "round": number}})
        for role in ("lamp", "go2"):
            record("message", choices[role].get("speech"), role=role, stage="throw_announcement", emotion=choices[role].get("emotion"))
        public_throw = {"round": number,
            "choices": {LAMP: choices["lamp"]["choice"], "go2": choices["go2"]["choice"]},
            "mapping": {
                LAMP: {"choice": choices["lamp"]["choice"], "color": color,
                       "label": terms["lamp_color_names"][choices["lamp"]["choice"]]},
                "go2": {"choice": choices["go2"]["choice"], "action": "go2_sport",
                        "arguments": {"cmd": command}, "label": gesture_options()[command]["label"]}}}
        record("action_progress", "", stage="rps_dispatched", status="executing", game_throw=public_throw)
        # Dispatch both without waiting for either receipt. Collect both
        # outcomes before scoring; never leave a sibling task unobserved.
        results = await asyncio.gather(
            physical("SET_STEADY", color, f"{number}:color"), dog_gesture(), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        check()
        winner = round_winner(choices["lamp"]["choice"], choices["go2"]["choice"])
        if winner != "draw":
            adjudicated_winner = winner
        record("action_result", "",               stage="rps_result", reason=winner + "_won" if winner != "draw" else "draw",
               game_round={**public_throw,
                   "winner": LAMP if winner == "lamp" else winner})
        history = [*state["history"], {"round": number, "lamp": choices["lamp"]["choice"],
                   "go2": choices["go2"]["choice"], "winner": winner}]
        return {"winner": winner, "history": history}

    async def approach(state):
        check_action()
        target = state["target_identification"]["target"]
        search_id = "rps_" + invitation_id + "_lamp"
        record("action", "", action="go2_navigate", arguments={"target_type": "visual", "target": target}, task_id=search_id)
        result = await dog_task("go2_navigate", {"target_type": "visual", "target": target}, search_id)
        record("action_result", str(result.get("message") or result.get("reason") or result.get("result")),
               action="go2_navigate", public_result=result, status=result.get("result", "unknown"),
               task_id=result.get("task_id") or search_id)
        from cloud.go2.tools.registry import navigation_complete
        if not navigation_complete(result, {'target_type': 'visual', 'target': target}):
            raise GameStopped("game_approach_unconfirmed:" + str(result.get("reason") or result.get("error") or result.get("result")))
        check()
        # Search proves visual proximity and stopping, not a metric lamp position.
        return {"arrived": True}

    async def switch_off(state):
        check_action()
        if not state.get("arrived"):
            raise GameStopped("arrival_not_confirmed")
        gesture_id = f"rps_{invitation_id}_switch_off_gesture"
        record("action", "", action="go2_sport", arguments={"cmd": "Hello"}, task_id=gesture_id)
        result = await dog_task("go2_sport", {"cmd": "Hello"}, gesture_id)
        record("action_result", "", public_result=result,
               action="go2_sport", arguments={"cmd": "Hello"}, status=result.get("result", "unknown"),
               task_id=result.get("command_request_id") or gesture_id)
        if result.get("result") != "ok":
            raise GameStopped("game_switch_off_gesture_unconfirmed:" + str(result.get("error") or result.get("result")))
        check()
        await physical("TURN_OFF", {}, "prize:off")
        return {"result": "ok", "reason": "go2_won_lamp_off_confirmed"}

    async def perform(state):
        answer = await decision("go2", "performance", state)
        check_action()
        record("message", answer.get("speech"), emotion=answer.get("emotion"))
        record("action", "", action="go2_sport", arguments={"cmd": answer["command"]})
        result = await dog_task("go2_sport", {"cmd": answer["command"]},
                               f"rps_{invitation_id}_performance")
        record("action_result", "", public_result=result,
               action="go2_sport", status=result.get("result", "unknown"),
               task_id=result.get("command_request_id") or task_id)
        if result.get("result") != "ok":
            raise GameStopped("game_performance_unconfirmed:" + str(result.get("error") or result.get("result")))
        check()
        return {"result": "ok", "reason": "lamp_won_performance_confirmed"}

    async def custom_feedback(state):
        winner = state["winner"]
        branch = settings["branches"][winner]
        check_action()
        if isinstance(branch, list):
            sequence = branch
        else:
            if branch["mode"] == "conditions":
                condition = branch["condition"]
                match = (state["round"] == 1 if condition == "first_round"
                         else state["history"][-1][winner] == condition)
                choice = "first" if match else "second"
            else:
                choice = (await decision(winner, "feedback", state))["choice"]
                check_action()
            record("action_result", "", role=winner, stage="feedback_selection",
                   public_result={"mode": branch["mode"], "choice": choice})
            if choice in {"skip", "insufficient_information"}:
                return {"result": "ok", "reason": winner + "_won_feedback_" + choice}
            position = {"first": 0, "second": 1}.get(choice)
            if position is None or position >= len(branch["candidates"]):
                raise GameStopped("invalid_feedback_choice")
            sequence = branch["candidates"][position]

        # References stay in the saved branch. Only this run sees the pinned
        # physical steps, each subject to the original device task guard.
        bindings = {(b["unit_id"], b["teaching_id"]): b for b in settings.get("behaviors", [])}
        ordered = []
        for item in sequence:
            if "teaching_id" in item:
                binding = bindings[item["unit_id"], item["teaching_id"]]
                ordered.extend(binding["steps"])
            else:
                ordered.append(item)
        for index, step in enumerate(ordered):
            check_action()
            if admission := step.get("admission"):
                snapshot = (go2.state_snapshot() if step["unit_id"] == "go2" else
                            agent._state.actuator_snapshot().get(LAMP, {}).get("state") or {})
                parent = admission["parent"]
                if (snapshot.get(admission["field"]) not in admission["sources"]
                        or parent and snapshot.get(parent["state_field"]) != parent["state"]):
                    raise GameStopped("feedback_source_unavailable")
            action, params = step["action"], step["params"]
            identity = f"feedback_{winner}_{settings['revision']}_{index}"
            if step["unit_id"] == LAMP:
                await physical(action, params, identity)
            elif step["unit_id"] == "go2" and action == "go2_sport":
                request_id = f"rps_{invitation_id}_{identity}"
                record("action", "", action=action, arguments=params, task_id=request_id)
                result = await dog_task(action, params, request_id)
                record("action_result", "", public_result=result, action=action, arguments=params,
                       status=result.get("result", "unknown"), task_id=result.get("command_request_id") or request_id)
                if result.get("result") != "ok":
                    raise GameStopped("game_feedback_unconfirmed:" + str(result.get("error") or result.get("result")))
            else:
                raise GameStopped("game_settings_unavailable")
            confirmed_feedback.append(step)
        return {"result": "ok", "reason": winner + "_won_feedback_confirmed"}

    def after_reveal(state):
        winner = state["winner"]
        if winner == "draw":
            return "next_round"
        if settings["branches"][winner] is not None:
            return "custom_feedback"
        return "approach" if winner == "go2" else "perform"

    def next_round(state):
        return {"round": state["round"] + 1, "choices": {}}

    graph = StateGraph(SiegeState)
    for name, node in (("identify", identify), ("recognize", recognize), ("setup", setup), ("agree", agree), ("choose", choose),
                       ("reveal", reveal), ("approach", approach), ("switch_off", switch_off), ("perform", perform),
                       ("custom_feedback", custom_feedback), ("next_round", next_round)):
        graph.add_node(name, node)
    graph.add_edge(START, "setup")
    graph.add_edge("identify", "recognize")
    graph.add_conditional_edges("recognize", lambda s: END if s.get("result") else "choose")
    graph.add_edge("setup", "agree")
    graph.add_conditional_edges("agree", lambda s: END if s.get("result") else "identify")
    graph.add_edge("choose", "reveal")
    graph.add_conditional_edges("reveal", after_reveal)
    graph.add_edge("custom_feedback", END)
    graph.add_edge("approach", "switch_off")
    graph.add_edge("next_round", "choose")
    graph.add_edge("switch_off", END)
    graph.add_edge("perform", END)

    if not agent.begin_peer_game(owner):
        blocked("lamp_busy", "猜拳暂时无法开局：灯正在处理其他任务或等待动作确认。")
        return
    lamp_epoch = agent._autonomy_epoch, agent._command_epoch
    status, reason = "unknown", "game_unconfirmed"
    graph_task = None
    goal = dict(drive._active_goal)
    try:
        check()
        # The generic invitation handler sends acceptance before its MQTT
        # worker acknowledges it. Wait for that handshake, never its prose.
        if not event.get("game_preaccepted"):
            accepted_id = event.get("acceptance_message_id")
            while True:
                check()
                accepted = messenger.get_status(accepted_id) or {}
                if accepted.get("state") == "ok":
                    break
                if accepted.get("state") in {"rejected", "blocked", "error", "cancelled", "unknown", "unanswered", "unconfirmed_start"}:
                    raise GameStopped("acceptance_unconfirmed")
                await asyncio.sleep(.2)
        goal.update(kind="game", game_id=GAME_ID)
        drive._active_goal = goal
        started = await drive._advance_task(goal, stage="start")
        if (started.get("result") or {}).get("result") == "blocked":
            raise GameStopped("go2_activity_unavailable")
        record("game_started", "", status="executing")
        saver = FileCheckpointSaver()
        thread_id = "rps:game:" + invitation_id
        async with saver.async_run_lock(thread_id):
            graph_task = asyncio.create_task(graph.compile(checkpointer=saver).ainvoke({},
                {"configurable": {"thread_id": thread_id}, "recursion_limit": sys.maxsize}, durability="sync"))
            while not graph_task.done():
                check()
                await asyncio.wait({graph_task}, timeout=.2)
            final = await graph_task
        status, reason = final.get("result", "unknown"), final.get("reason", "game_unconfirmed")
    except GameStopped as exc:
        reason = str(exc)
        status = "unknown" if "unconfirmed" in reason else "cancelled"
    except Exception as exc:
        logger.exception("RPS game failed invitation=%s", invitation_id)
        status, reason = "unknown", "game_error:" + type(exc).__name__
    finally:
        from .scope import begin_game_close
        begin_game_close()
        if graph_task is not None and not graph_task.done():
            graph_task.cancel()
            await asyncio.gather(graph_task, return_exceptions=True)
        try:
            if status != "ok":
                from cloud.go2.control import control_lease
                lease = control_lease.snapshot()
                if lease is not None and lease.owner_session_id != context.session_id:
                    stopped = {"result": "unknown", "reason": "control_lease_changed"}
                else:
                    stopped = await navigator.stop_and_confirm(owner_session_id=context.session_id)
                if stopped.get("result") != "ok":
                    status, reason = "unknown", "stop_unconfirmed:" + reason
        finally:
            agent.end_peer_game(owner, preserve_output=lamp_prize_confirmed)
        if adjudicated_winner and status != "ok":
            reason = adjudicated_winner + "_won:" + reason
        await drive._advance_task(goal, stage="finish", result={"result": status, "reason": reason,
                                                              "game_winner": adjudicated_winner})
    record("action_result", "", stage="settlement", reason=reason, status=status,
           public_result={"result": status, "reason": reason})
    messenger.send_result(event["message_id"], status, task_id=task_id, reason=reason)
    outcome = {"result": status, "reason": reason, "game_winner": adjudicated_winner}
    if settings["branches"].get(adjudicated_winner) is not None:
        outcome.update(feedback_revision=settings["revision"], confirmed_feedback=confirmed_feedback)
    return outcome


GAME = Game(
    game_id=GAME_ID, name="猜拳攻灯",
    description="灯与狗自选颜色和动作映射，一把定胜负，平局重来，胜负反馈可编排。",
    participants=(LAMP, "go2"), bidirectional=True, requires_idle=True,
    available=_available, execute=_execute, on_invitation=on_invitation,
    on_acceptance=on_acceptance, acceptance="", invitation_ttl_s=900,
    rules=("灯或狗均可自主邀请，双方同处活动且空闲，对方自主接受或拒绝。"
           "流程为接受参与→公开双方映射→确认规则→认灯定位→秘密选拳并同时展示。"
           "开局各自选择石头、剪刀、布的三种表达：灯自选三个可区分的亮灯颜色，狗自选三个当前可执行动作；"
           "用户提供灯是蓝紫色球体、会放在狗视野内的线索。规则确认后灯自主选择识别色并真实亮灯，再告诉狗外形及颜色；狗用亮灯后的新画面辨认和定位。"
           "约定目标保留圆球灯的位置与固定特征，猜拳变色不更换目标。"
           "映射是双方和用户都能读到的公开规则，不能用保密出拳为由隐瞒。"
           "不规定固定映射，双方确认后本局冻结，不协商回合数或推进距离。"
           "双方私下独立选拳并锁定后并发派发变色和动作，不等待一方完成才派发另一方；派发时公开拳型，真实回执返回前保持展示。设备与网络存在时延，不承诺物理上精确同步。不能根据对方本轮选择改拳。石头胜剪刀、剪刀胜布、布胜石头；"
           "一把定胜负，平局原地重来，直到分出胜负或本局期限到达。展示须灯物理回执与狗真实动作反馈均确认才能判拳。"
           "胜负反馈以本局settlement.branches中胜方对应的分支为准，已编排分支按顺序执行，不追加默认动作。"
           "分支为null时沿用该胜方的默认反馈：狗赢后接近约定的灯，挥手抬前腿象征性按灯，再关灯，不要求实际碰灯；"
           "灯赢后由狗结合当前条件选择一个支持的表演动作，可以跳舞或其他动作，须真实完成回执。"
           "猜拳胜负与后续动作完成分开记录，导航、抬前腿、关灯或表演失败不能改判输赢，未确认不能声称兑现成功。"
           "设备动作由各自工具执行并核验，交流只补充当前必要的约定、发现、疑问和结果。"),
    strategy=("结合人格、当前活动、用户要求和新鲜观察决定邀请或接受，不能因可玩列表存在就强制开局。"
              "自行选择易辨认的表达并解释本局约定；可结合已公开的历史出拳调整策略，但不得获取对方本轮私下选择。"
              "交流沿用自身人格，不预排对白、固定出拳序列或庆祝动作。"),
)
