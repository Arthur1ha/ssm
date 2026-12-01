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
    def make(actions=('Hello', 'Dance1'), *, trigger=True):
        steps = [{'transition_ids': [next(edge['id'] for edge in catalog['transitions']
                   if edge['action'] == action and edge['src'] == 'standing')],
                  'defaults': {}, 'conditions': []} for action in actions]
        return {'name': '组合行为', 'capability_hash': catalog['hash'], 'definition': {
            'steps': steps, 'origins': ['user_delegated', 'agent_autonomous'],
            'trigger': {'event_id': 'vision.owner_recognized', 'where': {'recognized': True}} if trigger else None}}
    return card, catalog, context, make


def test_finite_skills_have_real_moving_and_completion_declarations(board):
    card, catalog, _, _ = board
    skills = [edge for edge in catalog['transitions'] if edge.get('skill_id')]
    assert {edge['action'] for edge in skills} == {
        'NAVIGATE', 'NAVIGATE_COORDINATE', 'MOVE', 'VISUAL_NAVIGATE', 'FIND_OBJECT'}
    assert all(edge['src'] == 'standing' and edge['dst'] == 'moving'
               and edge['completion_state'] == 'standing' and edge['completion'] == 'task_result'
               for edge in skills)
    assert normalize_card(card) == card


def test_additive_catalog_preserves_exact_original_fingerprint_without_upgrading_records(board):
    card, catalog, _, make = board
    old_card = deepcopy(card)
    for region in old_card['state_machine']['regions']:
        region['transitions'] = [edge for edge in region['transitions']
                                if not edge.get('composable_skill') and not edge.get('velocity_control')]
    old_catalog = catalog_for(old_card)
    record = {'definition': make()['definition'], 'capability_hash': old_catalog['hash']}
    assert old_catalog['hash'] in catalog['compatible_hashes']
    assert capability_matches(record, catalog)
    before = deepcopy(record)
    service._check_catalog(record, catalog)
    assert record == before
    record['definition']['steps'][0]['transition_ids'] = catalog['added_transition_ids'][:1]
    assert not capability_matches(record, catalog)


def test_native_velocity_preserves_post_composable_catalog_and_finite_definitions(board):
    card, catalog, _, make = board
    previous = deepcopy(card)
    for region in previous['state_machine']['regions']:
        region['transitions'] = [edge for edge in region['transitions'] if not edge.get('velocity_control')]
    previous_catalog = catalog_for(previous)
    assert previous_catalog['hash'] in catalog['compatible_hashes']
    record = {'definition': make(('MOVE',), trigger=False)['definition'],
              'capability_hash': previous_catalog['hash']}
    before = deepcopy(record)
    assert capability_matches(record, catalog)
    service._check_catalog(record, catalog)
    assert record == before
    native = next(edge for edge in catalog['transitions'] if edge['action'] == 'Move')
    assert not native['trainable'] and not native.get('skill_id')
    record['definition']['steps'][0]['transition_ids'] = [native['id']]
    assert not capability_matches(record, catalog)
    changed = deepcopy(previous)
    next(edge for edge in changed['state_machine']['regions'][-1]['transitions']
         if edge.get('action') == 'MOVE')['training_disabled'] = True
    record['capability_hash'] = catalog_for(changed)['hash']
    assert not capability_matches(record, catalog), 'Compatibility cannot hide changed existing capabilities.'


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
    coordinate = next(edge for edge in catalog['transitions'] if edge['action'] == 'NAVIGATE_COORDINATE')
    assert 'localization_session_id' in coordinate['params_schema']['required']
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
             'connected': True, 'activity_state': 'active'}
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


def test_manual_click_does_not_bypass_existing_global_owner_guard(board):
    card, _, context, make = board
    prepared = prepare_manual(make(('Hello',), trigger=False), card, context)
    guard = deepcopy(prepared['record'])
    guard['teaching_id'] = 'owner-guard'
    guard['definition']['steps'][0]['conditions'] = [
        {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    trusted = replace(context, manual_behavior=prepared, training_ref=prepared['training_ref'],
                      training_revision=1, training_step_index=0)
    state = {'body_state': 'standing', 'activity_state': 'active'}
    checked = service.evaluate_execution(card, state, 'Hello', {}, trusted, [guard], lambda *_: (True, None))
    assert not checked['allowed']
    assert {'code': 'condition_unknown', 'field': 'requester_is_owner'} in checked['reasons']


@pytest.mark.asyncio
async def test_coordinate_execution_rejects_old_session_without_claiming_lease(board, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from cloud.go2.tools import tools
    from cloud.space.execution import use_context
    lease = Mock()
    monkeypatch.setattr(tools, 'go2', SimpleNamespace(is_connected=True, _odom_session_id='new-session'))
    monkeypatch.setattr(tools, 'control_lease', lease)
    with use_context(board[2]):
        result = await tools.go2_navigate_to_coordinate(1, 2, localization_session_id='old-session')
    assert result['error'] == 'localization_session_changed'
    lease.acquire.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(('action', 'tool', 'params'), [
    ('NAVIGATE', 'go2_navigate_to', {'name': '桌子'}),
    ('MOVE', 'go2_move', {'direction': 'forward', 'distance_m': 1}),
])
async def test_finite_skill_unknown_stop_blocks_next_action_at_original_executor(
        board, device, monkeypatch, action, tool, params):
    from cloud.go2 import service as go2_service
    from cloud.go2.tools import tools
    card, _, context, make = board
    robot, lease = device
    draft = make((action, 'Hello'), trigger=False)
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
