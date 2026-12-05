"""An external event starts a whole behavior, never one of its internal edges."""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


@pytest.fixture
def graph_env(policy_env):
    env = policy_env
    previous = env.records[0]
    step = deepcopy(previous['definition']['steps'][0])
    graph = {
        'entry': 'start', 'terminals': ['done'],
        'nodes': [{'id': name, 'field': 'body_state', 'value': 'idle'}
                  for name in ('start', 'done')],
        'transitions': [
            {'id': 'positive', 'source': 'start', 'target': 'done',
             'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
             'conditions': [], 'steps': [step]},
            {'id': 'negative', 'source': 'start', 'target': 'done',
             'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
             'conditions': [], 'steps': [deepcopy(step)]},
        ],
    }
    record = store.commit({**deepcopy(previous), 'definition': {
        **previous['definition'], 'steps': [], 'graph': graph}},
        expected_revision=previous['revision'], proposal_id='graph-definition')
    env.records[0] = record
    env.payload['definition'].update(mode='fixed', instructions='', candidates=[{
        'teaching_id': record['teaching_id'], 'revision': record['revision'],
        'conditions': [], 'situation': ''}])
    env.record = record
    env.facts = {'state_fresh': True, 'state': {'body_state': 'idle'}}
    return env


def test_fixed_rule_references_one_whole_graph_and_preserves_internal_events(graph_env):
    env = graph_env
    policy = service.save(env.payload, env.session)['policy']
    assert policy['definition']['candidates'] == env.payload['definition']['candidates']
    records = deepcopy(env.records)
    records[0]['loaded_revision'] = records[0]['revision']
    prepared = prepare_response(env.event, [policy], records, env.catalog, env.facts, now=time.time())
    assert prepared['matched'] and 'decision' not in prepared
    assert len(prepared['candidates']) == 1
    candidate = prepared['candidates'][0]
    assert candidate['graph'] == env.record['definition']['graph']
    assert candidate['steps'] == [] and candidate['transition_id'] is None
    assert 'path_id' not in candidate


def test_editing_start_event_does_not_rewrite_behavior_or_its_internal_transitions(graph_env):
    env = graph_env
    saved = service.save(env.payload, env.session)['policy']
    updated = deepcopy(env.payload)
    updated.update(policy_id=saved['policy_id'], expected_revision=saved['revision'])
    updated['definition']['trigger']['where']['detected'] = False
    changed = service.save(updated, env.session)['policy']
    assert changed['revision'] == saved['revision'] + 1
    current = next(record for record in store.list_records(env.card['unit_id'], space_id='main')
                   if record['teaching_id'] == env.record['teaching_id'])
    assert current == env.record
    assert changed['definition']['candidates'] == saved['definition']['candidates']


def test_graph_rule_checks_entry_state_and_loading_of_latest_behavior(graph_env):
    env = graph_env
    policy = service.save(env.payload, env.session)['policy']
    records = deepcopy(env.records)
    response = prepare_response(env.event, [policy], records, env.catalog, env.facts, now=time.time())
    assert response['unavailable'][0]['reasons'][0]['code'] == 'awaiting_load'
    records[0]['loaded_revision'] = records[0]['revision']
    response = prepare_response(env.event, [policy], records, env.catalog,
                                {'state_fresh': True, 'state': {'body_state': 'active'}}, now=time.time())
    assert response['decision']['choice'] == 'insufficient_information'
    records[0]['revision'] += 1
    response = prepare_response(env.event, [policy], records, env.catalog, env.facts, now=time.time())
    assert response['matched'] and response['decision']['reason'] == 'response_no_available_behavior'
    assert response['unavailable'][0]['reasons'][0]['code'] == 'awaiting_load'
    records[0]['loaded_revision'] = records[0]['revision']
    response = prepare_response(env.event, [policy], records, env.catalog, env.facts, now=time.time())
    assert response['candidates'][0]['revision'] == records[0]['revision']
    assert response['policy']['definition']['candidates'][0]['revision'] == records[0]['revision']
