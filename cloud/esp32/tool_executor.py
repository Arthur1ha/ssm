"""Result-aware execution boundary for a lamp physical action."""

import threading
import time
import uuid

from cloud.esp32.tool_registry import (
    PHYSICAL_ACTIONS, fsm_allows, valid_auxiliary_params, valid_lamp_params,
)
from cloud.space.execution import ExecutionContext
from cloud.observability import emit_agent_event

_physical_lock = threading.Lock()


def _check_training(card, current, action, params, context, records, response_policies=None):
    """Use shared policy with facts from the original physical ledger."""
    from cloud.agents.common.training.service import evaluate_execution, teaching_baseline
    from cloud.esp32.physical_tasks import completion_history

    def history(record, transition_id):
        return completion_history(
            unit_id=card["unit_id"], transition_id=transition_id,
            teaching_id=record["teaching_id"], since=teaching_baseline(record),
            origin_kind=context.origin_kind,
            trigger_ref=record['teaching_id'] if record['definition']['trigger'] else None)

    received = current.get("_received_at")
    fresh = (type(received) in (int, float)
             and 0 <= time.time() - received <= 30)
    return evaluate_execution(card, current, action, params, context, list(records),
                              history, state_fresh=fresh, response_policies=response_policies)


def execute_physical(*, state, unit_id: str, action: str, params: dict,
                     context: ExecutionContext, dispatch, wait: bool = True,
                     source: str = "lamp_chat", preflight=None,
                     task_id: str | None = None, card: dict | None = None,
                     timeout: float | None = None) -> dict:
    """One physical boundary for buttons, Graphs, steward and peers.

    Reserve before invoking the transport callback. The callback accepts the
    original ``task_id`` keyword and never owns another dispatch ledger.
    A retry reads the reservation, including after an uncertain publish.
    """
    from cloud.esp32.physical_tasks import get, reserve, record_result

    if not isinstance(params, dict):
        return {"result": "rejected", "error": "invalid_lamp_action"}
    if (context.space_id != "main" or context.actor not in {"admin", "visitor", "agent"}
            or context.origin_kind not in {"user_delegated", "agent_autonomous"}):
        return {"result": "rejected", "error": "invalid_context"}
    if context.origin_kind == "user_delegated" and context.expires_at <= time.time():
        return {"result": "rejected", "error": "expired_context"}
    if context.origin_kind == "agent_autonomous" and context.persist:
        return {"result": "rejected", "error": "autonomous_persistence_forbidden"}
    if action not in PHYSICAL_ACTIONS:
        # Retirement prevents new dispatch, not reading a prior physical fact.
        # Never invent an ID or normalize an old command into a new action.
        if action in {"SET_STATE", "SET_COLOR"} and task_id:
            try:
                previous = get(task_id, unit_id=unit_id, session_id=context.session_id,
                               action=action, request_params=params,
                               origin_kind=context.origin_kind)
            except ValueError as exc:
                return {"result": "rejected", "error": str(exc), "task_id": task_id}
            if previous is not None:
                return {**previous, "action": action}
        return {"result": "rejected", "error": "invalid_lamp_action"}
    try:
        uses_training = context.uses_training
    except ValueError as exc:
        return {"result": "rejected", "error": str(exc)}
    if context.training_ref and card is None:
        return {"result": "blocked", "error": "training_unavailable"}
    task_id = task_id or "task_" + uuid.uuid4().hex
    request_params = dict(params)
    try:
        # A completed/reserved request is replayed before current policy/defaults.
        previous = get(task_id, unit_id=unit_id, session_id=context.session_id,
                       action=action, request_params=request_params,
                       origin_kind=context.origin_kind)
        if previous is not None:
            return {**previous, "action": action}
        if not valid_lamp_params(action, params, card=card):
            return {"result": "rejected", "error": "invalid_lamp_action", "task_id": task_id}
        from cloud.space.user_goals import get_goal_registry
        get_goal_registry().check(context.goal_revision)
        if card is not None and uses_training:
            from cloud.agents.common.training.service import load_runtime
            load_runtime(card, context)
    except ValueError as exc:
        return {"result": "rejected", "error": str(exc), "task_id": task_id}
    except Exception as exc:
        return {"result": "blocked", "error": "training_unavailable", "task_id": task_id}
    with _physical_lock:
        reserved_here = False
        try:
            previous = get(task_id, unit_id=unit_id, session_id=context.session_id,
                           action=action, request_params=request_params,
                           origin_kind=context.origin_kind)
            if previous is not None:
                return {**previous, "action": action}
            from contextlib import nullcontext
            if uses_training:
                from cloud.agents.common.training.store import partition_lock
                configuration = partition_lock(unit_id, space_id=context.space_id)
            else:
                configuration = nullcontext()
            with configuration as data:
                current = (state.actuator_snapshot().get(unit_id, {}).get("state") or {})
                training = {"allowed": True, "params": params, "reasons": [], "training_refs": [], "transition_id": None}
                if card is not None and uses_training:
                    training = _check_training(card, current, action, params, context,
                                               data['records'].values(), data['response_policies'])
                    if not training['allowed']:
                        return {"result": "blocked", "error": "training_blocked", **training}
                    params = training['params']
                if action == "BLINK" and "count" not in params:
                    from cloud.esp32.tool_registry import BLINK_DEFAULT
                    params = {**params, "count": BLINK_DEFAULT}
                if not valid_lamp_params(action, params, card=card):
                    return {"result": "rejected", "error": "invalid_lamp_action"}
                if card is not None:
                    if card.get("unit_id") != unit_id or not card.get("online"):
                        return {"result": "blocked", "error": "lamp_unavailable"}
                    if (card.get("transport") or {}).get("kind") != "mqtt":
                        return {"result": "rejected", "error": "unsupported_device_transport"}
                    if not any((skill.get("invoke") or {}).get("action") == action
                               for skill in card.get("skills", [])):
                        return {"result": "rejected", "error": "undeclared_lamp_action"}
                    current_ism = str(current.get("ism") or (card.get("state") or {}).get("ism") or "")
                    if not fsm_allows(card, current_ism, action, params):
                        return {"result": "blocked", "error": "lamp_action_unavailable"}
                if preflight is not None:
                    block = preflight(current, params)
                    if block:
                        return {"result": "blocked", "error": block}
                if current != (state.actuator_snapshot().get(unit_id, {}).get("state") or {}):
                    return {"result": "blocked", "error": "state_changed_before_dispatch"}
                get_goal_registry().check(context.goal_revision)
                from cloud.agents.common.training.events import current_training_event, effective_action_params
                try:
                    effective_params = effective_action_params(card or {}, action, params, current)
                except ValueError:
                    # An ordinary request may rely on firmware memory that
                    # has not been observed here. Do not invent that output.
                    effective_params = None
                first = reserve(task_id, unit_id=unit_id, session_id=context.session_id,
                                action=action, params=params, request_params=request_params,
                                origin_kind=context.origin_kind,
                                training={'transition_id': training['transition_id'],
                                          'teaching_ids': [ref['teaching_id'] for ref in training['training_refs']],
                                          'trigger_ref': context.trigger_ref,
                                          'training_ref': context.training_ref,
                                          'training_revision': context.training_revision,
                                          'training_overrides': context.training_overrides,
                                          'training_run_id': context.training_run_id,
                                          'training_step_index': context.training_step_index,
                                          'response_policy_id': context.response_policy_id,
                                          'response_policy_revision': context.response_policy_revision,
                                          'trigger_event': current_training_event(),
                                          'effective_params': effective_params,
                                          'goal_revision': context.goal_revision,
                                          'training_refs': training['training_refs'],
                                          'reasons': training['reasons']})
                if not first:
                    return {**get(task_id, unit_id=unit_id, session_id=context.session_id), "action": action}
            reserved_here = True
            if not get_goal_registry().is_current(context.goal_revision):
                record_result(task_id, unit_id, {"result": "cancelled", "error": "newer_user_goal",
                    "dispatch_status": "not_dispatched"})
                get_goal_registry().check(context.goal_revision)
            dispatched = dispatch(unit_id, action, params, context, source, task_id=task_id)
            if dispatched != task_id:
                raise ValueError("physical_dispatch_id_mismatch")
        except ValueError as exc:
            if reserved_here:
                return {**get(task_id, unit_id=unit_id, session_id=context.session_id), "action": action}
            return {"result": "rejected", "error": str(exc), "task_id": task_id}
        except Exception as exc:
            reserved = get(task_id, unit_id=unit_id, session_id=context.session_id)
            if reserved is not None:
                # A transport failure cannot prove the broker rejected a publish.
                return {**reserved, "action": action}
            return {"result": "error", "error": str(exc), "task_id": task_id}
    if not wait:
        return {"result": "accepted", "task_id": task_id, "action": action, **{k: training[k] for k in ("training_refs", "reasons", "transition_id")}}
    # Waiting holds no dispatch lock: a new user command may cancel a blink.
    outcome = state.wait_task_result(task_id, timeout=(PHYSICAL_ACTIONS[action]["timeout"]
                                                     if timeout is None else timeout))
    if (outcome.get("task_id") not in (None, task_id)
            or outcome.get("unit_id") not in (None, unit_id)
            or outcome.get("session_id") not in (None, context.session_id)):
        outcome = {"result": "unknown", "error": "edge_result_identity_mismatch"}
    if outcome.get("result") != "timeout":
        record_result(task_id, unit_id, outcome)
    emit_agent_event("device.result", task_id=task_id, target_unit_id=unit_id,
                     action=action, status=outcome.get("result", "error"),
                     result=outcome, completion_basis="edge_result")
    return {"result": outcome.get("result", "error"), "task_id": task_id,
            "action": action, "error": outcome.get("error") or outcome.get("reason"),
            **({'confirmation_scope': outcome['confirmation_scope']} if 'confirmation_scope' in outcome else {}),
            **{k: training[k] for k in ("training_refs", "reasons", "transition_id")}}


def execute_peer_skill(*, initiator_unit_id: str, target_unit_id: str,
                       skill_id: str, params: dict, context: ExecutionContext,
                       mode_available: bool = True, request_id: str | None = None) -> dict:
    if not isinstance(params, dict) or not target_unit_id or not skill_id:
        return {"result": "rejected", "error": "invalid_peer_arguments"}
    if context.space_id != "main" or context.origin_kind not in {
        "user_delegated", "agent_autonomous",
    }:
        return {"result": "rejected", "error": "invalid_context"}
    if context.origin_kind == "user_delegated" and context.expires_at <= time.time():
        return {"result": "rejected", "error": "expired_context"}
    if context.origin_kind == "agent_autonomous" and not mode_available:
        return {"result": "blocked", "error": "autonomy_unavailable"}
    from cloud.peers.gateway import request_peer_skill
    return request_peer_skill(
        initiator_unit_id=initiator_unit_id, target_unit_id=target_unit_id,
        skill_id=skill_id, params=params, context=context,
        origin_kind=context.origin_kind, request_id=request_id,
    )


def execute_auxiliary(*, unit_id: str, tool: str, params: dict,
                      context: ExecutionContext, mode_available: bool = True) -> dict:
    """Execute the lamp's nonphysical tools through one validated boundary."""
    if not valid_auxiliary_params(tool, params):
        return {"result": "rejected", "error": "invalid_tool_arguments"}
    if (context.space_id != "main" or context.actor not in {"admin", "visitor", "agent"}
            or context.origin_kind not in {"user_delegated", "agent_autonomous"}):
        return {"result": "rejected", "error": "invalid_context"}
    if context.origin_kind == "user_delegated" and context.expires_at <= time.time():
        return {"result": "rejected", "error": "expired_context"}
    if context.origin_kind == "agent_autonomous" and (context.persist or not mode_available):
        return {"result": "blocked", "error": "autonomy_unavailable"}
    if tool == "request_peer_skill":
        return execute_peer_skill(
            initiator_unit_id=unit_id, target_unit_id=params["target_unit_id"],
            skill_id=params["skill_id"], params=params["params"], context=context,
            mode_available=mode_available, request_id=params.get("request_id"),
        )
    if tool == "send_message":
        from cloud.api.main import get_agent_messenger
        messenger = get_agent_messenger()
        if messenger is None:
            return {"result": "error", "error": "messaging_unavailable"}
        return messenger.send_message(unit_id, params["target"], params["content"],
                                      reply_to=params.get("reply_to"),
                                      interaction_kind=params.get("interaction_kind", "message"),
                                      game_id=params.get("game_id"),
                                      **({"decision_reason": params.get("decision_reason"),
                                          "evidence_refs": params.get("evidence_refs")}
                                         if params.get("interaction_kind") == "game_invite"
                                         or "decision_reason" in params or "evidence_refs" in params else {}))
    try:
        if tool == "list_peers":
            from cloud.peers.gateway import list_visible_peers
            return {"result": "ok", "peers": list_visible_peers(unit_id)}
        if tool == "get_space_context":
            from cloud.api.main import _esp32_state
            from cloud.space.context import get_space_context
            return {"result": "ok", "space": get_space_context(unit_id, state=_esp32_state)}
    except Exception as exc:
        return {"result": "error", "error": str(exc)}
    return {"result": "rejected", "error": "unknown_auxiliary_tool"}
