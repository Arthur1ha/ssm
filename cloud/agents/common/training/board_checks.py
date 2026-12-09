"""Visual orchestration uses real declarations and the existing ordered Graph."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.board import prepare_manual, validate_draft
from cloud.agents.common.training.catalog import catalog_for, capability_matches
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.cards.validation import normalize_card
from cloud.go2.card import _build_go2_card
from cloud.go2.command_request_checks import device  # noqa: F401
from cloud.space.execution import ExecutionContext


@pytest.fixture
def board(monkeypatch, tmp_path):
    for variable in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                     'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))
    card = _build_go2_card()
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    monkeypatch.setattr(service, '_targets', lambda *_args: {'go2': card})
    context = ExecutionContext('visual-user', 'admin', True, expires_at=int(time.time() + 300))
    catalog = catalog_for(card)
    def make(actions=('Hello', 'Dance1')):
        steps = [{'transition_ids': [next(edge['id'] for edge in catalog['transitions']
                   if edge['action'] == action and edge['src'] == 'standing')],
                  'defaults': {}, 'conditions': []} for action in actions]
        return {'name': '组合行为', 'capability_hash': catalog['hash'], 'definition': {
            'steps': steps, 'origins': ['user_delegated', 'agent_autonomous']}}
    return card, catalog, context, make


def test_finite_skills_have_real_moving_and_completion_declarations(board):
    card, catalog, _, _ = board
    skills = [edge for edge in catalog['transitions'] if edge.get('skill_id')]
    assert {edge['action'] for edge in skills} == {'NAVIGATE', 'MOVE'}
    assert all(edge['src'] == 'standing' and edge['dst'] == 'moving'
               and edge['completion_state'] == 'standing' and edge['completion'] == 'task_result'
               for edge in skills)
    assert normalize_card(card) == card


def _movement_display_draft(board):
    _, catalog, _, _ = board
    move = next(edge for edge in catalog['transitions'] if edge['action'] == 'MOVE')
    return {'name': '前进一米', 'capability_hash': catalog['hash'], 'definition': {
        'origins': ['user_delegated'], 'graph': {'entry': 'ready', 'terminals': [],
            'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'standing'}],
            'transitions': [{'id': 'move', 'source': 'ready', 'target': 'ready', 'completion': 'finish',
                'steps': [{'transition_ids': [move['id']], 'defaults': {'direction': 'forward', 'distance_m': 1}}]}]}},
        'layout': {'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'standing', 'x': 0, 'y': 0},
                             {'id': 'running', 'field': 'body_state', 'value': 'moving', 'x': 300, 'y': 0}],
                   'edges': [{'id': 'move', 'executionTarget': 'running'}]}}


def test_finite_movement_layout_explains_running_state_without_changing_completion(board):
    draft = validate_draft(_movement_display_draft(board), board[0])
    assert draft['definition']['graph']['transitions'][0]['target'] == 'ready'
    assert draft['definition']['graph']['nodes'] == [{'id': 'ready', 'field': 'body_state', 'value': 'standing'}]
    assert draft['layout']['edges'][0]['executionTarget'] == 'running'
    assert draft['layout']['nodes'][1]['value'] == 'moving'


def test_workboard_save_retains_execution_layout_and_only_the_real_completion_route(board, monkeypatch):
    from cloud.agents.common.training import workboards
    monkeypatch.setattr(workboards, '_publish', lambda *_: None)
    draft = _movement_display_draft(board)
    session = {'actor': 'admin', 'space_id': 'main', 'session_id': 'movement-layout',
               'expires_at': time.time() + 300}
    saved = workboards.save({'unit_id': 'go2', 'capability_hash': draft['capability_hash'],
        'name': draft['name'], 'expected_revision': 0, 'behavior': {
            'name': draft['name'], 'expected_revision': 0, 'definition': draft['definition'],
            'layout': draft['layout']}, 'entries': []}, session)
    assert saved['executed'] is False
    record = saved['behavior']
    reloaded = next(row for row in store.list_records('go2', space_id='main')
                    if row['teaching_id'] == record['teaching_id'])
    assert reloaded['layout']['nodes'] == draft['layout']['nodes']
    assert len(reloaded['layout']['edges']) == 1
    assert reloaded['layout']['edges'][0]['id'] == 'move'
    assert reloaded['layout']['edges'][0]['executionTarget'] == 'running'
    assert reloaded['definition']['graph']['transitions'][0]['target'] == 'ready'
    assert all(node['value'] != 'moving' for node in reloaded['definition']['graph']['nodes'])


@pytest.mark.parametrize('change,error', [
    ('wrong_state', 'behavior_execution_layout_state_mismatch'),
    ('missing_state', 'invalid_behavior_execution_layout'),
    ('unknown_edge', 'invalid_behavior_execution_layout'),
    ('unreferenced_state', 'behavior_layout_state_mismatch'),
])
def test_movement_layout_cannot_invent_execution_or_hide_unconnected_states(board, change, error):
    draft = _movement_display_draft(board)
    if change == 'wrong_state':
        draft['layout']['nodes'][1]['value'] = 'lying'
    elif change == 'missing_state':
        draft['layout']['edges'][0]['executionTarget'] = 'missing'
    elif change == 'unknown_edge':
        draft['layout']['edges'][0]['id'] = 'unknown'
    else:
        draft['layout']['edges'][0].pop('executionTarget')
    with pytest.raises(ValueError, match=error):
        validate_draft(draft, board[0])


def test_gesture_self_loop_requires_execution_even_when_already_standing(board):
    _, catalog, _, make = board
    edge = next(edge for edge in catalog['transitions'] if edge['action'] == 'Hello')
    assert edge['src'] == edge['dst'] == 'standing'
    draft = make(('Hello',))
    definition = service.validate_definition(draft['definition'], catalog)
    record = {'capability_hash': catalog['hash'], 'definition': definition}
    prepared = service.resolve_training_step(record, catalog, 0, {
        'connected': True, 'body_state': 'standing', 'body_telemetry_fresh': True,
        'life_state': 'idle'})
    assert prepared['skip'] is False and prepared['transition_id'] == edge['id']
    draft['definition']['steps'][0]['goal_state'] = 'standing'
    with pytest.raises(ValueError, match='goal_state'):
        service.validate_definition(draft['definition'], catalog)


@pytest.mark.parametrize('removed_flag', ['composable_skill', 'velocity_control'])
def test_only_current_capability_fingerprint_is_accepted(board, removed_flag):
    card, catalog, _, make = board
    changed = deepcopy(card)
    for region in changed['state_machine']['regions']:
        region['transitions'] = [edge for edge in region['transitions'] if not edge.get(removed_flag)]
    record = {'definition': make()['definition'], 'capability_hash': catalog_for(changed)['hash']}
    assert not capability_matches(record, catalog)
    before = deepcopy(record)
    with pytest.raises(ValueError):
        service._check_catalog(record, catalog)
    assert record == before
    record['capability_hash'] = catalog['hash']
    assert capability_matches(record, catalog)






@pytest.mark.parametrize('change', [
    {'training_disabled': False}, {'completion': 'task_result'}, {'dst': 'standing'},
    {'velocity_control': {'action': 'velocity'}},
])
def test_card_rejects_invalid_native_velocity_entry(board, change):
    card = deepcopy(board[0])
    edge = next(edge for region in card['state_machine']['regions']
                for edge in region['transitions'] if edge.get('velocity_control'))
    edge.update(change)
    with pytest.raises(ValueError):
        normalize_card(card)


@pytest.mark.parametrize('field,value', [
    ('action', 'MOVE'), ('prepare_action', 'undeclared'), ('stop_action', 'undeclared'),
    ('directions', {'forward': {'vx': 1, 'vy': 1, 'vyaw': 0, 'max_speed': .5}}),
])
def test_card_rejects_invalid_velocity_transport_or_vectors(board, field, value):
    card = deepcopy(board[0])
    control = next(edge['velocity_control'] for region in card['state_machine']['regions']
                   for edge in region['transitions'] if edge.get('velocity_control'))
    control[field] = value
    with pytest.raises(ValueError):
        normalize_card(card)


def test_localization_binding_is_a_snapshot_and_does_not_change_capability_hash(board):
    card, catalog, _, _ = board
    updated = catalog_for({**card, 'state': {'connected': True, 'localization_session_id': 'session-two'}})
    assert updated['hash'] == catalog['hash']
    assert updated['bindings'] == {'localization_session_id': 'session-two'}
    coordinate = next(edge for edge in catalog['transitions'] if edge['action'] == 'NAVIGATE')
    assert 'localization_session_id' in coordinate['params_schema']['dependentRequired']['x']
    assert coordinate['params_schema']['properties']['localization_session_id']['readOnly']


@pytest.mark.parametrize('change', [
    {'completion_state': 'imagined'}, {'skill_id': 'not-a-public-skill'},
    {'action': 'OTHER'}, {'composable_skill': 'yes'}, {'completion': 'timer'},
])
def test_card_rejects_fabricated_composable_metadata(board, change):
    card = deepcopy(board[0])
    edge = next(edge for region in card['state_machine']['regions']
                for edge in region['transitions'] if edge.get('composable_skill'))
    edge.update(change)
    with pytest.raises(ValueError):
        normalize_card(card)


def test_manual_play_is_not_an_owner_observation_or_saved_rule(board):
    card, _, context, make = board
    draft = make()
    prepared = prepare_manual(draft, card, context)
    definition = prepared['record']['definition']
    assert definition['trigger'] is None and definition['origins'] == ['user_delegated']
    assert prepared['record']['loaded_revision'] is None
    assert prepared['record']['definition']['steps'] == validate_draft(draft, card)['definition']['steps']
    assert not store.list_records('go2', space_id='main')


@pytest.mark.asyncio
@pytest.mark.parametrize('first_result', ['ok', 'unknown'])
async def test_manual_chain_rechecks_original_boundary_and_reuses_unknown_ids(board, first_result):
    card, _, context, make = board
    prepared = prepare_manual(make(), card, context)
    calls = []
    state = {'body_state': 'standing', 'body_telemetry_fresh': True,
             'connected': True, 'life_state': 'idle'}
    async def execute(action, params, trusted, request_id):
        checked = service.evaluate_execution(card, state, action, params, trusted, [], lambda *_: (True, None))
        assert checked['allowed'], checked
        assert trusted.manual_behavior['record']['loaded_revision'] is None
        calls.append((action, request_id))
        return {'result': first_result if len(calls) == 1 else 'ok'}
    result = await run_training_workflow(prepared, context, run_id='visual-run',
                                        snapshot=lambda: state, execute=execute)
    assert [action for action, _ in calls] == (['Hello', 'Dance1'] if first_result == 'ok' else ['Hello'])
    assert result['step_count'] == (2 if first_result == 'ok' else 0)
    replay = await run_training_workflow(prepared, context, run_id='visual-run',
                                        snapshot=lambda: state, execute=execute)
    assert replay['replayed'] and len(calls) == (2 if first_result == 'ok' else 1)
    assert not store.list_records('go2', space_id='main')


def test_manual_click_does_not_bypass_its_own_behavior_condition(board):
    card, _, context, make = board
    prepared = prepare_manual(make(('Hello',)), card, context)
    prepared['record']['definition']['steps'][0]['conditions'] = [
        {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    trusted = replace(context, manual_behavior=prepared, training_ref=prepared['training_ref'],
                      training_revision=1, training_step_index=0)
    state = {'body_state': 'standing', 'life_state': 'idle'}
    checked = service.evaluate_execution(card, state, 'Hello', {}, trusted, [], lambda *_: (True, None))
    assert not checked['allowed']
    assert {'code': 'condition_unknown', 'field': 'requester_is_owner'} in checked['reasons']


@pytest.mark.asyncio
async def test_coordinate_execution_rejects_old_session_without_claiming_lease(board, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from cloud.go2.tools import tools
    from cloud.space.execution import use_context
    lease = Mock()
    from cloud.go2.navigation import skill
    monkeypatch.setattr(skill, 'go2', SimpleNamespace(is_connected=True, _odom_session_id='new-session'))
    monkeypatch.setattr(skill, 'control_lease', lease)
    with use_context(board[2]):
        result = await tools.go2_navigate(target_type='coordinate', x=1, y=2, localization_session_id='old-session')
    assert result['reason'] == 'localization_session_changed'
    lease.acquire.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(('action', 'tool', 'params'), [
    ('NAVIGATE', 'go2_navigate', {'target_type': 'location', 'target': '桌子'}),
    ('MOVE', 'go2_move', {'direction': 'forward', 'distance_m': 1}),
])
async def test_finite_skill_unknown_stop_blocks_next_action_at_original_executor(
        board, device, monkeypatch, action, tool, params):
    from cloud.go2 import service as go2_service
    from cloud.go2.tools import tools
    card, _, context, make = board
    robot, lease = device
    draft = make((action, 'Hello'))
    draft['definition']['steps'][0]['defaults'] = params
    prepared = prepare_manual(draft, card, context)
    calls = []
    async def uncertain(**kwargs):
        calls.append(kwargs)
        return {'result': 'accepted', 'reason': 'stop_unconfirmed',
                'task_id': 'original-motion-task', 'stop': {'result': 'accepted'}}
    monkeypatch.setitem(tools.TOOL_FN_MAP, tool, uncertain)
    result = await go2_service.run_training_behavior(prepared, context, run_id='finite-' + action)
    assert result['result'] == 'unknown', result
    assert result['last_step_result']['task_id'] == 'original-motion-task'
    assert result['last_step_result']['stop']['result'] == 'accepted'
    assert result['step_count'] == 0 and len(calls) == 1
    robot.send_command.assert_not_awaited()
    assert lease.snapshot() is not None  # unknown stopping never releases occupancy
    replay = await go2_service.run_training_behavior(prepared, context, run_id='finite-' + action)
    assert replay['replayed'] and len(calls) == 1
