"""Graph entry events compile whole-behavior admission without a second trigger."""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


def compiled_policy(env):
    from cloud.agents.common.training.entry_compiler import sync_entries
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        policies, _ = sync_entries(env.record, data, env.catalog)
    return next(row for row in policies if row['definition']['trigger'] == env.payload['definition']['trigger'])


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
    policy = compiled_policy(env)
    assert policy['definition']['candidates'] == [
        {**row, 'entry_node': 'start'} for row in env.payload['definition']['candidates']]
    records = deepcopy(env.records)
    records[0]['loaded_revision'] = records[0]['revision']
    prepared = prepare_response(env.event, [policy], records, env.catalog, env.facts, now=time.time())
    assert prepared['matched'] and 'decision' not in prepared
    assert len(prepared['candidates']) == 1
    candidate = prepared['candidates'][0]
    assert candidate['graph'] == env.record['definition']['graph']
    assert candidate['steps'] == [] and candidate['transition_id'] is None
    assert 'path_id' not in candidate


def test_editing_graph_entry_atomically_replaces_its_listener_and_preserves_other_branches(graph_env):
    from cloud.agents.common.training import service as training
    from cloud.agents.common.training.authoring import authored_definition
    env = graph_env
    saved = compiled_policy(env)
    updated = deepcopy(env.payload)
    updated.update(policy_id=saved['policy_id'], expected_revision=saved['revision'])
    updated['definition']['trigger']['where']['detected'] = False
    with pytest.raises(ValueError, match='graph_policy_requires_graph_edit'):
        service.save(updated, env.session)
    definition = authored_definition(env.record['definition'])
    definition['graph']['transitions'][0]['trigger'] = {'event_id': 'user.request', 'where': {}}
    trusted = {**env.session, 'training_source': training.UserText(env.session['session_id'], '首分支改为用户请求')}
    proposal = training.propose({'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
        'behaviors': [{'key': 'root', 'operation': 'update', 'teaching_id': env.record['teaching_id'],
            'expected_revision': env.record['revision'], 'name': env.record['name'], 'definition': definition}]}, trusted)
    receipt = training.confirm(proposal['proposal_id'], 0, trusted)
    current = next(record for record in store.list_records(env.card['unit_id'], space_id='main')
                   if record['teaching_id'] == env.record['teaching_id'])
    assert current['revision'] == env.record['revision'] + 1
    assert current['definition']['graph']['transitions'][0]['trigger']['event_id'] == 'user.request'
    assert current['definition']['graph']['transitions'][1] == env.record['definition']['graph']['transitions'][1]
    old = next(row for row in receipt['policies'] if row['policy_id'] == saved['policy_id'])
    assert old['desired_status'] == 'removed'
    enabled = [row for row in receipt['policies'] if row['desired_status'] == 'enabled']
    assert len(enabled) == 1 and enabled[0]['definition']['trigger']['where']['detected'] is False


def test_graph_rule_checks_entry_state_and_loading_of_latest_behavior(graph_env):
    env = graph_env
    policy = compiled_policy(env)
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
