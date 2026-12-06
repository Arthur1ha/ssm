"""External entries select an allowed native phase, never an execution override."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.responses.models import ResponseDefinition
from cloud.agents.common.training.responses.runtime import (
    chosen_intent, deterministic_decision, prepare_response, publish_decision, validate_decision,
)
from cloud.agents.common.training.responses.service import save
from cloud.agents.common.training.responses.validation import validate_policy_definition


def entries(env):
    definition = deepcopy(env.record['definition'])
    old = definition['graph']
    definition['graph'] = {'entry': 'default', 'entries': ['alternate'],
        'terminals': ['up-done', 'down-done'], 'nodes': [
            {'id': 'default', 'field': 'pose', 'value': 'idle'},
            {'id': 'up-done', 'field': 'pose', 'value': 'active'},
            {'id': 'alternate', 'field': 'pose', 'value': 'active'},
            {'id': 'down-done', 'field': 'pose', 'value': 'idle'}], 'transitions': [
                {**old['transitions'][0], 'source': 'default', 'target': 'up-done'},
                {**old['transitions'][1], 'source': 'alternate', 'target': 'down-done', 'trigger': None}]}
    definition = validate_definition(definition, env.catalog)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
        data['records'][env.record['teaching_id']]['loaded_revision'] = 1
        env.record = deepcopy(data['records'][env.record['teaching_id']])
    env.prepared['record'] = env.record
    return definition


def policy(env, *, multiple=False):
    candidates = [{'teaching_id': env.record['teaching_id'], 'revision': 1,
        'entry_node': 'alternate', 'conditions': [{'field': 'pose', 'op': 'eq', 'value': 'active'}]}]
    if multiple:
        candidates.insert(0, {'teaching_id': env.record['teaching_id'], 'revision': 1,
            'entry_node': 'default', 'conditions': [{'field': 'pose', 'op': 'eq', 'value': 'idle'}]})
    return save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': 'Native entry',
        'definition': {'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
            'mode': 'conditions' if multiple else 'fixed', 'candidates': candidates}},
        {'session_id': 'entry-editor', 'actor': 'admin', 'space_id': 'main',
         'expires_at': time.time() + 300})['policy']


def automatic(env, configured, entry):
    occurrence = env.event(event_id='entry-event')
    context = replace(env.context, origin_kind='agent_autonomous', actor='visitor',
        response_policy_id=configured['policy_id'], response_policy_revision=configured['revision'],
        response_entry_node=entry, trigger_event=occurrence)
    prepared = {**env.prepared, 'response_policy_id': configured['policy_id'],
        'response_policy_revision': configured['revision'], 'response_entry_node': entry,
        'trigger_event': occurrence}
    return prepared, context


def test_disconnected_native_regions_require_declared_entries(graph_env):
    definition = entries(graph_env)
    definition['graph']['entries'] = []
    with pytest.raises(ValueError, match='unreachable_behavior_node'):
        validate_definition(definition, graph_env.catalog)
    for value in (['alternate', 'alternate'], ['missing'], ['down-done']):
        definition['graph']['entries'] = value
        with pytest.raises(ValueError, match='invalid_behavior_entries'):
            validate_definition(definition, graph_env.catalog)


def test_policy_entry_must_be_whitelisted_and_does_not_apply_to_step_chains(graph_env):
    env = graph_env
    entries(env)
    configured = policy(env)
    definition = deepcopy(configured['definition'])
    definition['candidates'][0]['entry_node'] = 'down-done'
    with pytest.raises(ValueError, match='invalid_response_policy'):
        validate_policy_definition(definition, [env.record], env.catalog)
    chain = deepcopy(env.record)
    chain['definition']['steps'] = deepcopy(chain['definition']['graph']['transitions'][0]['steps'])
    chain['definition']['graph'] = None
    with pytest.raises(ValueError, match='invalid_response_policy'):
        validate_policy_definition(configured['definition'], [chain], env.catalog)


def test_same_root_entries_use_unique_hard_candidate_and_preserve_choice(graph_env):
    env = graph_env
    entries(env)
    configured = policy(env, multiple=True)
    env.state['pose'] = 'active'
    response = prepare_response(env.event(), [configured], [env.record], env.catalog,
        {'state': env.state, 'state_fresh': True}, now=time.time())
    assert [item['entry_node'] for item in response['candidates']] == ['alternate']
    decision = deterministic_decision(configured, response['candidates'])
    assert decision['entry_node'] == 'alternate'
    assert chosen_intent(response['candidates'], decision)['entry_node'] == 'alternate'
    assert chosen_intent(response['candidates'], {**decision, 'entry_node': 'default'}) is None
    with pytest.raises(ValueError, match='duplicate_response_candidate'):
        ResponseDefinition.model_validate({**configured['definition'], 'mode': 'agent'})


@pytest.mark.asyncio
async def test_policy_starts_exact_alternate_phase_in_same_native_graph(graph_env):
    env = graph_env
    entries(env)
    configured = policy(env, multiple=True)
    env.state['pose'] = 'active'
    prepared, context = automatic(env, configured, 'alternate')
    result = await run(env, prepared, context)
    assert result['result'] == 'ok' and result['node_id'] == 'down-done'
    assert result['entry_node'] == 'alternate'
    assert [call[0] for call in env.calls] == ['DOWN']


@pytest.mark.asyncio
async def test_selected_entry_cannot_silently_change_with_later_physical_facts(graph_env):
    env = graph_env
    entries(env)
    configured = policy(env, multiple=True)
    env.state['pose'] = 'active'
    prepared, context = automatic(env, configured, 'default')
    result = await run(env, prepared, context)
    assert result['result'] == 'blocked' and not env.calls


@pytest.mark.asyncio
async def test_manual_execution_ignores_untrusted_prepared_entry_override(graph_env):
    env = graph_env
    entries(env)
    prepared = {**env.prepared, 'entry_node': 'alternate', 'graph_entry_node': 'alternate'}
    result = await run(env, prepared)
    assert result['result'] == 'ok' and result['entry_node'] == 'default'
    assert [call[0] for call in env.calls] == ['UP']


def test_model_response_never_accepts_an_entry_override(graph_env):
    with pytest.raises(ValueError):
        validate_decision({'choice': 'select', 'teaching_id': 'graph-behavior', 'entry_node': 'alternate'},
            [{'teaching_id': 'graph-behavior', 'entry_node': 'default'}])


def test_composite_call_uses_its_default_subgraph_not_unrelated_external_entries(graph_env):
    from cloud.agents.common.training.graph_definition import validate_behavior_references
    env = graph_env
    entries(env)
    child = deepcopy(env.record)
    child['teaching_id'] = 'multi-entry-child'
    root = deepcopy(env.record)
    root['definition']['graph'] = {'entry': 'start', 'entries': [], 'terminals': ['done'],
        'nodes': [{'id': 'start', 'field': 'pose', 'value': 'idle'},
                  {'id': 'done', 'field': 'pose', 'value': 'active'}],
        'transitions': [{'id': 'call', 'source': 'start', 'target': 'done', 'steps': [],
            'behavior': {'teaching_id': child['teaching_id'], 'completion': 'return'}}]}
    root['definition'] = validate_definition(root['definition'], env.catalog)
    validate_behavior_references(root, [root, child], env.catalog)


def test_retry_preserves_external_entries_and_exact_policy_entry(graph_env):
    from cloud.agents.common.training.tools import _preserve_event_request
    env = graph_env
    definition = entries(env)
    original = {'unit_id': env.card['unit_id'], 'behaviors': [{'key': 'root', 'operation': 'create',
        'expected_revision': 0, 'name': 'Native', 'definition': definition}], 'policies': [
        {'operation': 'create', 'expected_revision': 0, 'name': 'Entry', 'definition': {
            'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
            'mode': 'fixed', 'candidates': [{'behavior_key': 'root', 'entry_node': 'alternate'}]}}]}
    attempts = [{'tool': 'propose_training', 'params': original}]
    changed = deepcopy(original)
    changed['behaviors'][0]['definition']['graph']['entries'] = []
    with pytest.raises(ValueError, match='training_graph_changed_on_retry'):
        _preserve_event_request(changed, attempts, env.catalog)
    changed = deepcopy(original)
    changed['policies'][0]['definition']['candidates'][0]['entry_node'] = 'default'
    with pytest.raises(ValueError, match='response_candidate_changed_on_retry'):
        _preserve_event_request(changed, attempts, env.catalog)


def test_public_selection_entry_identifies_the_chosen_start_without_inventing_state(graph_env):
    from cloud.agents.common.progress_facts import public_process_facts
    env = graph_env
    events = []
    publish_decision(env.card['unit_id'], env.event(), {'policy_id': 'entry-policy', 'revision': 1},
        {'choice': 'select', 'teaching_id': env.record['teaching_id'], 'entry_node': 'alternate'},
        publish=lambda _kind, **event: events.append(public_process_facts(event)))
    assert events[0]['public_result']['entry_node'] == 'alternate'
    assert 'body_state' not in events[0]['public_result']


@pytest.mark.asyncio
async def test_another_external_entry_cannot_reset_an_active_waiting_graph(graph_env):
    from cloud.agents.common.training.workflow import run_training_workflow
    env = graph_env
    definition = deepcopy(env.record['definition'])
    definition['graph']['entries'] = ['waiting']
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
    env.record['definition'] = definition
    env.prepared['record'] = env.record
    first = await run(env)
    assert first['behavior_graph_waiting']
    configured = save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': 'Other entry', 'definition': {
            'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
            'mode': 'fixed', 'candidates': [{'teaching_id': env.record['teaching_id'],
                'revision': 1, 'entry_node': 'waiting'}]}},
        {'session_id': 'entry-editor', 'actor': 'admin', 'space_id': 'main',
         'expires_at': time.time() + 300})['policy']
    prepared, context = automatic(env, configured, 'waiting')
    result = await run_training_workflow(prepared, context, run_id='second-entry',
        snapshot=lambda: env.state, execute=env.execute)
    assert result['result'] == 'blocked' and result['error'] == 'behavior_graph_busy'
    assert [call[0] for call in env.calls] == ['UP']
