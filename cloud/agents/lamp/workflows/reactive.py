"""Lamp sensor and activity decisions through the original execution boundary.

The listener supplies observations; this LangGraph selects saved teachings or
uses native tool calls for ordinary reactive decisions.
"""

from __future__ import annotations

import json
import asyncio
import math
import time
import uuid
from hashlib import sha256
from copy import deepcopy
from contextlib import nullcontext
from typing import TypedDict

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict

from cloud.agents.common.replies import factual_fallback, public_reply_text, valid_reply_format
from cloud.agents.common.emotions import EMOTION_INSTRUCTIONS, REPLY_INSTRUCTIONS, parse_emotional_reply
from cloud.agents.lamp.prompts import persona_reply_prompt
from cloud.agents.common.runner import GraphRun
from cloud.agents.common.messages import observed_tool_messages, reply_messages, role_messages
from cloud.agents.lamp.tools.schemas import visible_schemas
from cloud.observability import emit_agent_event
from cloud.peers.games.base import GAME_CONTEXT_GUIDANCE

PHYSICAL = {"turn_off_led", "set_led_steady", "blink_led"}
VISIBLE = PHYSICAL | {"send_message", "request_peer_skill", "list_peers", "get_space_context"}


class ReactiveState(TypedDict, total=False):
    sense: dict
    run_id: str
    trace_id: str
    steps: list[dict]
    turns: int
    call: dict | None
    status: str
    reply: str
    decision_text: str
    emotion: str
    emotion_step_id: str
    autonomy_epoch: int
    decision_space: dict
    replayed: bool
    response_decision: dict


class TrainingEventSelection(BaseModel):
    """Select a saved candidate using the current event's semantic context."""
    model_config = ConfigDict(extra='forbid')
    teaching_id: str | None = None
    reason: str = ''


def select_response(policy: dict, candidates: list[dict], event: dict,
                    space, device_state: dict, *, model=None) -> dict:
    """The lamp Graph's response choice, exposed separately for no-action tests."""
    from cloud.agents.common.training.responses.runtime import (
        ResponseDecision, deterministic_decision, insufficient,
        selection_messages, space_snapshot, validate_decision,
    )
    decision = deterministic_decision(policy, candidates)
    if decision is not None:
        return decision
    try:
        space = space_snapshot(space)
        if model is None:
            from cloud.agents.common.models import get_text_model
            model = get_text_model('lamp')
        if model is None:
            return insufficient('response_model_unavailable')
        answer = model.with_structured_output(ResponseDecision, method='function_calling').invoke(
            selection_messages('灯', policy, candidates, event, space, device_state))
        return validate_decision(answer, candidates, space)
    except Exception as exc:
        emit_agent_event('model.error', agent_id=policy.get('unit_id'),
                         run_id=event.get('event_id'), stage='response_selection',
                         error=type(exc).__name__)
        return insufficient('response_judgment_unavailable')


def _prompt(agent, state: ReactiveState):
    from cloud.agents.lamp.personality.profile import get_profile
    from cloud.personality.store import render_identity
    from cloud.personality.names import agent_names
    from cloud.space.context import get_space_context
    from cloud.agents.common.training.context import decision_context

    profile = get_profile()
    space = get_space_context(agent._find_led_unit(), state=agent._state)
    state["decision_space"] = deepcopy(space)
    games = []
    if state["sense"].get("social_opportunity"):
        from cloud.peers.games import game_catalog
        from cloud.peers.social import activity_peers
        activity, peers = activity_peers(agent._find_led_unit(), space["peers"])
        for peer in peers:
            games.extend({"target": peer["unit_id"], **item} for item in
                         game_catalog((activity or {}).get("activity_id"),
                                        agent._find_led_unit(), peer["unit_id"]))
    if agent._belief_summary:
        history = f"历史规律摘要：{agent._belief_summary}"
    else:
        history = "\n".join(
            f"{time.strftime('%H:%M', time.localtime(item.get('ts', 0)))}: "
            f"{item.get('context', '')}（执行了：{'、'.join(item.get('actions', [])) or '无动作'}）"
            for item in agent._belief_history[-3:]
        )
    instructions = (
        f"{render_identity(profile)}\n"
        "你负责桌面灯的自主判断。一次最多调用一个工具；看到真实结果后才决定下一步。"
        "只有 lighting_eligible 为 true 才能调用物理灯光工具；入场本身不是调光理由。"
        "同一轮完成一次灯光动作后不要再改灯。无需动作时直接回答。"
        "新活动用户原话的直接最终回答面向用户；真正向同伴交流或邀请须调用 send_message，"
        "不能仅在回答正文说已邀请、已发消息或对方已答应。"
        "物理动作 accepted 与 ok 都按成功处理；executing、timeout、unknown 尚未确认。"
        "同伴消息投递不等于接受或物理完成；只给活动中的同伴发有用消息。"
        "社交机会只是重新判断的时机，不要求发消息或邀请游戏。"
        "根据当前活动、用户要求、同伴新鲜状态及近期观察，决定邀请、询问、普通交流或跳过。"
        "结合自己的 traits 和 space.interaction_history 中近期互动判断意愿，考虑同伴刚才的接受、拒绝或延后；"
        "interaction_history 仅是历史，不是当前观察或物理成功证据。"
        "不要把空闲或休息推断成愿意玩；状态未知时可以询问，同伴可以拒绝。"
        "只有能说明为什么此时适合互动、游戏与当前情境有什么关联时才邀请。"
        "邀请须附 decision_reason 和 evidence_refs，引用 space.decision_evidence 中真实存在的 ref；"
        "decision_reason 只作为选择依据保存，供用户按需查看，不写入消息正文。"
        "用第一人称简短记录为什么现在作这个决定，不写执行报告。"
        "事实归属于观察来源，不声称自己看到了同伴的画面，不编造同伴完整任务情况。"
        "game_id 只填工具参数，不写入消息正文；玩法从游戏目录读取。"
        "邀请正文用自己的口吻简短邀请，只补充对方参与所需的玩法与输赢约定，通常两三句即可；"
        "不逐条复述完整规则、策略、权限、安全校验或回执流程，也不解释邀请原因。"
        "普通协作只补充当前需要的目标、疑问和新结果；同伴怎样站位、导航和核验由它自己的工具负责。"
        "未邀请或未获接受时，不把玩法说成双方已经谈过或正在进行的事情。"
        "lighting_eligible 为 false 只表示本轮没有常规调光依据，不表示失去开灯能力；"
        "获接受后的游戏出题由独立任务校验。"
        "observations.game_readiness 是当前真实开局门禁；受阻时可普通交流，"
        "但不能承诺已开局、猜测阻塞原因或绕过未确认的物理回执。"
        + GAME_CONTEXT_GUIDANCE +
        "游戏目录不是发起游戏的理由。可以普通交流或不发消息。邀请不等于游戏完成。"
        "目录只供选择玩法，选中后由既有游戏流程提供当前阶段的约定。"
        "观测中的 training_intent 是本次唯一允许启动的事件教导；若不执行，应说明原因。"
        "training_intent.situation 若存在，是用户教导的语义适用情境，须结合真实当前上下文理解。"
        "事件出现不代表该情境已成立；当前不适用时说明原因并不执行。"
        "仍须遵守用户让位和真实执行回执。"
        f"社交主动性：{profile['traits']['social_initiative']}/100；"
        f"调光敏感度：{profile['traits']['adjustment_sensitivity']}/100，"
        "它只影响重新评估机会，不直接映射颜色。\n"
    )
    instructions += ('若本轮不需要调用工具，最终回复输出 JSON：'
                     '{"text":"要说的话","emotion":"neutral"}。' + EMOTION_INSTRUCTIONS
                     + '本轮尚未执行灯光动作时，最终 emotion 可自动应用唯一匹配且没有 situation 的已确认情绪教导。'
                     '情绪教导不需要伪造传感器事件或 lighting_eligible；仍受模式、用户让位和任务占用约束。'
                     '回复不能预先声称表达动作已经完成。')
    return role_messages(instructions, "根据本次自主机会决定下一步。",
                         context={"observations": state["sense"], "space": space,
                                  "agent_names": agent_names(), "games": games,
                                  "training": decision_context(agent._find_led_unit(),
                                                               origin_kind='agent_autonomous'),
                                  "history": history}) + observed_tool_messages(state.get("steps", []))



def build_reactive_graph(agent, *, model=None, publish=None, checkpointer=None):
    """Compile one sensor-event graph; all device work stays in `_dispatch_tool`."""
    model = model or (agent._llm_for_run() if hasattr(agent, "_llm_for_run") else agent._llm)
    from langchain_core.utils.function_calling import convert_to_openai_tool
    from cloud.cards.registry import get_registry
    schemas = visible_schemas(lighting_only=False,
                              card=get_registry().get_card(agent._find_led_unit()))
    declarations = []
    for name in VISIBLE:
        if name not in schemas:
            continue
        schema = convert_to_openai_tool(schemas[name])
        schema["function"]["name"] = name
        declarations.append(schema)
    bound = model.bind_tools(declarations, parallel_tool_calls=False)
    if publish is None:
        from cloud.api.intents import publish_agent_event
        publish = publish_agent_event

    def event(state, kind, **fields):
        emit_agent_event(kind, agent_id=agent._find_led_unit(),
                         run_id=state.get("run_id"), trace_id=state.get("trace_id"),
                         origin_kind="agent_autonomous", **fields)

    def gate(state):
        if (state["autonomy_epoch"] != agent._autonomy_epoch
                or not agent._should_act() or not agent._device_online()
                or getattr(agent, '_peer_game_id', None)):
            return {"status": "blocked", "call": None}
        if not any(state["sense"].get(key) for key in
                   ("lighting_eligible", "social_opportunity", "training_intent", "training_candidates",
                    "response_selection")):
            return {"status": "ok", "call": None}
        return {"status": "executing"}

    def route_gate(state):
        if state["status"] != "executing":
            return END
        return "select_training" if (state['sense'].get('training_candidates')
                                      or state['sense'].get('training_intent')
                                      or state['sense'].get('response_selection')) else "plan"

    def select_training(state):
        response = state['sense'].get('response_selection')
        if response:
            from cloud.agents.common.training.responses.runtime import (
                claim_choice, commit_choice, publish_decision, response_current, insufficient,
            )
            from cloud.space.context import get_space_context
            occurrence = state['sense']['trigger_event']
            identity, prior = claim_choice(agent._find_led_unit(), occurrence, response.get('policy'))
            decision = prior
            if decision is None:
                decision = response.get('decision') or select_response(
                    response['policy'], response['candidates'], occurrence,
                    get_space_context(agent._find_led_unit(), state=agent._state),
                    agent._state.actuator_snapshot().get(agent._find_led_unit(), {}).get('state') or {},
                    model=model)
                commit_choice(identity, decision)
            if (not response_current(occurrence)
                    or state['autonomy_epoch'] != agent._autonomy_epoch
                    or not agent._should_act() or not agent._device_online()
                    or getattr(agent, '_peer_game_id', None)):
                return {'status': 'cancelled', 'call': None,
                        'response_decision': insufficient('response_context_expired')}
            publish_decision(agent._find_led_unit(), occurrence, response.get('policy'), decision,
                             publish=publish)
            selected = next((item for item in response['candidates']
                             if item['teaching_id'] == decision.get('teaching_id')), None)
            if decision['choice'] != 'select' or selected is None or time.time() >= occurrence['deadline']:
                return {'status': 'ok', 'call': None, 'response_decision': decision}
            return {'sense': {**state['sense'], 'training_intent': selected},
                    'response_decision': decision, 'turns': 1,
                    'call': {'name': 'apply_training', 'args': {},
                             'id': 'response_' + selected['event_id']}}
        candidates = state['sense'].get('training_candidates') or [state['sense']['training_intent']]
        selected = candidates[0] if len(candidates) == 1 and not candidates[0].get('situation') else None
        if selected is None:
            from cloud.space.context import get_space_context
            messages = role_messages(
                "依据本次真实观测和当前空间上下文，语义判断哪一条教导适用。"
                "情境是开放描述，不按关键词匹配；事件出现不代表该情境已成立。"
                "只选择候选中当前适用的一条 teaching_id；无法确认或均不适用时返回 null。",
                "选择本次观察适用的教导。", context={
                    'candidates': candidates, 'observations': state['sense'],
                    'space': get_space_context(agent._find_led_unit(), state=agent._state)})
            event(state, 'model.request', stage='lamp_training_selection', input=messages)
            try:
                answer = model.with_structured_output(TrainingEventSelection, method='function_calling').invoke(messages)
                answer = TrainingEventSelection.model_validate(answer)
                selected = next((item for item in candidates if item['teaching_id'] == answer.teaching_id), None)
                event(state, 'model.response', stage='lamp_training_selection', output=answer.model_dump())
            except Exception as exc:
                event(state, 'model.error', stage='lamp_training_selection', error=type(exc).__name__)
                return {'status': 'error', 'call': None}
        if selected is None or time.time() >= selected['deadline']:
            return {'status': 'blocked', 'call': None}
        return {'sense': {**state['sense'], 'training_intent': selected}, 'turns': 1,
                'call': {'name': 'apply_training', 'args': {},
                         'id': 'training_' + selected['event_id']}}

    def plan(state):
        if state.get("turns", 0) >= 4:
            return {"status": "blocked", "call": None}
        if (state["autonomy_epoch"] != agent._autonomy_epoch
                or not agent._should_act() or not agent._device_online()
                or getattr(agent, '_peer_game_id', None)):
            return {"status": "blocked", "call": None}
        prompt = _prompt(agent, state)
        event(state, "model.request", stage="lamp_reactive", input=prompt)
        try:
            response = bound.invoke(prompt)
            if not isinstance(response, AIMessage):
                raise TypeError("invalid_model_message")
        except Exception as exc:
            event(state, "model.error", stage="lamp_reactive", error=type(exc).__name__)
            return {"status": "error", "call": None}
        calls = response.tool_calls or []
        event(state, "model.response", stage="lamp_reactive",
              output={"content": response.content, "tool_calls": calls})
        if response.invalid_tool_calls or len(calls) > 1:
            return {"status": "blocked", "call": None}
        if not calls:
            try:
                text, emotion = parse_emotional_reply(response.content)
            except (ValueError, TypeError):
                return {"status": "error", "call": None}
            update = {"status": "ok", "call": None,
                      "decision_text": text, "emotion": emotion}
            if (emotion != 'neutral' and not state.get('emotion_step_id')
                    and not any(step.get('tool') in PHYSICAL | {'apply_training'}
                                for step in state.get('steps', []))):
                from cloud.agents.common.training.context import emotion_training_call
                run = GraphRun(state['run_id'], 'agent_auto', text, time.time() + 90,
                               agent_id=agent._find_led_unit(), origin_kind='agent_autonomous',
                               emotion=emotion, steps=state.get('steps', []))
                try:
                    args = emotion_training_call(run, space_id='main', origin_kind='agent_autonomous')
                except Exception as exc:
                    event(state, 'emotion.skipped', error=type(exc).__name__)
                else:
                    if args:
                        step_id = state['run_id'] + ':emotion'
                        update.update(emotion_step_id=step_id,
                                      call={'name': 'apply_training', 'args': args, 'id': step_id})
            return update
        call = calls[0]
        if call.get("name") not in VISIBLE or not isinstance(call.get("args"), dict):
            return {"status": "rejected", "call": None}
        return {"decision_space": state["decision_space"], "turns": state.get("turns", 0) + 1,
                "call": {"name": call["name"], "args": call["args"],
                         "id": call.get("id") or "call_" + uuid.uuid4().hex}}

    def route_plan(state):
        return "act" if state.get("call") else "reply"

    def expression_current(state):
        if (state['autonomy_epoch'] != agent._autonomy_epoch or not agent._device_online()
                or getattr(agent, '_peer_game_id', None)):
            return False
        opportunity = state['sense'].get('social_opportunity') or {}
        activity_id = opportunity.get('activity_id')
        if activity_id:
            from cloud.space.activity import get_activity_store
            activity = get_activity_store().current()
            member = ((activity or {}).get('devices') or {}).get(agent._find_led_unit()) or {}
            return bool(activity and activity.get('activity_id') == activity_id
                        and activity.get('status') in {'starting', 'active', 'partial'}
                        and member.get('status') == 'joined' and member.get('owner') == activity_id)
        return True

    def act(state):
        call = state["call"]
        if (state["autonomy_epoch"] != agent._autonomy_epoch
                or not agent._should_act() or not agent._device_online()
                or getattr(agent, '_peer_game_id', None)):
            return {"status": "blocked", "call": None}
        name, args = call["name"], dict(call["args"])
        if call['id'] == state.get('emotion_step_id'):
            from cloud.agents.common.training.tools import prepare_training_application
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            from cloud.space.execution import ExecutionContext
            context = ExecutionContext('agent_auto', 'agent', False, 'main',
                                       'agent_autonomous', int(time.time() + 90))

            async def express():
                if not expression_current(state):
                    return {'result': 'cancelled', 'error': 'emotion_context_changed'}
                try:
                    prepared = await prepare_training_application(args, context)
                except ValueError as exc:
                    return {'result': 'rejected', 'error': str(exc)}
                if prepared['unit_id'] != agent._find_led_unit():
                    return {'result': 'rejected', 'error': 'training_target_mismatch'}
                return await run_training_behavior(prepared, context,
                    run_id=state['run_id'] + ':' + call['id'], agent=agent,
                    availability=lambda: expression_current(state))

            event(state, 'tool.dispatch', tool=name, params=args, tool_call_id=call['id'])
            result = asyncio.run(express())
            agent._last_reactive_tool_result = result
            step = {'step_id': call['id'], 'tool': name, 'params': args, 'result': result}
            event(state, 'tool.result', tool=name, step_id=call['id'], result=result,
                  status=result.get('result', 'unknown'))
            publish('agent_progress', agent_id=agent._find_led_unit(), scope='space',
                    space_id='main', source='autonomous', status=result.get('result', 'unknown'),
                    run_id=state['run_id'], step_id=call['id'], stage='observed', tool=name,
                    training_ref=args['teaching_id'], training_revision=args['revision'])
            return {'status': result.get('result', 'unknown'), 'call': None,
                    'steps': [*state.get('steps', []), step]}
        intent = state['sense'].get('training_intent')
        if intent:
            from cloud.agents.common.training.store import list_records
            from cloud.agents.common.training.catalog import catalog_for
            from cloud.cards.registry import get_registry
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            from cloud.esp32.tool_registry import PHYSICAL_ACTIONS
            from cloud.space.execution import ExecutionContext
            from cloud.agents.common.training import service
            unit_id = agent._find_led_unit()
            record = next((row for row in list_records(unit_id, space_id='main')
                           if row['teaching_id'] == intent['teaching_id']
                           and row['revision'] == intent['revision']), None)
            card = get_registry().get_card(unit_id)
            if record is None or card is None:
                return {'status': 'blocked', 'call': None}
            prepared = {'unit_id': unit_id, 'record': record, 'catalog': catalog_for(card),
                        'steps': record['definition']['steps'],
                        'training_ref': record['teaching_id'], 'training_revision': record['revision'],
                        'training_overrides': {}}
            trigger_event = intent.get('trigger_event')
            if trigger_event and not record['definition'].get('graph'):
                from cloud.agents.common.training.events import effective_action_params, repeated_event_effect
                current = (agent._state.actuator_snapshot().get(unit_id, {}).get('state') or {})
                try:
                    first = service.resolve_training_step(record, prepared['catalog'], 0, current)
                    effective = effective_action_params(card, first['action'], first['params'], current)
                    if not first.get('skip') and repeated_event_effect(
                            trigger_event, unit_id, first['action'], effective):
                        return {'status': 'blocked', 'call': None, 'steps': [
                            *state.get('steps', []), {'step_id': call['id'], 'tool': 'apply_training',
                                'params': {}, 'result': {'result': 'blocked', 'error': 'event_effect_cycle'}}]}
                except ValueError as exc:
                    return {'status': 'blocked', 'call': None, 'steps': [
                        *state.get('steps', []), {'step_id': call['id'], 'tool': 'apply_training',
                            'params': {}, 'result': {'result': 'blocked', 'error': str(exc)}}]}
                prepared.update(trigger_event=trigger_event, observation=trigger_event)
            response = state['sense'].get('response_selection')
            context = ExecutionContext('agent_auto', 'agent', False, 'main',
                'agent_autonomous', int(time.time()+180),
                trigger_ref=None if response else record['teaching_id'],
                trigger_revision=None if response else record['revision'],
                trigger_transition_id=None if response else intent['transition_id'],
                trigger_situation_confirmed=bool(intent.get('situation')) if not response else False,
                trigger_event=trigger_event,
                trigger_observation_id=trigger_event['id'] if trigger_event else None,
                goal_revision=intent.get('goal_revision', 0),
                response_policy_id=response['policy']['policy_id'] if response else None,
                response_policy_revision=response['policy']['revision'] if response else None)
            if response:
                prepared.update(response_policy_id=context.response_policy_id,
                                response_policy_revision=context.response_policy_revision)
            graph_run_id = None
            if intent.get('graph_resume'):
                from cloud.agents.common.training.graph_runtime import prepare_event_resume
                prepared, context, graph_run_id = prepare_event_resume(intent['graph_resume'], context)
            elif trigger_event:
                prepared.update(trigger_event=trigger_event, observation=trigger_event)
            result = asyncio.run(run_training_behavior(prepared, context,
                run_id=graph_run_id or state['run_id'] + ':' + call['id'], agent=agent,
                availability=lambda: state['autonomy_epoch'] == agent._autonomy_epoch
                                     and agent._device_online()))
            agent._last_reactive_tool_result = result
            receipts = [{'step_id': item['request_id'],
                         'tool': PHYSICAL_ACTIONS[item['action']]['tool'],
                         'params': {}, 'result': item['result']}
                        for item in result.get('steps', []) if item['action'] in PHYSICAL_ACTIONS]
            if result.get('result') != 'ok':
                receipts.append({'step_id': call['id'], 'tool': 'apply_training',
                                 'params': {}, 'result': result})
            return {'status': result.get('result', 'unknown'), 'call': None,
                    'steps': [*state.get('steps', []), *receipts]}
        if name in PHYSICAL and (not state["sense"].get("lighting_eligible")
                or any(step.get("tool") in PHYSICAL for step in state.get("steps", []))):
            event(state, "tool.result", tool=name, status="blocked",
                  result={"result": "blocked", "reason": "lighting_not_eligible"})
            return {"status": "blocked", "call": None}
        if name == "send_message" and not state["sense"].get("social_opportunity"):
            event(state, "tool.result", tool=name, status="blocked",
                  result={"result": "blocked", "reason": "social_discovery_required"})
            return {"status": "blocked", "call": None}
        if name == "request_peer_skill":
            args["request_id"] = call["id"]
        event(state, "tool.dispatch", tool=name, params=args, tool_call_id=call["id"])
        from cloud.agents.common.progress_facts import step_progress_facts
        basis = None
        reason, refs = args.get("decision_reason"), args.get("evidence_refs")
        if reason is not None or refs is not None:
            from cloud.agents.common.progress_facts import resolve_public_decision
            try:
                basis = resolve_public_decision(state.get("decision_space") or {}, reason, refs)
            except (ValueError, TypeError):
                # Optional display metadata cannot block an ordinary valid action.
                if name in PHYSICAL:
                    args.pop("decision_reason", None)
                    args.pop("evidence_refs", None)
                event(state, "decision.explanation_discarded", tool=name,
                      reason="invalid_public_metadata")
        step = {"step_id": call["id"], "tool_call_id": call["id"], "tool": name,
                "params": {key: value for key, value in args.items()
                           if key not in {"decision_reason", "evidence_refs"}},
                "model_turn": state.get("turns", 0),
                "sequence": state.get("turns", 0) * 10,
                "ts": time.time(), "result": None}
        if basis:
            step["decision_basis"] = basis
        if name in PHYSICAL:
            for index, stage in enumerate(("planned", "executing")):
                publish("agent_progress", agent_id=agent._find_led_unit(), scope="space",
                        space_id="main", source="autonomous", status=stage,
                        run_id=state["run_id"], stage=stage,
                        event_id=f"{state['run_id']}:{call['id']}:{stage}",
                        **{**step_progress_facts(step), "sequence": step["sequence"] + index})
        started = time.monotonic()
        if name in PHYSICAL:
            from cloud.esp32.physical_tasks import stable_task_id
            task_id = stable_task_id(agent._find_led_unit(), state["run_id"], call["id"])
            ok = agent._dispatch_tool(name, args, agent._find_led_unit(), task_id=task_id,
                                      decision_space=state.get("decision_space"))
        else:
            ok = agent._dispatch_tool(name, args, agent._find_led_unit())
        result = getattr(agent, "_last_reactive_tool_result", {"result": "unknown"})
        step["result"] = result
        event(state, "tool.result", tool=name, step_id=call["id"], result=result,
              status=result.get("result", "unknown"),
              duration_ms=round((time.monotonic() - started) * 1000))
        if name in PHYSICAL:
            publish("agent_progress", agent_id=agent._find_led_unit(), scope="space",
                    space_id="main", source="autonomous",
                    status=result.get("result", "unknown"), run_id=state["run_id"],
                    stage="observed",
                    event_id=f"{state['run_id']}:{call['id']}:observed",
                    **{**step_progress_facts(step), "sequence": step["sequence"] + 2})
        status = ("executing" if ok and result.get("result") == "ok"
                  else result.get("result", "error"))
        return {"steps": [*state.get("steps", []), step], "call": None,
                "status": status}

    def route_act(state):
        return "plan" if state["status"] == "executing" and not state.get('emotion_step_id') else "reply"

    def reply(state):
        opportunity = state['sense'].get('social_opportunity') or {}
        answer = public_reply_text(state.get('decision_text', ''))
        if state.get('emotion_step_id'):
            if not expression_current(state) or not agent._should_act():
                return {'reply': ''}
            if state.get('status') != 'ok':
                run = GraphRun(state['run_id'], 'agent_auto', answer, time.time() + 15,
                               agent_id=agent._find_led_unit(), status=state['status'],
                               steps=state.get('steps', []))
                answer = factual_fallback(run.agent_id, run.status, run)
            publish('agent_reply' if state.get('status') == 'ok' else 'reply_error',
                    agent_id=agent._find_led_unit(), scope='space',
                    space_id='main', source='autonomous', status=state['status'],
                    run_id=state['run_id'], text=answer, emotion=state.get('emotion', 'neutral'))
            return {'reply': answer}
        if (opportunity.get('kind') == 'activity_request'
                and not state.get('steps') and state.get('status') == 'ok'
                and valid_reply_format(answer)):
            from cloud.space.activity import get_activity_store
            activity = get_activity_store().current()
            activity_id = opportunity.get('activity_id')
            unit_id = agent._find_led_unit()
            member = ((activity or {}).get('devices') or {}).get(unit_id) or {}
            if (activity_id and activity and activity.get('activity_id') == activity_id
                    and activity.get('status') in {'starting', 'active', 'partial'}
                    and member.get('status') == 'joined' and member.get('owner') == activity_id
                    and state['autonomy_epoch'] == agent._autonomy_epoch
                    and agent._should_act() and agent._device_online()):
                answer = answer.strip()
                publish('agent_reply', agent_id=unit_id, scope='space', space_id='main',
                        source='autonomous', status='ok', run_id=state['run_id'], text=answer,
                        emotion=state.get('emotion', 'neutral'))
                event(state, 'reply.emitted', reply=answer, channel='space_sse', reply_kind='final')
                return {'reply': answer}
        physical = [s for s in state.get("steps", []) if s["tool"] in PHYSICAL]
        if (not physical or state["autonomy_epoch"] != agent._autonomy_epoch
                or not agent._should_act() or not agent._device_online()):
            return {"reply": ""}
        status = "ok" if all(s["result"].get("result") == "ok" for s in physical) else "partial"
        validation_status = state.get("status") if state.get("status") != "executing" else status
        from cloud.agents.common.autonomous_visibility import actionable_error
        from cloud.space.activity import get_activity_store
        activity = get_activity_store().current()
        unit_id = agent._find_led_unit()
        scope = (activity["activity_id"] if activity and
                 (activity.get("devices") or {}).get(unit_id, {}).get("owner") == activity["activity_id"]
                 else "lamp-reactive")
        completed = any((step.get("result") or {}).get("result") == "ok" for step in physical)
        error = next((code for step in reversed(physical)
                      if (code := actionable_error(step.get("result") or {}))), "")
        material_key = ("light", agent._stable_light_level or state["sense"].get("light_level"))
        if not agent._reply_gate.should_reply(scope, completed=completed,
                                              material_key=material_key, error=error):
            return {"reply": ""}
        from cloud.agents.lamp.personality.profile import get_profile
        run = GraphRun(state["run_id"], "", "自主调光时观察到：" + json.dumps(
            state["sense"], ensure_ascii=False, default=str), time.time() + 15,
            steps=physical, status=validation_status,
            agent_id=agent._find_led_unit(), origin_kind="agent_autonomous")
        prompt = persona_reply_prompt(run, get_profile()) + "\n" + REPLY_INSTRUCTIONS
        emotion = "neutral"
        reply_source = "persona_model"
        try:
            answer, emotion = parse_emotional_reply(model.invoke(reply_messages(prompt, run)).content)
            if not valid_reply_format(answer, run):
                raise ValueError("invalid_reply_format")
            answer = public_reply_text(answer)
        except Exception:
            answer = factual_fallback(agent._find_led_unit(), validation_status, run)
            emotion = "neutral"
            reply_source = "runtime"
        if (state["autonomy_epoch"] == agent._autonomy_epoch
                and agent._should_act() and agent._device_online()
                and agent._reply_gate.mark_replied(scope, completed=completed,
                                                   material_key=material_key, error=error)):
            publish("agent_reply" if reply_source != "runtime" else "reply_error",
                    agent_id=agent._find_led_unit(), scope="space",
                    space_id="main", source="autonomous", status=status,
                    run_id=state["run_id"], text=answer, emotion=emotion, reply_source=reply_source)
        return {"reply": answer, "emotion": emotion}

    def remember(state):
        if state['sense'].get('response_selection'):
            return {}
        if state.get("status") in {"error", "blocked", "rejected"}:
            return {}
        # Beliefs are the same bounded process-local observations as the old
        # listener; the Graph run ID prevents duplicate append on node replay.
        history = agent._belief_history
        if not any(item.get("run_id") == state["run_id"] for item in history):
            sense = state["sense"]
            completed = [step["tool"] for step in state.get("steps", [])
                         if (step.get("result") or {}).get("result") == "ok"]
            history.append({"run_id": state["run_id"], "ts": time.time(),
                            "context": f"light={sense.get('light_level')} sound={sense.get('sound_detected')} led={sense.get('led_state')}",
                            "actions": completed})
            if len(history) > 10:
                history.pop(0)
            agent._beliefs_since_summary += 1
        if agent._beliefs_since_summary >= 5:
            recent = history[-5:]
            lines = [f"{time.strftime('%H:%M', time.localtime(item['ts']))}: "
                     f"{item['context']} → {'、'.join(item['actions']) or '无动作'}"
                     for item in recent]
            prompt = role_messages("用一句话总结历史记录中实际出现的规律，20字以内。",
                                   "总结最近桌面空间记录的规律。", context={"records": lines})
            event(state, "model.request", stage="lamp_belief_summary", input=prompt)
            try:
                answer = model.invoke(prompt).content
                agent._belief_summary = str(answer).strip()[:100]
                event(state, "model.response", stage="lamp_belief_summary",
                      output=agent._belief_summary)
            except Exception as exc:
                event(state, "model.error", stage="lamp_belief_summary",
                      error=type(exc).__name__)
                agent._belief_summary = ""
            agent._beliefs_since_summary = 0
        return {}

    graph = StateGraph(ReactiveState)
    for name, node in (("gate", gate), ("select_training", select_training), ("plan", plan), ("act", act),
                       ("reply", reply), ("remember", remember)):
        graph.add_node(name, node)
    graph.add_edge(START, "gate")
    graph.add_conditional_edges("gate", route_gate, {"plan": "plan", "select_training": "select_training", END: END})
    graph.add_conditional_edges("select_training", route_plan, {"act": "act", "reply": "reply"})
    graph.add_conditional_edges("plan", route_plan, {"act": "act", "reply": "reply"})
    graph.add_conditional_edges("act", route_act, {"plan": "plan", "reply": "reply"})
    graph.add_edge("reply", "remember")
    graph.add_edge("remember", END)
    return graph.compile(checkpointer=checkpointer)


def run_reactive_event(agent, sense: dict, *, model=None, publish=None,
                       checkpointer=None, run_id: str | None = None,
                       autonomy_epoch: int | None = None) -> ReactiveState:
    """Invoke one isolated workflow with an event-specific thread ID."""
    run_id = run_id or "auto_" + uuid.uuid4().hex
    if checkpointer is None:
        from cloud.agents.common.checkpoint import FileCheckpointSaver
        checkpointer = FileCheckpointSaver()
    graph = build_reactive_graph(agent, model=model, publish=publish,
                                 checkpointer=checkpointer)
    thread_id = f"lamp-reactive:{run_id}"
    config = {"configurable": {"thread_id": thread_id}}
    lock = checkpointer.run_lock(thread_id) if hasattr(checkpointer, 'run_lock') else nullcontext()
    with lock:
        saved = checkpointer.get_tuple(config)
        values = saved.checkpoint.get('channel_values', {}) if saved else {}
        if values.get('run_id') == run_id:
            # A replay reads its original facts. Restarting an old autonomous
            # decision could repeat inference or dispatch a physical action
            # whose receipt was lost, even when its reply never reached UI.
            return {**{key: value for key, value in values.items()
                       if key in ReactiveState.__annotations__}, 'replayed': True}
        return graph.invoke({"sense": sense, "run_id": run_id,
                             "trace_id": "tr_" + uuid.uuid4().hex,
                             "autonomy_epoch": (agent._autonomy_epoch if autonomy_epoch is None
                                                else autonomy_epoch),
                             "steps": [], "turns": 0}, config)


def prepare_sensor_event(agent, event: dict, *, now: float | None = None) -> tuple[dict, tuple] | None:
    """Apply the listener's debounce, opportunity and material-change gates."""
    from cloud.agents.lamp.personality.behavior import settled_light_level
    from cloud.agents.lamp.personality.profile import get_profile
    from cloud.peers.gateway import list_visible_peers
    from cloud.peers.social import activity_peers
    from cloud.space.context import get_space_context

    now = time.time() if now is None else now
    if (not agent._should_act() or not agent._device_online()
            or getattr(agent, '_peer_game_id', None)):
        return None
    if (event.get('eligible_at_arrival') is False or
            event.get('autonomy_epoch', agent._autonomy_epoch) != agent._autonomy_epoch):
        return None
    if event.get("enqueue_ts", now) < getattr(agent, "_autonomy_since", 0):
        return None
    from cloud.space.user_goals import get_goal_registry
    revision = event.get('goal_revision', get_goal_registry().current()['revision'])
    if type(revision) is not int or revision < 0 or not get_goal_registry().is_current(revision):
        return None
    unit = str(event.get("unit_id") or "")
    shared = event.get('trigger_event') if event.get('kind') == 'training_event' else None
    if event.get('kind') == 'training_event':
        from cloud.agents.common.training.events import SHARED_EVENT_IDS, event_cause
        if (not isinstance(shared, dict) or shared.get('id') not in SHARED_EVENT_IDS - {'peer.message'}
                or shared.get('source_unit_id') == agent._find_led_unit()
                or not isinstance(shared.get('source_unit_id'), str) or not shared['source_unit_id']
                or not isinstance(shared.get('event_id'), str) or not shared['event_id']
                or type(shared.get('ts')) not in (int, float) or not math.isfinite(shared['ts'])
                or not isinstance(shared.get('values'), dict)
                or type(shared.get('deadline')) not in (int, float)
                or not math.isfinite(shared['deadline']) or shared['deadline'] <= now):
            return None
        if shared['id'] == 'system.timer' and (
                shared.get('source_unit_id') != 'system'
                or shared.get('target_unit_id') != agent._find_led_unit()
                or not ((isinstance(shared.get('response_policy_id'), str) and shared['response_policy_id']
                         and type(shared.get('response_policy_revision')) is int
                         and shared['response_policy_revision'] >= 1)
                        or (isinstance(shared.get('teaching_id'), str) and shared['teaching_id']
                            and type(shared.get('teaching_revision')) is int and shared['teaching_revision'] >= 1))):
            return None
        try:
            shared = event_cause(shared)
        except ValueError:
            return None
        revision = shared.get('goal_revision', revision)
        if type(revision) is not int or revision < 0 or not get_goal_registry().is_current(revision):
            return None
        shared['goal_revision'] = revision
        unit = str(shared.get('source_unit_id') or '')
    last_events = getattr(agent, "_graph_last_event_ts", None)
    if last_events is None:
        last_events = agent._graph_last_event_ts = {}
    sense = agent._sense()
    if sense is None:
        return None
    sense = dict(sense)
    sense['goal_revision'] = revision
    observation = shared
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    sensor_event = not shared and event.get('event_kind', 'event') == 'event'
    if sensor_event and unit.endswith("_sound") and payload.get("detected") is True:
        observation = {"id": "sensor.sound_detected", "values": {"detected": True},
                       "source": unit, "ts": payload.get("ts", 0)}
    elif (sensor_event and unit.endswith("_light")
          and payload.get("level") in {'BRIGHT', 'NORMAL', 'DIM', 'DARK'}):
        observation = {"id": "sensor.light_changed", "values": {"level": payload["level"]},
                       "source": unit, "ts": payload.get("ts", 0)}
    preserved_since = getattr(agent, '_game_output_preserved_since', None)
    if preserved_since is not None and observation and not shared:
        from cloud.space.freshness import state_observed_at
        observed_at = state_observed_at({'ts': observation['ts']}, now)
        freshness_s = 5 if observation['id'] == 'sensor.sound_detected' else 90
        fresh_after_game = (observed_at is not None and observed_at > preserved_since
                            and 0 <= now - observed_at <= freshness_s)
    else:
        fresh_after_game = False
    if (preserved_since is not None and observation
            and fresh_after_game
            and event.get('enqueue_ts', 0) > preserved_since
            and (observation['id'] == 'sensor.sound_detected'
                 or sense.get('light_available'))):
        agent._game_output_preserved_since = None
        preserved_since = None
    if preserved_since is not None and not shared:
        observation = None
    intent = None
    candidates = []
    response = None
    if observation:
        from cloud.agents.common.training.catalog import catalog_for
        from cloud.agents.common.training.policy import training_event_candidates
        from cloud.agents.common.training.store import list_records
        from cloud.agents.common.training.service import load_runtime
        from cloud.cards.registry import get_registry
        card = get_registry().get_card(agent._find_led_unit())
        received = (agent._state.actuator_snapshot().get(agent._find_led_unit(), {}).get('state') or {})
        ts = observation['ts']
        event_id = (shared['event_id'] if shared else
                    '%s:%s:%s' % (unit, ts, json.dumps(observation['values'], sort_keys=True)))
        seen = getattr(agent, '_training_seen_events', None)
        if seen is None:
            seen = agent._training_seen_events = set()
        if event_id in seen:
            return None
        if card:
            from cloud.space.execution import ExecutionContext
            load_runtime(card, ExecutionContext('agent_auto', 'agent', False, 'main', 'agent_autonomous'))
            from cloud.agents.common.training.responses.runtime import prepare_response
            from cloud.agents.common.training.responses.service import list_policies
            records = list_records(agent._find_led_unit(), space_id='main')
            facts = {'state': received, 'state_fresh': type(received.get('_received_at')) in (int, float)
                     and 0 <= now - received['_received_at'] <= 30}
            occurrence = {**observation, 'event_id': event_id,
                          'deadline': shared['deadline'] if shared else ts + 5,
                          'goal_revision': revision}
            response = prepare_response(occurrence, list_policies(agent._find_led_unit(), space_id='main'),
                                        records, catalog_for(card), facts, now=now)
            from cloud.agents.common.training.graph_runtime import active_event_intent
            internal = active_event_intent(agent._find_led_unit(), occurrence,
                {**received, 'connected': card.get('online') is True})
            if internal is not None:
                if internal.get('replayed'):
                    return None
                candidates = [{'teaching_id': internal['state']['reference'],
                    'revision': internal['state']['revision'], 'transition_id': None,
                    'event_id': event_id, 'graph_resume': internal, 'trigger_event': occurrence}]
                response = {'matched': False}
            elif response['matched']:
                sense['response_selection'] = response
                sense['trigger_event'] = occurrence
                candidates = response['candidates']
            else:
                candidates = training_event_candidates({**observation, 'event_id': event_id},
                    records, catalog_for(card), facts, now=now)
        if candidates or response and response['matched']:
            seen.add(event_id)
            if len(seen) > 256:
                seen.clear()
                seen.add(event_id)
            if shared:
                # Bind the original occurrence before projecting candidates;
                # its causal chain is required by the executor's cycle guard.
                sense['trigger_event'] = shared
            candidates = [{**item, 'deadline': shared['deadline'] if shared else ts + 5,
                           'autonomy_epoch': agent._autonomy_epoch, 'goal_revision': revision,
                           **({'trigger_event': sense['trigger_event']}
                              if sense.get('trigger_event') else {})}
                          for item in candidates]
            if response and response['matched']:
                response['candidates'] = candidates
            sense['training_candidates'] = candidates
            if shared:
                sense['trigger_event'] = shared
                sense['event_source_unit_id'] = shared['source_unit_id']
            if len(candidates) == 1 and not (response and response['matched']):
                intent = sense['training_intent'] = candidates[0]
            if observation['id'] == 'sensor.light_changed':
                # The edge already confirmed this category. A teaching owns
                # this observation; delayed ordinary settling must not treat
                # the same change as a second autonomous lighting opportunity.
                level = observation['values']['level']
                agent._stable_light_level = level
                agent._last_light_level = level
                agent._pending_light_level = ''
                agent._pending_light_since = 0.0
    if shared and not candidates and not (response and response['matched']):
        # A shared fact is a teaching opportunity, never a second ambient
        # lighting or social decision when no confirmed rule applies.
        return None
    if not candidates and not (response and response['matched']) and unit and now - last_events.get(unit, 0) < 5:
        return None
    if unit:
        last_events[unit] = now
    profile = get_profile()
    stable_level = (observation['values']['level']
        if candidates and observation['id'] == 'sensor.light_changed' else settled_light_level(
            agent, sense["light_level"], now,
            profile["traits"]["adjustment_sensitivity"]))
    # A separate peer or teaching event can also wake the graph. Give it the
    # settled category so a transient level does not become a lighting goal.
    sense["light_level"] = stable_level
    sense["settled_light_level"] = stable_level
    sense["proactive_hints"] = agent._check_proactive(sense)
    if (sense.get("light_available") and stable_level != "UNKNOWN"
            and getattr(agent, "_autonomy_light_missing", False)):
        sense["proactive_hints"].append("light_recovered")
    agent._autonomy_light_missing = not sense.get("light_available", False)
    # Entering reactive mode is only a baseline observation. A lighting action
    # needs a subsequent material trigger and a fresh light reading.
    sense["lighting_eligible"] = bool(candidates or
                                      sense.get("light_available") and sense["proactive_hints"])
    if preserved_since is not None:
        # Timers, peer presence and our own LED state can still drive social
        # decisions, but cannot turn a game's confirmed OFF result back on.
        sense['lighting_eligible'] = False
    space = get_space_context(agent._find_led_unit(), state=agent._state)
    activity, eligible = activity_peers(agent._find_led_unit(), space["peers"])
    activity_wakeup = event.get('kind') == 'activity_started'
    if activity_wakeup and (not activity or event.get('activity_id') != activity['activity_id']):
        return None
    from cloud.peers.games.base import game_invitation_block_reason
    readiness = {}
    if activity:
        for peer in eligible:
            reason = game_invitation_block_reason(
                activity['activity_id'], agent._find_led_unit(), peer['unit_id'])
            readiness[peer['unit_id']] = {'ready': reason is None, 'reason': reason}
    sense['game_readiness'] = readiness
    idle_ready = any(item['ready'] for item in readiness.values())
    opportunity = agent._social_state.opportunity(
        activity, eligible, space["recent_discoveries"],
        profile["traits"]["social_initiative"], unit_id=agent._find_led_unit(),
        idle_ready=idle_ready, now=now)
    if opportunity:
        sense["social_opportunity"] = opportunity
    rule_sig = (sense.get('trigger_event') or {}).get('event_id') or (candidates[0]['event_id'] if candidates else None)
    try:
        peers = list_visible_peers(agent._find_led_unit())
    except Exception:
        peers = []
    peer_sig = tuple((peer.get("unit_id"), peer.get("online"),
                      peer.get("device_connected"))
                     for peer in peers)
    signature = (
        profile["revision"], stable_level, sense["time_period"],
        rule_sig, peer_sig, tuple(sense["proactive_hints"]),
        (opportunity["kind"], tuple(opportunity["event_ids"]), int(now // 300))
        if opportunity else None,
    )
    new_activity_request = (activity_wakeup and opportunity
                            and opportunity.get('kind') == 'activity_request')
    if not candidates and not (response and response['matched']) and (signature == agent._last_reason_sig
                           or now - agent._last_reason_ts < 10 and not new_activity_request):
        return None
    return sense, signature


def run_reactive_sensor_event(agent, event: dict, *, now: float | None = None,
                              **kwargs) -> ReactiveState | None:
    """Process one listener observation through the lamp's sensor Graph."""
    # An explicit behavior also listens in manual mode. Its own original
    # execution wrapper retains the origin's mode/hold/epoch gates; global
    # reactive eligibility must not discard its internal events beforehand.
    from cloud.agents.common.training.graph_runtime import active_event_intent, prepare_event_resume
    observed = event.get('trigger_event') if event.get('kind') == 'training_event' else None
    if observed is None and event.get('event_kind', 'event') == 'event':
        unit, payload = str(event.get('unit_id', '')), event.get('payload') or {}
        if unit.endswith('_sound') and payload.get('detected') is True:
            observed = {'id': 'sensor.sound_detected', 'values': {'detected': True}, 'ts': payload.get('ts', 0)}
        elif unit.endswith('_light') and payload.get('level') in {'BRIGHT', 'NORMAL', 'DIM', 'DARK'}:
            observed = {'id': 'sensor.light_changed', 'values': {'level': payload['level']}, 'ts': payload.get('ts', 0)}
    if (isinstance(observed, dict) and agent._device_online()
            and not getattr(agent, '_peer_game_id', None)
            and event.get('autonomy_epoch', agent._autonomy_epoch) == agent._autonomy_epoch):
        from cloud.space.execution import ExecutionContext
        from cloud.space.user_goals import get_goal_registry
        occurrence = {**observed, 'event_id': observed.get('event_id') or '%s:%s:%s' % (
            event.get('unit_id', ''), observed['ts'], json.dumps(observed['values'], sort_keys=True)),
            'deadline': observed.get('deadline', observed['ts'] + 5),
            'goal_revision': observed.get('goal_revision', event.get('goal_revision', get_goal_registry().current()['revision']))}
        uid = agent._find_led_unit()
        current = agent._state.actuator_snapshot().get(uid, {}).get('state') or {}
        internal = active_event_intent(uid, occurrence, {**current, 'connected': True})
        if internal is not None:
            if internal.get('replayed'):
                return {'status': 'ok', 'replayed': True, 'steps': [], 'sense': {}}
            incoming = ExecutionContext('agent_auto', 'visitor', False, origin_kind='agent_autonomous',
                expires_at=int(time.time() + 180), goal_revision=occurrence['goal_revision'])
            prepared, restored, graph_run_id = prepare_event_resume(internal, incoming)
            from cloud.agents.lamp.workflows.runtime import run_training_behavior
            result = asyncio.run(run_training_behavior(prepared, restored, run_id=graph_run_id, agent=agent))
            agent._last_reactive_tool_result = result
            return {'status': result['result'], 'run_id': graph_run_id,
                    'steps': result.get('steps', []), 'sense': {}, 'behavior_result': result}
    autonomy_epoch = agent._autonomy_epoch
    prepared = prepare_sensor_event(agent, event, now=now)
    if prepared is None:
        return None
    sense, signature = prepared
    occurrence = sense.get('trigger_event')
    if occurrence:
        kwargs.setdefault('run_id', 'shared_' + sha256(
            (agent._find_led_unit() + '\0' + occurrence['event_id']).encode()).hexdigest())
    agent._last_reason_ts = time.time() if now is None else now
    from cloud.space.execution import ExecutionContext, use_context
    context = ExecutionContext('agent_auto', 'agent', False, 'main', 'agent_autonomous',
                               int(time.time() + 180), goal_revision=sense.get('goal_revision', 0),
                               trigger_event=occurrence)
    with use_context(context):
        result = run_reactive_event(agent, sense, autonomy_epoch=autonomy_epoch, **kwargs)
    if autonomy_epoch != agent._autonomy_epoch:
        return result
    intent = result.get('sense', sense).get('training_intent')
    if intent and not result.get('steps'):
        from cloud.agents.common.training.service import _emit
        reason = ('event_expired' if time.time() >= intent['deadline'] else
                  'autonomy_unavailable' if not agent._should_act() else 'model_declined')
        _emit('training.applied', space_id='main', unit_id=agent._find_led_unit(),
              teaching_id=intent['teaching_id'], revision=intent['revision'],
              transition_id=intent['transition_id'], status='blocked', reasons=[{'code': reason}])
    opportunity = sense.get("social_opportunity")
    if result.get("status") != "error":
        sent = any(step.get("tool") == "send_message" and
                   (step.get("result") or {}).get("result") == "accepted"
                   for step in result.get("steps") or [])
        if opportunity and (sent or (opportunity.get('kind') == 'activity_request'
                                     and result.get('status') == 'ok'
                                     and not result.get('steps'))):
            agent._social_state.evaluated(opportunity)
        # A physical action can finish this short Graph run before its social
        # choice. Keep the opportunity pending for the next sensor event.
        if not opportunity or sent or not result.get("steps"):
            agent._last_reason_sig = signature
    return result
