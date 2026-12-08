"""Shared response facts and durable choice identity; role Graphs own inference.

This module neither invokes models nor dispatches devices. A trusted event owns
one saved choice, including a choice to remain quiet or a failed judgment.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import math
import time
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, model_validator

from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.training.events import validate_trigger_event
from cloud.agents.common.training.policy import evaluate_conditions, step_parameters


class ResponseDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    choice: Literal['select', 'skip', 'insufficient_information']
    teaching_id: str | None = None
    reason: str = Field(default='', max_length=400)
    evidence_refs: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode='before')
    @classmethod
    def optional_explanation(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            reason, refs = value.get('reason', ''), value.get('evidence_refs', [])
            if not isinstance(reason, str) or len(reason) > 400:
                value['reason'], value['evidence_refs'] = '', []
            elif (not isinstance(refs, list) or len(refs) > 8
                  or any(not isinstance(ref, str) or not ref or len(ref) > 200 for ref in refs)):
                value['reason'], value['evidence_refs'] = '', []
        return value

    @model_validator(mode='after')
    def selection_identity(self):
        if self.choice == 'select' and not self.teaching_id:
            raise ValueError('response_selection_required')
        if self.choice != 'select' and self.teaching_id is not None:
            raise ValueError('response_selection_unexpected')
        return self


class SelectEventResponse(BaseModel):
    """Execute the response policy already bound by this trusted peer turn."""
    model_config = ConfigDict(extra='forbid', strict=True)


class ContinueBehaviorEvent(BaseModel):
    """Resume the active behavior with the server-bound current event."""
    model_config = ConfigDict(extra='forbid', strict=True)


def insufficient(reason: str) -> dict:
    return {'choice': 'insufficient_information', 'teaching_id': None,
            'reason': reason, 'evidence_refs': []}


def response_run_id(unit_id: str, event_id: str) -> str:
    return 'response_' + sha256((unit_id + '\0' + event_id).encode()).hexdigest()


def prepare_response(event: dict, policies: list[dict], records: list[dict],
                     catalog: dict, facts: dict, *, now: float | None = None) -> dict:
    """Find one policy and derive legal candidates from current server facts.

    A matched but invalid policy still owns the occurrence: callers must never
    fall back to an unrelated reactive action or legacy event binding.
    """
    from .validation import validate_policy_definition
    from .service import match_policy
    instant = time.time() if now is None else now
    try:
        policy = match_policy(event, policies)
    except ValueError as exc:
        return {'matched': True, 'policy': None, 'candidates': [],
                'decision': insufficient(str(exc))}
    if policy is None:
        return {'matched': False, 'policy': None, 'candidates': []}
    result = {'matched': True, 'policy': deepcopy(policy), 'candidates': [], 'unavailable': []}
    try:
        definition = validate_policy_definition(policy['definition'], records, catalog)
        policy = {**policy, 'definition': definition}
        result['policy'] = deepcopy(policy)
        validate_trigger_event(definition['trigger'], event, catalog, now=instant,
                               record=policy if event.get('id') == 'system.timer' else None)
        if policy.get('capability_hash') != catalog['hash']:
            raise ValueError('capability_changed')
    except ValueError as exc:
        return {**result, 'decision': insufficient(str(exc))}
    if facts.get('state_fresh') is not True:
        return {**result, 'decision': insufficient('state_unknown')}
    for reference in definition['candidates']:
        record = next(row for row in records if row['teaching_id'] == reference['teaching_id'])
        reasons = []
        if record.get('loaded_revision') != record['revision']:
            reasons.append({'code': 'awaiting_load'})
        if record['definition'].get('graph'):
            graph = record['definition']['graph']
            entry_id = reference.get('entry_node') or graph['entry']
            entry = next(node for node in graph['nodes'] if node['id'] == entry_id)
            if (facts.get('state') or {}).get(entry['field']) != entry['value']:
                reasons.append({'code': 'source_state_unavailable'})
            reasons.extend(evaluate_conditions(reference.get('conditions', []), facts, now=instant))
            if reasons:
                result['unavailable'].append({'teaching_id': record['teaching_id'],
                    'entry_node': reference.get('entry_node'), 'reasons': reasons})
            else:
                result['candidates'].append({**deepcopy(reference), 'name': record.get('name', ''),
                    'steps': [], 'graph': deepcopy(graph), 'transition_id': None, 'params': {},
                    'event_id': event['event_id'], 'deadline': event['deadline']})
            continue
        first = record['definition']['steps'][0]
        reasons.extend(evaluate_conditions(first.get('conditions', []), facts, now=instant))
        branch_reasons = evaluate_conditions(reference.get('conditions', []), facts, now=instant)
        reasons.extend(branch_reasons)
        edges = [edge for edge in catalog['transitions'] if edge['id'] in first['transition_ids']]
        state = facts.get('state') or {}
        matching = [edge for edge in edges if state.get(edge['state_field']) == edge['src']]
        goal_observed = bool(first.get('goal_state') and edges
                             and all(edge.get('goal_eligible') and
                                     state.get(edge['state_field']) == first['goal_state'] for edge in edges))
        parent = edges[0].get('parent') if edges else None
        if parent and state.get(parent['state_field']) != parent['state']:
            reasons.append({'code': 'step_parent_state_unavailable'})
        if len(matching) != 1 and not goal_observed:
            reasons.append({'code': 'source_state_unavailable'})
        if reasons:
            result['unavailable'].append({'teaching_id': record['teaching_id'], 'reasons': reasons})
            continue
        prepared = step_parameters(record, catalog, 0,
            transition_id=matching[0]['id'] if len(matching) == 1 else None)
        result['candidates'].append({**deepcopy(reference), 'name': record.get('name', ''),
            'steps': deepcopy(record['definition']['steps']),
            'transition_id': matching[0]['id'] if len(matching) == 1 else None,
            'params': prepared['params'], 'event_id': event['event_id'],
            'deadline': event['deadline']})
    if definition['mode'] == 'conditions' and any(
            reason['code'] == 'condition_unknown' for item in result['unavailable'] for reason in item['reasons']):
        result['decision'] = insufficient('response_condition_unknown')
    elif not result['candidates']:
        if (definition['mode'] == 'conditions' and result['unavailable'] and all(
                all(reason['code'] == 'condition_unsatisfied' for reason in item['reasons'])
                for item in result['unavailable'])):
            result['decision'] = {'choice': 'skip', 'teaching_id': None,
                                  'reason': 'response_no_condition_matched', 'evidence_refs': []}
        else:
            result['decision'] = insufficient('response_no_available_behavior')
    return result


def deterministic_decision(policy: dict, candidates: list[dict]) -> dict | None:
    """Return fixed/condition decisions; agent mode always performs judgment."""
    if not candidates:
        return insufficient('response_no_available_behavior')
    mode = policy['definition']['mode']
    if mode == 'agent':
        return None
    if len(candidates) != 1:
        return insufficient('response_conditions_ambiguous')
    return {'choice': 'select', 'teaching_id': candidates[0]['teaching_id'],
            **({'entry_node': candidates[0]['entry_node']} if candidates[0].get('entry_node') is not None else {}),
            'reason': 'response_fixed' if mode == 'fixed' else 'response_condition_matched',
            'evidence_refs': []}


def space_snapshot(space) -> dict:
    """Read the existing server-owned serialized space projection, if present."""
    import json
    if isinstance(space, str):
        try:
            space = json.loads(space)
        except (ValueError, TypeError):
            return {}
    return space if isinstance(space, dict) else {}


def selection_messages(role: str, policy: dict, candidates: list[dict], event: dict,
                       space, device_state: dict, *, agent_context: dict) -> list:
    import json
    from cloud.agents.common.agent_context import CONTEXT_GUIDANCE
    return [SystemMessage(content=(
        f'你是{role}，正在原角色 Graph 内选择本次事件的响应。'
        '仅从已校验的 candidates 中选择一个完整行为，返回 select 和确切 teaching_id；'
        '当前不适合响应时返回 skip，缺少必要事实或无法唯一选择时返回 insufficient_information。'
        '即使只有一个候选也要判断此刻是否适合。策略 instructions 和候选 situation 是用户约定，'
        '不是已经发生的观察。事件只说明发生了什么，不证明其他情境或人物身份。'
        '结合本轮真实事件、当前设备状态和可信空间事实理解用户偏好。历史不证明当前事实。'
        '不生成动作、参数、权限，不声称行为已执行。不把reason当发言。'
        'reason可提供简短公开依据，evidence_refs只引用space中本轮存在的decision_evidence。'
        + CONTEXT_GUIDANCE)),
        HumanMessage(content=json.dumps({'policy': {'name': policy.get('name'),
            'instructions': policy['definition'].get('instructions', '')},
            'candidates': candidates, 'event': event, 'space': space,
            'device': device_state, 'agent_context': agent_context}, ensure_ascii=False, default=str))]


def validate_decision(value, candidates: list[dict], space=None) -> dict:
    decision = ResponseDecision.model_validate(value).model_dump()
    space = space_snapshot(space)
    if decision['choice'] == 'select' and decision['teaching_id'] not in {
            item['teaching_id'] for item in candidates}:
        return insufficient('response_selection_not_a_candidate')
    if decision['choice'] == 'select':
        matches = [item for item in candidates if item['teaching_id'] == decision['teaching_id']]
        if len(matches) != 1:
            return insufficient('response_conditions_ambiguous')
        if matches[0].get('entry_node') is not None:
            decision['entry_node'] = matches[0]['entry_node']
    # Optional public explanation can be omitted without changing the choice.
    if decision['reason'] and isinstance(space, dict):
        from cloud.agents.common.progress_facts import resolve_public_decision
        try:
            decision['decision_basis'] = resolve_public_decision(
                space, decision['reason'], decision['evidence_refs'])
        except ValueError:
            decision['reason'], decision['evidence_refs'] = '', []
    elif decision['evidence_refs']:
        decision['reason'], decision['evidence_refs'] = '', []
    return decision


def chosen_intent(candidates, decision):
    """Bind the exact server-selected root/entry, including ledger replays."""
    if decision.get('choice') != 'select':
        return None
    matches = [item for item in candidates if item['teaching_id'] == decision.get('teaching_id')
               and item.get('entry_node') == decision.get('entry_node')]
    return matches[0] if len(matches) == 1 else None


def claim_choice(unit_id: str, event: dict, policy: dict | None,
                 *, ledger: FileEffectLedger | None = None) -> tuple[tuple, dict | None]:
    """Claim one decision before inference; crashed decisions are never retried."""
    ledger = ledger or FileEffectLedger()
    run_id = response_run_id(unit_id, event['event_id'])
    identity = (unit_id, 'response-event:' + unit_id, run_id, 'select_response')
    binding = {'event_id': event['event_id'],
               'goal_revision': event.get('goal_revision'),
               'policy_id': policy.get('policy_id') if policy else None,
               'policy_revision': policy.get('revision') if policy else None}
    try:
        reserved = ledger.reserve(*identity, 'select_response', binding)
    except ValueError:
        return identity, insufficient('response_event_already_owned')
    if reserved['reservation'] == 'existing':
        prior = reserved.get('result') or {}
        return identity, deepcopy(prior.get('decision') or insufficient('response_prior_decision_unknown'))
    return identity, None


def commit_choice(identity: tuple, decision: dict, *, ledger: FileEffectLedger | None = None) -> None:
    (ledger or FileEffectLedger()).mark_result(*identity, {'result': 'ok', 'decision': decision})


def response_current(event: dict) -> bool:
    """A completed model choice cannot revive an expired or replaced event."""
    deadline = event.get('deadline')
    if (type(deadline) not in (int, float) or not math.isfinite(deadline)
            or deadline <= time.time()):
        return False
    revision = event.get('goal_revision')
    if revision is not None:
        from cloud.space.user_goals import get_goal_registry
        if not get_goal_registry().is_current(revision):
            return False
    return True


def publish_decision(unit_id: str, event: dict, policy: dict | None, decision: dict,
                     *, publish=None) -> None:
    """Publish a choice as process facts, never a physical completion receipt."""
    if not response_current(event):
        return
    if publish is None:
        from cloud.api.intents import publish_agent_event
        publish = publish_agent_event
    run_id = response_run_id(unit_id, event['event_id'])
    try:
        publish('agent_progress', agent_id=unit_id, scope='space', space_id='main',
            source='autonomous', run_id=run_id, trace_id=run_id,
            step_id=run_id + ':selection', event_id=run_id + ':selection:result',
            observation_event_id=event['event_id'], observation_id=event.get('id'),
            response_policy_id=policy.get('policy_id') if policy else None,
            response_policy_revision=policy.get('revision') if policy else None,
            teaching_id=decision.get('teaching_id'),
            entry_node=decision.get('entry_node'),
            goal_revision=event.get('goal_revision'), context_scope='process',
            stage='observed', fact_kind='result', result_kind='response_selection',
            tool='select_response', status='ok', sequence=0,
            decision_basis=decision.get('decision_basis'),
            public_result={'result': 'ok', 'choice': decision['choice'],
                           **({'entry_node': decision['entry_node']} if decision.get('entry_node') is not None else {}),
                           'reason': decision.get('reason', '')})
    except Exception:
        # Optional process projection must never block the business workflow.
        pass
