"""One confirmed behavior owns its event-driven graph and version."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.board import prepare_manual, save_visual, validate_draft
from cloud.agents.common.training.catalog import capability_matches, catalog_for
from cloud.agents.common.training.graph_definition import iter_steps, project_transition
from cloud.agents.common.training.models import Definition
from cloud.agents.common.training.policy import definition_transition_ids, validate_definition
from cloud.go2.card import _build_go2_card
from cloud.space.execution import ExecutionContext


@pytest.fixture
def behavior_graph(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    monkeypatch.setenv('SSM_RUN_INDEX_DIR', str(tmp_path / 'run-index'))
    card = _build_go2_card()
    catalog = catalog_for(card)
    def step(action, source):
        transition = next(edge for edge in catalog['transitions'] if edge['action'] == action and edge['src'] == source)
        return {'transition_ids': [transition['id']], 'defaults': {}, 'conditions': []}
    definition = {'reusable': True, 'origins': ['user_delegated', 'agent_autonomous'],
        'graph': {'entry': 'start', 'terminals': ['done'],
            'nodes': [{'id': 'start', 'field': 'body_state', 'value': 'standing'},
                      {'id': 'seated', 'field': 'body_state', 'value': 'sitting'},
                      {'id': 'done', 'field': 'body_state', 'value': 'standing'}],
            'transitions': [
                {'id': 'sit', 'source': 'start', 'target': 'seated', 'trigger': None,
                 'steps': [step('Sit', 'standing')]},
                {'id': 'rise', 'source': 'seated', 'target': 'done',
                 'trigger': {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Closed_Fist'}},
                 'steps': [step('RiseSit', 'sitting')]}]}}
    monkeypatch.setattr(service, '_targets', lambda *_: {'go2': card})
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    session = {'actor': 'admin', 'space_id': 'main', 'session_id': 'graph-editor',
               'expires_at': time.time() + 300}
    return card, catalog, definition, session


def test_graph_preserves_one_execution_truth_and_exact_parent_identity(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    validated = validate_definition(definition, catalog)
    assert validated['steps'] == []
    assert len(iter_steps(validated)) == 2
    assert len(definition_transition_ids(validated)) == 2
    record = {'teaching_id': 'whole-graph', 'revision': 4, 'definition': validated}
    projected = project_transition(record, 'rise')
    assert projected['teaching_id'] == 'whole-graph' and projected['revision'] == 4
    assert projected['definition']['graph'] is None
    assert projected['definition']['trigger'] is None
    assert projected['definition']['steps'] == validated['graph']['transitions'][1]['steps']
    projected['definition']['steps'][0]['defaults']['changed'] = True
    assert validated['graph']['transitions'][1]['steps'][0]['defaults'] == {}


def test_graph_save_retry_and_update_are_one_record_one_revision(behavior_graph):
    card, catalog, definition, session = behavior_graph
    request = {'unit_id': 'go2', 'operation': 'create', 'name': '人前互动',
               'save_id': 'whole-graph-save', 'expected_revision': 0,
               'capability_hash': catalog['hash'], 'definition': definition}
    saved = save_visual(request, session)
    assert saved['revision'] == 1 and saved['loaded_revision'] is None
    assert len(store.list_records('go2', space_id='main')) == 1
    assert save_visual(request, session) == saved
    changed = deepcopy(saved['definition'])
    changed['graph']['transitions'][1]['trigger']['where']['gesture'] = 'Open_Palm'
    update = {**request, 'operation': 'update', 'teaching_id': saved['teaching_id'],
              'expected_revision': 1, 'save_id': 'whole-graph-update', 'definition': changed}
    updated = save_visual(update, session)
    assert updated['teaching_id'] == saved['teaching_id'] and updated['revision'] == 2
    assert len(updated['history']) == 1
    assert updated['history'][0]['definition']['graph'] == saved['definition']['graph']
    with store.partition_lock('go2', space_id='main') as data:
        assert data['board_groups'] == {}
        assert len(data['records']) == 1
    assert validate_draft({'definition': updated['definition'], 'capability_hash': catalog['hash']}, card)['definition'] == updated['definition']


@pytest.mark.parametrize('mutation', [
    lambda d: d.update(steps=[d['graph']['transitions'][0]['steps'][0]]),
    lambda d: d['graph'].update(entry='done'),
    lambda d: d['graph']['nodes'][0].update(value='invented'),
    lambda d: d['graph']['transitions'][0].update(source='absent'),
    lambda d: d['graph']['transitions'][0].update(target='done'),
    lambda d: d['graph']['transitions'][1].update(id='sit'),
    lambda d: d['graph']['transitions'][1]['trigger']['where'].update(gesture='invented'),
    lambda d: d['graph']['nodes'].append({'id': 'unused', 'field': 'body_state', 'value': 'standing'}),
    lambda d: d['graph']['transitions'][0].update(conditions=[{'field': 'invented', 'op': 'eq', 'value': True}]),
])
def test_invalid_graph_never_becomes_executable(behavior_graph, mutation):
    _, catalog, definition, _ = behavior_graph
    invalid = deepcopy(definition)
    mutation(invalid)
    with pytest.raises(ValueError):
        validate_definition(invalid, catalog)


def test_event_cycle_is_allowed_but_automatic_cycle_is_rejected(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    graph = definition['graph']
    graph['nodes'] = graph['nodes'][:2]
    graph['terminals'] = []
    graph['transitions'][1]['target'] = 'start'
    assert validate_definition(definition, catalog)['graph']['terminals'] == []
    graph['transitions'][1]['trigger'] = None
    with pytest.raises(ValueError, match='automatic_behavior_cycle'):
        validate_definition(definition, catalog)


def test_graph_internal_timer_requires_external_start_rule(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    definition['graph']['transitions'][1]['trigger'] = {
        'event_id': 'system.timer', 'where': {'kind': 'delay', 'minutes': 1}}
    with pytest.raises(ValueError, match='graph_timer_requires_start_rule'):
        validate_definition(definition, catalog)


def test_graph_cooldown_is_not_silently_applied_to_each_internal_transition(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    definition['cooldown_s'] = 30
    with pytest.raises(ValueError, match='graph_cooldown_requires_start_rule'):
        validate_definition(definition, catalog)


def test_graph_requires_current_capability_fingerprint(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    old_hash = '0' * 64
    assert not capability_matches({'capability_hash': old_hash, 'definition': definition}, catalog)
    assert capability_matches({'capability_hash': catalog['hash'], 'definition': definition}, catalog)


@pytest.mark.parametrize('supplied', [None, False, True])
def test_graph_derives_callable_behavior_without_a_separate_flag(behavior_graph, supplied):
    _, catalog, definition, _ = behavior_graph
    if supplied is None:
        definition.pop('reusable')
    else:
        definition['reusable'] = supplied
    assert validate_definition(definition, catalog)['reusable'] is True


def test_legacy_sequence_contract_remains_valid(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    legacy = {'steps': deepcopy(definition['graph']['transitions'][0]['steps']),
              'origins': ['user_delegated'], 'trigger': None}
    assert Definition.model_validate(legacy).graph is None
    assert len(validate_definition(legacy, catalog)['steps']) == 1


def test_manual_graph_keeps_internal_events_without_autonomous_start_permission(behavior_graph):
    card, catalog, definition, _ = behavior_graph
    prepared = prepare_manual({'definition': definition, 'capability_hash': catalog['hash']},
        card, ExecutionContext('manual-graph', 'admin', True))
    assert prepared['transient'] is True and prepared['steps'] == []
    assert prepared['record']['definition']['origins'] == ['user_delegated']
    assert prepared['record']['definition']['graph']['transitions'][1]['trigger']['event_id'] == 'vision.hand_gesture'


def test_graph_execution_still_enforces_legacy_global_owner_guard(behavior_graph):
    from cloud.agents.common.run_index import FileRunIndex
    card, catalog, definition, _ = behavior_graph
    context = ExecutionContext('manual-guarded-graph', 'admin', True)
    prepared = prepare_manual({'definition': definition, 'capability_hash': catalog['hash']}, card, context)
    guard = project_transition(prepared['record'], 'sit')
    guard['teaching_id'] = 'legacy-owner-guard'
    guard['definition']['reusable'] = False
    guard['definition']['steps'][0]['conditions'] = [
        {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    trusted = replace(context, manual_behavior=prepared, training_ref=prepared['training_ref'],
        training_revision=1, training_step_index=0, training_transition_id='sit', training_graph_run_id='graph-run')
    FileRunIndex().set_active_behavior('go2', 'main', 'graph-run', 'graph-thread')
    state = {'body_state': 'standing', 'activity_state': 'active', 'connected': True, 'body_telemetry_fresh': True}
    checked = service.evaluate_execution(card, state, 'Sit', {}, trusted, [guard], lambda *_: (True, None))
    assert not checked['allowed']
    assert {'code': 'condition_unknown', 'field': 'requester_is_owner'} in checked['reasons']
    missing_run = service.evaluate_execution(card, state, 'Sit', {}, replace(trusted, training_graph_run_id=None), [], lambda *_: (True, None))
    assert missing_run['reasons'] == [{'code': 'behavior_run_required'}]
    FileRunIndex().clear_active_behavior('go2', 'main', 'graph-run')
    cancelled = service.evaluate_execution(card, state, 'Sit', {}, trusted, [], lambda *_: (True, None))
    assert cancelled['reasons'] == [{'code': 'behavior_run_cancelled'}]


def test_legacy_board_group_cannot_silently_turn_into_one_behavior(behavior_graph):
    _, catalog, definition, session = behavior_graph
    sequence = project_transition({'definition': validate_definition(definition, catalog)}, 'sit')['definition']
    original = save_visual({'unit_id': 'go2', 'operation': 'create', 'name': '旧白板组',
        'save_id': 'legacy-group-create', 'expected_revision': 0,
        'capability_hash': catalog['hash'], 'definition': sequence}, session)
    key = original['teaching_id']
    with store.partition_lock('go2', space_id='main', write=True) as data:
        data['board_groups'][key] = [{'id': 'old-edge', 'source': 'old-standing', 'target': 'old-sitting',
            'via': [], 'completionTarget': None, 'teaching_id': key}]
    request = {'unit_id': 'go2', 'operation': 'update', 'name': '新完整行为', 'teaching_id': key,
        'expected_revision': 1, 'capability_hash': catalog['hash'], 'definition': definition}
    with pytest.raises(service.TrainingError, match='legacy_board_requires_new_behavior'):
        save_visual({**request, 'save_id': 'legacy-group-replace'}, session)
    with pytest.raises(service.TrainingError, match='legacy_board_requires_new_behavior'):
        service.propose(request, {**session, 'training_source': service.UserText(session['session_id'], '更新为完整行为')})
    unchanged = store.list_records('go2', space_id='main')[0]
    assert unchanged['revision'] == 1 and unchanged['definition']['graph'] is None
