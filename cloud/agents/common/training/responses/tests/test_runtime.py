"""Response choice is bounded by facts, role ownership and durable event identity."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import time

import pytest

from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.runtime import (
    ResponseDecision, claim_choice, commit_choice, prepare_response, validate_decision, publish_decision,
)
from cloud.agents.common.training.responses.tests.test_service import policy_env
from cloud.agents.go2.workflows.free_explore import build_motivation_graph, select_response as go2_select
from cloud.agents.lamp.workflows.reactive import select_response as lamp_select


@pytest.fixture
def ready_response(policy_env, monkeypatch, tmp_path):
    for name in ('SSM_USER_GOALS_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_RUN_INDEX_DIR', 'SPACE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr('cloud.api.intents.publish_agent_event', lambda *_a, **_k: {})
    env = policy_env
    env.policy = service.save(env.payload, env.session)['policy']
    for record in env.records:
        record['loaded_revision'] = record['revision']
    env.facts = {'state': {'body_state': 'idle'}, 'state_fresh': True}
    env.prepare = lambda **patch: prepare_response(
        patch.get('event', env.event), patch.get('policies', [env.policy]),
        patch.get('records', env.records), env.catalog,
        patch.get('facts', env.facts), now=time.time())
    return env


def test_preparation_preserves_candidates_and_blocks_stale_or_unloaded_facts(ready_response):
    env = ready_response
    response = env.prepare()
    assert response['matched'] is True
    assert {row['teaching_id'] for row in response['candidates']} == {
        row['teaching_id'] for row in env.records}
    assert env.prepare(facts={**env.facts, 'state_fresh': False})['decision']['choice'] == 'insufficient_information'
    unloaded = deepcopy(env.records)
    for record in unloaded:
        record['loaded_revision'] = None
    blocked = env.prepare(records=unloaded)
    assert not blocked['candidates']
    assert blocked['unavailable'][0]['reasons'][0]['code'] == 'awaiting_load'
    assert blocked['decision']['choice'] == 'insufficient_information'


def test_invalid_matched_policy_cannot_fall_back_to_ordinary_reactive_action(ready_response):
    env = ready_response
    records = deepcopy(env.records)
    records[0]['desired_status'] = 'disabled'
    result = env.prepare(records=records)
    assert result['matched'] is True
    assert result['decision']['choice'] == 'insufficient_information'
    conflicting = {**env.policy, 'policy_id': 'other'}
    result = env.prepare(policies=[env.policy, conflicting])
    assert result['matched'] and result['decision']['reason'] == 'response_policy_conflict'


def test_conditions_keep_unknown_distinct_from_a_false_branch(ready_response):
    env = ready_response
    policy = deepcopy(env.policy)
    policy['definition'].update(mode='conditions', instructions='')
    for candidate, value in zip(policy['definition']['candidates'], ['idle', 'active']):
        candidate['conditions'] = [{'field': 'body_state', 'op': 'eq', 'value': value}]
    result = env.prepare(policies=[policy])
    assert len(result['candidates']) == 1
    assert result['candidates'][0]['conditions'][0]['value'] == 'idle'
    unknown = env.prepare(policies=[policy], facts={'state': {}, 'state_fresh': True})
    assert unknown['decision']['reason'] == 'response_condition_unknown'


class StructuredModel:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def with_structured_output(self, schema, *, method):
        assert schema is ResponseDecision and method == 'function_calling'
        return self

    def invoke(self, messages):
        self.calls += 1
        return self.answer

    async def ainvoke(self, messages):
        return self.invoke(messages)


@pytest.mark.asyncio
async def test_single_agent_candidate_still_judged_and_can_remain_quiet(ready_response):
    env = ready_response
    candidates = env.prepare()['candidates'][:1]
    for chooser in (go2_select, lamp_select):
        model = StructuredModel({'choice': 'skip', 'reason': '当前需要安静'})
        args = (env.policy, candidates, env.event, {}, env.facts['state'])
        decision = await chooser(*args, model=model) if chooser is go2_select else chooser(*args, model=model)
        assert decision['choice'] == 'skip' and decision['teaching_id'] is None
        assert model.calls == 1


@pytest.mark.asyncio
async def test_role_choice_never_selects_invented_behavior(ready_response):
    env = ready_response
    decision = await go2_select(env.policy, env.prepare()['candidates'], env.event, {}, env.facts['state'],
        model=StructuredModel({'choice': 'select', 'teaching_id': 'invented'}))
    assert decision['choice'] == 'insufficient_information'
    assert decision['reason'] == 'response_selection_not_a_candidate'


@pytest.mark.parametrize('metadata', [
    {'reason': 'x' * 401}, {'reason': {'not': 'text'}},
    {'evidence_refs': ['x'] * 9}, {'evidence_refs': [None]},
])
def test_invalid_optional_explanation_does_not_discard_a_valid_choice(ready_response, metadata):
    candidates = ready_response.prepare()['candidates']
    result = validate_decision({'choice': 'select', 'teaching_id': candidates[0]['teaching_id'],
                                **metadata}, candidates)
    assert result['choice'] == 'select' and result['reason'] == '' and result['evidence_refs'] == []


def test_choice_survives_replay_and_interrupted_inference_is_not_retried(ready_response, tmp_path):
    env = ready_response
    ledger = FileEffectLedger(tmp_path / 'effects')
    identity, prior = claim_choice(env.card['unit_id'], env.event, env.policy, ledger=ledger)
    assert prior is None
    _, lost = claim_choice(env.card['unit_id'], env.event, env.policy, ledger=ledger)
    assert lost['reason'] == 'response_prior_decision_unknown'
    decision = {'choice': 'skip', 'teaching_id': None, 'reason': 'quiet', 'evidence_refs': []}
    commit_choice(identity, decision, ledger=ledger)
    _, replayed = claim_choice(env.card['unit_id'], env.event, env.policy, ledger=ledger)
    assert replayed == decision
    _, changed = claim_choice(env.card['unit_id'], env.event, {**env.policy, 'revision': 2}, ledger=ledger)
    assert changed['reason'] == 'response_event_already_owned'


@pytest.mark.asyncio
async def test_existing_go2_graph_owns_response_choice_once(ready_response, monkeypatch, tmp_path):
    env = ready_response
    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    response = env.prepare()
    model = StructuredModel({'choice': 'select', 'teaching_id': response['candidates'][1]['teaching_id']})
    graph = build_motivation_graph(profile_loader=lambda: {'revision': 1}, model=model)
    state = {'connected': True, 'pending_event': {
        'kind': 'response_policy_event', 'event_id': env.event['event_id'],
        'response': response, 'observation': env.event}, 'device_state': env.facts['state'],
        'space_summary': {}, 'curiosity': 100}
    first = await graph.ainvoke(state)
    second = await graph.ainvoke(state)
    assert first['event_decision'] == second['event_decision'] == 'accept'
    assert first['selected_teaching_id'] == second['selected_teaching_id']
    assert first['should_explore'] is False
    assert model.calls == 1


@pytest.mark.asyncio
async def test_fixed_selection_does_not_invoke_model(ready_response):
    env = ready_response
    policy = deepcopy(env.policy)
    policy['definition'].update(mode='fixed', instructions='',
                                candidates=policy['definition']['candidates'][:1])
    model = StructuredModel({'choice': 'skip'})
    decision = await go2_select(policy, env.prepare()['candidates'][:1], env.event, {}, {}, model=model)
    assert decision['choice'] == 'select' and model.calls == 0


@pytest.mark.asyncio
async def test_replaced_goal_during_model_cannot_publish_or_accept_choice(ready_response, monkeypatch):
    env = ready_response
    event = {**env.event, 'goal_revision': 7}
    current = [7]
    from cloud.space import user_goals
    from cloud.api import intents
    monkeypatch.setattr(user_goals, 'get_goal_registry', lambda: SimpleNamespace(
        is_current=lambda revision: revision == current[0]))
    emitted = []
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *args, **kwargs: emitted.append(kwargs))
    response = env.prepare(event=event)

    class SupersededModel(StructuredModel):
        async def ainvoke(self, messages):
            current[0] = 8
            return self.invoke(messages)

    model = SupersededModel({'choice': 'select', 'teaching_id': response['candidates'][0]['teaching_id']})
    graph = build_motivation_graph(profile_loader=lambda: {'revision': 1}, model=model)
    state = await graph.ainvoke({'connected': True, 'pending_event': {
        'kind': 'response_policy_event', 'event_id': event['event_id'],
        'response': response, 'observation': event}, 'device_state': env.facts['state'],
        'space_summary': {}})
    assert state['event_decision'] == 'defer'
    assert state['selected_teaching_id'] is None and state['next_action'] == 'none'
    assert state['response_decision']['reason'] == 'response_context_expired'
    assert not emitted


def test_expired_event_does_not_publish_a_late_process_choice(ready_response):
    env = ready_response
    emitted = []
    publish_decision(env.card['unit_id'], {**env.event, 'deadline': time.time() - 1},
        env.policy, {'choice': 'select', 'teaching_id': env.records[0]['teaching_id']},
        publish=lambda *args, **kwargs: emitted.append(kwargs))
    assert not emitted
