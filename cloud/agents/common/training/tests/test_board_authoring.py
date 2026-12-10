"""Native actions belong to boards; library resources compose multiple actions."""
from copy import deepcopy

import pytest

from cloud.agents.common.training import authoring, service, store, workboards
from cloud.agents.common.training.graph_definition import action_count
from cloud.agents.common.training.model_context import training_view
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


def board_request(env, *, timer=False):
    step = deepcopy(env.records[0]['definition']['steps'][0])
    trigger = ({'event_id': 'system.timer', 'where': {'kind': 'delay', 'minutes': 5}} if timer
               else {'event_id': 'sensor.signal', 'where': {'detected': True}})
    graph = {'entry': 'ready', 'terminals': [],
        'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'idle'}],
        'transitions': [{'id': 'act', 'source': 'ready', 'target': 'ready',
                         'completion': 'finish', 'steps': [step], 'trigger': trigger}]}
    return {'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'], 'boards': [{
        'name': '互动', 'expected_revision': 0, 'behavior': {
            'name': '互动', 'expected_revision': 0,
            'definition': {'origins': ['user_delegated', 'agent_autonomous'], 'graph': graph}}}]}


@pytest.fixture
def author_env(policy_env):
    env = policy_env
    env.session['training_source'] = service.UserText(env.session['session_id'], '记住这个编排', 'board-run')
    return env


@pytest.mark.parametrize('timer', [False, True])
@pytest.mark.parametrize('origins', [None, ['user_delegated']])
def test_native_board_draft_is_atomic_and_never_adds_library_resource(author_env, timer, origins):
    env = author_env
    request = board_request(env, timer=timer)
    definition = request['boards'][0]['behavior']['definition']
    if origins is None:
        definition.pop('origins')
    else:
        definition['origins'] = origins
    before = workboards.snapshot(env.card['unit_id'], env.session)
    proposal = service.propose(request, env.session)
    board = proposal['boards'][0]['after']
    root = proposal['behaviors'][0]['after']
    assert root['definition']['origins'] == ['user_delegated', 'agent_autonomous']
    assert proposal['behaviors'][0]['board_id'] == board['board_id']
    assert root['definition']['graph']['transitions'][0]['steps']
    assert len(root['definition']['graph']['nodes']) == 1
    assert root['definition']['graph']['transitions'][0]['source'] == 'ready'
    assert root['definition']['graph']['transitions'][0]['target'] == 'ready'
    assert workboards.snapshot(env.card['unit_id'], env.session) == before
    assert store.list_records(env.card['unit_id'], space_id='main') == env.records
    assert service.get_proposal(proposal['proposal_id'], env.session)['confirmation_allowed']
    saved = service.confirm(proposal['proposal_id'], 0, env.session)
    assert saved['boards'][0]['board_id'] == board['board_id']
    assert saved['behaviors'][0]['teaching_id'] == root['teaching_id']
    assert saved['policies'][0]['policy_id'] == proposal['policies'][0]['after']['policy_id']
    assert service.confirm(proposal['proposal_id'], 0, env.session) == saved
    snapshot = service.snapshot(env.card['unit_id'], env.session)
    view = training_view(snapshot)
    assert root['teaching_id'] not in {row['teaching_id'] for row in view['behaviors']}
    assert view['boards'][0]['behavior_id'] == root['teaching_id']
    assert (view['boards'][0]['unit_id'], view['boards'][0]['space_id']) == (env.card['unit_id'], 'main')
    assert training_view(snapshot, details=True, teaching_id=root['teaching_id'])['behaviors']


def test_board_revision_keeps_reserved_ids_and_checks_concurrent_board_edit(author_env):
    env = author_env
    request = board_request(env)
    proposal = service.propose(request, env.session)
    request['supersedes_proposal_id'] = proposal['proposal_id']
    request['boards'][0]['name'] = '问候'
    revised = service.propose(request, env.session)
    assert revised['boards'][0]['after']['board_id'] == proposal['boards'][0]['after']['board_id']
    assert revised['behaviors'][0]['after']['teaching_id'] == proposal['behaviors'][0]['after']['teaching_id']
    assert revised['policies'][0]['after']['policy_id'] == proposal['policies'][0]['after']['policy_id']
    saved = service.confirm(revised['proposal_id'], 0, env.session)
    board, root, policy = saved['boards'][0], saved['behaviors'][0], saved['policies'][0]
    edit = deepcopy(request['boards'][0])
    edit.update(board_id=board['board_id'], expected_revision=1, policy_ids=board['policy_ids'])
    edit['behavior'].update(teaching_id=root['teaching_id'], expected_revision=1)
    edit['entry_settings'] = [{'policy_id': policy['policy_id'], 'expected_revision': 1,
                               'desired_status': policy['desired_status']}]
    draft = service.propose({**board_request(env), 'boards': [edit]}, env.session)
    workboards.save({**edit, 'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash']}, env.session)
    before = store._path(env.card['unit_id'], 'main').read_bytes()
    with pytest.raises(service.TrainingError, match='revision_conflict'):
        service.confirm(draft['proposal_id'], 0, env.session)
    assert store._path(env.card['unit_id'], 'main').read_bytes() == before


@pytest.mark.parametrize('graph', [False, True])
def test_single_action_cannot_be_saved_in_library(author_env, graph):
    env = author_env
    definition = (board_request(env)['boards'][0]['behavior']['definition'] if graph
                  else authoring.authored_definition(env.records[0]['definition']))
    before = store._path(env.card['unit_id'], 'main').read_bytes()
    with pytest.raises(service.TrainingError, match='single_action_requires_board'):
        service.propose({'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
            'behaviors': [{'key': 'native', 'operation': 'create', 'name': '动作', 'definition': definition}]}, env.session)
    assert store._path(env.card['unit_id'], 'main').read_bytes() == before


def test_action_count_ignores_source_alternatives_and_expands_composed_flows(author_env):
    records = {row['teaching_id']: row for row in author_env.records}
    definition = deepcopy(author_env.records[0]['definition'])
    definition['steps'][0]['transition_ids'] *= 2
    assert action_count(definition, records) == 1
    definition['steps'] *= 2
    assert action_count(definition, records) == 2
    graph = board_request(author_env)['boards'][0]['behavior']['definition']
    graph['graph']['transitions'][0].update(steps=[], behavior={'teaching_id': author_env.records[0]['teaching_id']})
    assert action_count(graph, records) == 1


def test_failed_board_cannot_commit_other_bundle_changes(author_env):
    env = author_env
    request = board_request(env)
    request['behaviors'] = [{'key': 'routine', 'operation': 'create', 'name': '表演', 'definition': {
        **authoring.authored_definition(env.records[0]['definition']),
        'steps': [deepcopy(row['definition']['steps'][0]) for row in env.records]}}]
    request['boards'][0]['behavior']['definition']['graph']['transitions'][0].pop('completion')
    request['boards'][0]['behavior']['definition']['graph']['entry'] = 'missing'
    before = store._path(env.card['unit_id'], 'main').read_bytes()
    with pytest.raises(service.TrainingError, match='invalid_definition'):
        service.propose(request, env.session)
    assert store._path(env.card['unit_id'], 'main').read_bytes() == before


def test_board_can_reference_new_multi_action_routine_in_same_confirmation(author_env):
    env = author_env
    request = board_request(env)
    request['behaviors'] = [{'key': 'routine', 'operation': 'create', 'name': '表演', 'definition': {
        **authoring.authored_definition(env.records[0]['definition']),
        'steps': [deepcopy(row['definition']['steps'][0]) for row in env.records]}}]
    edge = request['boards'][0]['behavior']['definition']['graph']['transitions'][0]
    edge.pop('completion')
    edge.update(steps=[], behavior={'behavior_key': 'routine', 'completion': 'finish'})
    proposal = service.propose(request, env.session)
    saved = service.confirm(proposal['proposal_id'], 0, env.session)
    routine, root = saved['behaviors']
    call = root['definition']['graph']['transitions'][0]['behavior']
    assert call == {'teaching_id': routine['teaching_id'], 'completion': 'finish'}
    assert saved['boards'][0]['behavior_id'] == root['teaching_id']
    assert 'behavior_key' not in str(root['definition'])
