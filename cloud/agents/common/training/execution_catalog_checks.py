"""Cross-device execution subjects and event admission use only fixture data."""
from copy import deepcopy
import json
import os

import pytest

from cloud.agents.common.training import catalog as catalogs, events, store
from cloud.agents.common.training.models import Partition
from cloud.agents.common.training.model_context import training_view
from cloud.agents.common.training.policy import validate_trigger_definition
from cloud.agents.common.training.shared_event_checks import lamp


@pytest.fixture
def source_data(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = lamp('source_lamp')
    catalog = catalogs.catalog_for(card, source_cards={})
    on = next(row for row in catalog['transitions'] if row['action'] == 'SET_STEADY' and row['src'] == 'OFF')
    off = next(row for row in catalog['transitions'] if row['action'] == 'TURN_OFF' and row['src'] == 'ON')
    steps = [{'transition_ids': [on['id']], 'defaults': {'r': 200, 'g': 60, 'b': 255, 'brightness': 40}},
             {'transition_ids': [off['id']], 'defaults': {}}]

    def behavior(identity, name, *, graph=False, status='enabled'):
        definition = {'origins': ['user_delegated', 'agent_autonomous'], 'reusable': True}
        if graph:
            definition['graph'] = {'entry': 'off', 'terminals': ['on'],
                'nodes': [{'id': 'off', 'field': 'ism', 'value': 'OFF'},
                          {'id': 'on', 'field': 'ism', 'value': 'ON'}],
                'transitions': [{'id': 'light', 'source': 'off', 'target': 'on', 'steps': [steps[0]]}]}
        else:
            definition['steps'] = steps
        return {'schema_version': 2, 'unit_id': card['unit_id'], 'space_id': 'main',
                'teaching_id': identity, 'name': name, 'source_text': name,
                'revision': 1, 'loaded_revision': 1, 'desired_status': status,
                'capability_hash': catalog['hash'], 'definition': deepcopy(definition),
                'history': [], 'created_at': 0, 'updated_at': 0}

    records = [behavior('greeting', '迎宾'), behavior('disabled', '已停用', status='disabled'),
               behavior('removed', '已删除', status='removed'), behavior('task_root', '任务内部主图', graph=True),
               behavior('overlay_root', '基础转换内部主图', graph=True),
               behavior('removed_root', '已删任务内部主图', graph=True)]

    def board(identity, root, *, status='enabled', overlay=False):
        row = {'board_id': identity, 'unit_id': card['unit_id'], 'space_id': 'main',
               'name': '迎宾任务', 'revision': 1, 'behavior_id': root, 'policy_ids': [],
               'desired_status': status, 'created_at': 0, 'updated_at': 0}
        if overlay:
            row['source_transition_id'] = on['id']
        return row

    boards = [board('welcome', 'task_root'), board('base_overlay', 'overlay_root', overlay=True),
              board('deleted_task', 'removed_root', status='removed')]
    data = Partition.model_validate({'unit_id': card['unit_id'], 'space_id': 'main',
        'records': {row['teaching_id']: row for row in records},
        'workboards': {row['board_id']: row for row in boards}}).model_dump()
    return card, catalog, data


def target_catalog(source_data):
    card, _, data = source_data
    return catalogs.catalog_for(lamp(), source_cards=[card], source_partitions={card['unit_id']: data})


def trigger(**where):
    return {'event_id': 'device.execution', 'where': {'source_unit_id': 'source_lamp',
        'execution_kind': 'behavior', 'execution_id': 'greeting', 'phase': 'started', **where}}


def occurrence(**values):
    conditions = {key: value for key, value in trigger()['where'].items() if key != 'source_unit_id'}
    return {'id': 'device.execution', 'event_id': 'execution_fixture', 'source_unit_id': 'source_lamp',
            'source_request_id': 'original-run', 'ts': 100, 'deadline': 105, 'causal_chain': [],
            'values': {**conditions, 'revision': 1, 'teaching_id': 'greeting',
                       'teaching_revision': 1, 'run_id': 'original-run', 'root_run_id': 'original-run', **values}}


def test_only_enabled_user_objects_are_exposed_without_internal_duplicates(source_data):
    card, catalog, data = source_data
    subjects = events.execution_subjects_for(card['unit_id'], data=data, capability_hash=catalog['hash'])
    assert [(row['execution_kind'], row['execution_id']) for row in subjects] == [
        ('behavior', 'greeting'), ('task', 'welcome')]
    assert all((row['unit_id'], row['space_id']) == (card['unit_id'], 'main') for row in subjects)
    task = subjects[1]
    assert (task['teaching_id'], task['teaching_revision'], task['revision']) == ('task_root', 1, 1)
    assert events.resolve_execution_subject(data['records']['task_root'], data=data) == task
    assert events.resolve_execution_subject(data['records']['overlay_root'], data=data) is None
    data['records']['greeting']['capability_hash'] = '0' * 64
    assert [row['execution_kind'] for row in events.execution_subjects_for(
        card['unit_id'], data=data, capability_hash=catalog['hash'])] == ['task']


@pytest.mark.parametrize('phase', events.EXECUTION_PHASES)
def test_phase_is_one_parameter_of_one_declared_event(source_data, phase):
    catalog = target_catalog(source_data)
    declared = [row for row in catalog['events'] if row['id'] == 'device.execution']
    assert len(declared) == 1 and declared[0]['name'] == '执行过程'
    assert validate_trigger_definition(trigger(phase=phase), catalog)['where']['phase'] == phase
    assert events.event_matches(trigger(phase=phase), occurrence(phase=phase))
    assert not events.event_matches(trigger(phase='ended' if phase == 'started' else 'started'), occurrence(phase=phase))
    events.validate_trigger_event(trigger(phase=phase), occurrence(phase=phase), catalog, now=101)


@pytest.mark.parametrize('changes', [
    {'execution_kind': 'unknown'}, {'execution_kind': 'task'}, {'execution_id': 'missing'},
    {'execution_id': 'task_root'}, {'execution_id': 'disabled'}, {'execution_id': 'removed'},
    {'phase': 'completed'}, {'phase': ['started', 'ended']}, {'source_unit_id': 'outside-space'},
    {'extra': 'claimed'},
])
def test_unknown_kind_object_source_and_stage_cannot_be_saved(source_data, changes):
    with pytest.raises(ValueError):
        validate_trigger_definition(trigger(**changes), target_catalog(source_data))


def test_task_ids_remain_distinct_and_missing_phase_is_rejected(source_data):
    catalog = target_catalog(source_data)
    validate_trigger_definition(trigger(execution_kind='task', execution_id='welcome'), catalog)
    value = trigger()
    value['where'].pop('phase')
    with pytest.raises(ValueError):
        validate_trigger_definition(value, catalog)


@pytest.mark.parametrize('changes', [
    {'revision': True}, {'revision': 0}, {'teaching_revision': 0}, {'teaching_id': 'another-behavior'},
    {'run_id': ''}, {'root_run_id': 8}, {'parent_run_id': None},
])
def test_real_occurrences_require_exact_execution_evidence(source_data, changes):
    with pytest.raises(ValueError, match='invalid_execution_event_evidence'):
        events.validate_trigger_event(trigger(), occurrence(**changes), target_catalog(source_data), now=101)


def test_receipt_identity_and_values_shape_are_checked(source_data):
    catalog = target_catalog(source_data)
    with pytest.raises(ValueError, match='invalid_execution_event_evidence'):
        events.validate_trigger_event(trigger(), {**occurrence(), 'source_request_id': 'another-run'}, catalog, now=101)
    with pytest.raises(ValueError, match='trigger_event_mismatch'):
        events.validate_trigger_event(trigger(), {**occurrence(), 'values': ['claimed-stage']}, catalog, now=101)


def test_modified_object_keeps_id_while_occurrence_keeps_executed_version(source_data):
    _, _, data = source_data
    catalog = target_catalog(source_data)
    data['records']['greeting']['revision'] = 2
    data['records']['greeting']['name'] = '改名后的迎宾'
    changed = target_catalog(source_data)
    assert changed['hash'] == catalog['hash']
    assert changed['event_sources'][0]['executions'][0]['name'] == '改名后的迎宾'
    events.validate_trigger_event(trigger(), occurrence(), changed, now=101)
    data['records']['greeting']['desired_status'] = 'disabled'
    with pytest.raises(ValueError, match='unknown_source_execution'):
        events.validate_trigger_event(trigger(), occurrence(), target_catalog(source_data), now=101)


def test_additive_execution_event_keeps_existing_device_fingerprint():
    # Current lamp contract's fingerprint before adding cloud execution events.
    catalog = catalogs.catalog_for(lamp(), source_cards={})
    assert catalog['hash'] == '164c374711381872b4d33ad626278901689900728003742b424e6c174eb08ddb'
    changed = lamp()
    changed['state_machine']['regions'][0]['transitions'][0]['training_disabled'] = True
    assert catalogs.catalog_for(changed, source_cards={})['hash'] != catalog['hash']


def test_model_detail_query_exposes_exact_source_objects(source_data):
    view = training_view({'catalog': target_catalog(source_data)}, details=True, event_ids=['device.execution'])
    assert view['catalog']['events'][0]['fields']['phase'] == 'string'
    assert [row['name'] for row in view['catalog']['event_sources'][0]['executions']] == ['迎宾', '迎宾任务']
    assert all(row['unit_id'] == 'source_lamp'
               for row in view['catalog']['event_sources'][0]['executions'])


def test_read_only_projection_caches_exact_files_without_creating_locks(source_data, monkeypatch, tmp_path):
    card, _, data = source_data
    path = store._path(card['unit_id'], 'main')
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data))
    reads = []
    original = store.read_partition_snapshot
    monkeypatch.setattr(store, 'read_partition_snapshot', lambda *args, **kwargs:
                        reads.append(True) or original(*args, **kwargs))
    first = events.execution_subjects_for(card['unit_id'])
    first[0]['name'] = 'caller mutation'
    assert events.execution_subjects_for(card['unit_id'])[0]['name'] == '迎宾'
    assert len(reads) == 1
    assert not path.with_suffix('.lock').exists()
    data['records']['greeting']['name'] = '新迎宾'
    replacement = path.with_suffix('.new')
    replacement.write_text(json.dumps(data))
    os.replace(replacement, path)
    assert events.execution_subjects_for(card['unit_id'])[0]['name'] == '新迎宾'
    assert len(reads) == 2
    path.write_text('corrupt')
    assert events.execution_subjects_for(card['unit_id']) == []
    path.unlink()
    assert events.execution_subjects_for(card['unit_id']) == []
    assert events.execution_subjects_for('missing-unit') == []
    assert not (path.parent / 'missing-unit.lock').exists()
