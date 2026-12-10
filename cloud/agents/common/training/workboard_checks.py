"""Canvas transactions preserve policy ownership and independent behaviors."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from cloud.agents.common.training import service as training, store, workboards
from cloud.agents.common.training.models import Partition
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


@pytest.fixture
def board_env(policy_env):
    env = policy_env
    env.policy = responses.save(env.payload, env.session)['policy']
    env.board_request = {'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '主人互动',
        'policy_ids': [env.policy['policy_id']],
        'layout': {'positions': {env.policy['policy_id'] + '::event': {'x': 24, 'y': -12}}}}
    return env


def partition(env):
    with store.partition_lock(env.card['unit_id'], space_id='main') as data:
        return deepcopy(data)


def test_board_save_update_remove_preserves_behaviors_and_retires_exclusive_policies(board_env):
    env = board_env
    before = partition(env)
    saved = workboards.save(env.board_request, env.session)
    board = saved['board']
    assert saved['saved'] is True and saved['executed'] is False
    assert board['revision'] == 1 and saved['cursor'] == before['cursor'] + 1
    assert workboards.snapshot(env.card['unit_id'], env.session)['boards'] == [board]
    update = {**env.board_request, 'board_id': board['board_id'], 'expected_revision': 1,
              'name': '更新后的互动', 'layout': {'positions': {'branch:1': {'x': 60.5, 'y': 80}}}}
    changed = workboards.save(update, env.session)['board']
    assert changed['revision'] == 2 and changed['created_at'] == board['created_at']
    assert changed['layout'] == update['layout']
    with pytest.raises(training.TrainingError, match='revision_conflict'):
        workboards.save(update, env.session)
    removed = workboards.remove(board['board_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 2, 'capability_hash': env.catalog['hash']}, env.session)
    assert removed['executed'] is False and removed['board']['desired_status'] == 'removed'
    assert removed['board']['revision'] == 3
    assert workboards.snapshot(env.card['unit_id'], env.session)['boards'] == []
    after = partition(env)
    assert after['records'] == before['records']
    retired = after['response_policies'][env.policy['policy_id']]
    assert retired['desired_status'] == 'removed' and retired['revision'] == 2
    assert retired['history'][0] == {key: value for key, value in env.policy.items() if key != 'history'}
    assert after['loaded_epoch'] == before['loaded_epoch']
    assert after['workboards'][board['board_id']]['desired_status'] == 'removed'
    assert env.emitted[-1][0] == 'training.updated'
    assert env.emitted[-1][1]['board_id'] == board['board_id']
    assert env.emitted[-1][1]['unit_id'] == env.card['unit_id']


def test_empty_board_can_be_created_before_adding_policies(board_env):
    env = board_env
    saved = workboards.save({**env.board_request, 'policy_ids': [], 'layout': {}}, env.session)['board']
    assert saved['policy_ids'] == [] and saved['layout'] == {'positions': {}}


def test_board_may_reference_disabled_policy_without_enabling_it(board_env):
    env = board_env
    responses.save({**env.payload, 'policy_id': env.policy['policy_id'], 'expected_revision': 1,
                    'desired_status': 'disabled'}, env.session)
    before = partition(env)
    workboards.save(env.board_request, env.session)
    assert partition(env)['response_policies'] == before['response_policies']


def test_unavailable_reference_rejects_entire_metadata_write(board_env):
    env = board_env
    before = partition(env)
    with pytest.raises(training.TrainingError, match='workboard_policy_unavailable'):
        workboards.save({**env.board_request, 'policy_ids': [env.policy['policy_id'], 'missing']}, env.session)
    assert partition(env) == before
    responses.remove(env.policy['policy_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)
    with pytest.raises(training.TrainingError, match='workboard_policy_unavailable'):
        workboards.save(env.board_request, env.session)


def test_policy_removal_does_not_erase_existing_board_or_its_layout(board_env):
    env = board_env
    board = workboards.save(env.board_request, env.session)['board']
    responses.remove(env.policy['policy_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)
    assert workboards.snapshot(env.card['unit_id'], env.session)['boards'] == [board]
    # Removing an organizational resource remains possible after a reference vanishes.
    assert workboards.remove(board['board_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)['saved']


@pytest.mark.parametrize('layout', [
    {'positions': {'node': {'x': float('inf'), 'y': 0}}},
    {'positions': {'node': {'x': 0, 'y': float('nan')}}},
    {'positions': {'node': {'x': 100001, 'y': 0}}},
    {'positions': {'node': {'x': True, 'y': 0}}},
    {'positions': {'': {'x': 0, 'y': 0}}},
])
def test_board_layout_accepts_only_bounded_finite_coordinates(board_env, layout):
    with pytest.raises(ValidationError):
        workboards.save({**board_env.board_request, 'layout': layout}, board_env.session)


def test_board_rejects_duplicate_references_blank_name_and_execution_fields(board_env):
    env = board_env
    for patch in ({'policy_ids': [env.policy['policy_id']] * 2}, {'name': '  '},
                  {'desired_status': 'disabled'}, {'actor': 'admin'}):
        with pytest.raises(ValidationError):
            workboards.save({**env.board_request, **patch}, env.session)


def test_board_write_requires_admin_current_capability_and_space_membership(board_env):
    env = board_env
    with pytest.raises(training.TrainingError, match='administrator_required'):
        workboards.save(env.board_request, {**env.session, 'actor': 'visitor'})
    with pytest.raises(training.TrainingError, match='capability_changed'):
        workboards.save({**env.board_request, 'capability_hash': '0' * 64}, env.session)
    with pytest.raises(training.TrainingError, match='device_not_in_space'):
        workboards.snapshot(env.card['unit_id'], {**env.session, 'space_id': 'elsewhere'})


def test_existing_v3_partition_without_boards_reads_without_rewriting(board_env):
    env = board_env
    old = partition(env)
    old.pop('workboards')
    path = store._path(env.card['unit_id'], 'main')
    original = json.dumps(old, ensure_ascii=False)
    path.write_text(original)
    assert workboards.snapshot(env.card['unit_id'], env.session)['boards'] == []
    assert path.read_text() == original
    workboards.save(env.board_request, env.session)
    after = partition(env)
    assert after['records'] == old['records'] and after['response_policies'] == old['response_policies']


def test_persisted_board_must_belong_to_partition(board_env):
    env = board_env
    workboards.save(env.board_request, env.session)
    data = partition(env)
    next(iter(data['workboards'].values()))['space_id'] = 'elsewhere'
    with pytest.raises(ValidationError, match='workboard partition identity mismatch'):
        Partition.model_validate(data)


def test_board_remove_keeps_shared_policy_until_its_last_board_is_removed(board_env):
    env = board_env
    first = workboards.save(env.board_request, env.session)['board']
    second = workboards.save({**env.board_request, 'name': '共享同一入口的白板'}, env.session)['board']
    before = partition(env)
    deletion = {'unit_id': env.card['unit_id'], 'expected_revision': 1,
                'capability_hash': env.catalog['hash']}
    first_removed = workboards.remove(first['board_id'], deletion, env.session)
    assert first_removed.get('removed_policies', []) == []
    assert partition(env)['response_policies'] == before['response_policies']
    second_removed = workboards.remove(second['board_id'], deletion, env.session)
    assert [row['policy_id'] for row in second_removed['removed_policies']] == [env.policy['policy_id']]
    assert responses.snapshot(env.card['unit_id'], env.session)['policies'] == []
    assert partition(env)['records'] == before['records']


@pytest.mark.parametrize('shared', [False, True])
def test_board_entry_removals_roll_back_together_and_preserve_shared_rules(board_env, shared):
    from cloud.agents.common.training.responses.validation import ResponsePolicyError
    env = board_env
    other = deepcopy(env.payload)
    other['definition']['trigger']['where']['detected'] = False
    policy = responses.save(other, env.session)['policy']
    board = workboards.save({**env.board_request,
        'policy_ids': [env.policy['policy_id'], policy['policy_id']]}, env.session)['board']
    if shared:
        workboards.save({**env.board_request, 'name': '另一个引用入口的白板'}, env.session)
    update = {**env.board_request, 'board_id': board['board_id'], 'expected_revision': 1,
        'policy_ids': [], 'policy_removals': [
            {'policy_id': env.policy['policy_id'], 'expected_revision': 1},
            {'policy_id': policy['policy_id'], 'expected_revision': 2}]}
    before = partition(env)
    with pytest.raises(ResponsePolicyError, match='revision_conflict'):
        workboards.save(update, env.session)
    assert partition(env) == before
    update['policy_removals'][-1]['expected_revision'] = 1
    saved = workboards.save(update, env.session)
    assert saved['board']['policy_ids'] == []
    after = partition(env)
    if shared:
        assert [row['policy_id'] for row in saved['removed_policies']] == [policy['policy_id']]
        assert after['response_policies'][env.policy['policy_id']] == env.policy
    else:
        assert {row['policy_id'] for row in saved['removed_policies']} == {env.policy['policy_id'], policy['policy_id']}
        assert after['response_policies'][env.policy['policy_id']]['desired_status'] == 'removed'
    assert after['records'] == before['records']


def test_statechart_root_and_multiple_entries_save_atomically_without_editing_library_behavior(policy_env):
    from cloud.agents.common.training.responses.validation import ResponsePolicyError
    env = policy_env
    first_step = deepcopy(env.records[0]['definition']['steps'][0])
    behavior = {'expected_revision': 0, 'name': '直接编排主图',
        'definition': {'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
            'entry': 'start', 'terminals': ['done'], 'nodes': [
                {'id': 'start', 'field': 'body_state', 'value': 'idle'},
                {'id': 'done', 'field': 'body_state', 'value': 'idle'}],
            'transitions': [{'id': 'greet', 'source': 'start', 'target': 'done', 'steps': [first_step]}]}}}
    entries = [{'expected_revision': 0, 'name': '信号入口', 'entry_node': 'start',
                'trigger': {'event_id': 'sensor.signal', 'where': {'detected': value}}}
               for value in (True, False)]
    request = {'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '状态图白板', 'behavior': behavior}
    behavior['definition']['graph']['transitions'] = [{**behavior['definition']['graph']['transitions'][0],
        'id': 'greet-' + str(index), 'trigger': entry['trigger']} for index, entry in enumerate(entries)]
    before = partition(env)
    saved = workboards.save(request, env.session)
    assert saved['board']['behavior_id'] == saved['behavior']['teaching_id']
    assert len(saved['policies']) == 2
    assert all(row['definition']['mode'] == 'fixed' and row['definition']['candidates'][0]['teaching_id']
               == saved['behavior']['teaching_id'] for row in saved['policies'])
    assert workboards.snapshot(env.card['unit_id'], env.session)['owned_behavior_ids'] == [saved['behavior']['teaching_id']]
    after = partition(env)
    assert all(after['records'][key] == row for key, row in before['records'].items())
    edits = [{'policy_id': policy['policy_id'], 'expected_revision': policy['revision'], 'desired_status': 'enabled'}
             for policy in saved['policies']]
    edits[-1]['expected_revision'] = 2
    update = {**request, 'board_id': saved['board']['board_id'], 'expected_revision': 1,
        'policy_ids': saved['board']['policy_ids'],
        'behavior': {**behavior, 'teaching_id': saved['behavior']['teaching_id'], 'expected_revision': 1},
        'entry_settings': edits}
    with pytest.raises(ResponsePolicyError, match='revision_conflict'):
        workboards.save(update, env.session)
    assert partition(env) == after
    update['behavior']['teaching_id'] = env.records[0]['teaching_id']
    with pytest.raises(training.TrainingError, match='workboard_behavior_mismatch'):
        workboards.save(update, env.session)
    assert partition(env) == after


def test_shared_policy_rebinding_and_mixed_timer_phase_reject_without_partial_save(board_env):
    env = board_env
    board = workboards.save(env.board_request, env.session)['board']
    workboards.save({**env.board_request, 'name': '另一个共享入口的白板'}, env.session)
    behavior = {'expected_revision': 0, 'name': '新主图', 'definition': {
        'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
            'entry': 'start', 'terminals': ['done'], 'nodes': [
                {'id': 'start', 'field': 'body_state', 'value': 'idle'},
                {'id': 'done', 'field': 'body_state', 'value': 'idle'}],
            'transitions': [{'id': 'act', 'source': 'start', 'target': 'done',
                'steps': deepcopy(env.records[0]['definition']['steps'])}]}}}
    entry = {'policy_id': env.policy['policy_id'], 'expected_revision': 1,
             'name': '原共享入口', 'entry_node': 'start', 'trigger': deepcopy(env.policy['definition']['trigger'])}
    update = {**env.board_request, 'board_id': board['board_id'], 'expected_revision': 1,
              'behavior': behavior, 'entry_settings': [{'policy_id': env.policy['policy_id'],
                  'expected_revision': 1, 'desired_status': 'enabled'}]}
    behavior['definition']['graph']['transitions'][0]['trigger'] = entry['trigger']
    before = partition(env)
    with pytest.raises(training.TrainingError, match='workboard_shared_entry_conflict'):
        workboards.save(update, env.session)
    assert partition(env) == before
    timer = {'event_id': 'system.timer', 'where': {'kind': 'delay', 'minutes': 1}}
    definition = deepcopy(behavior['definition'])
    definition['graph']['transitions'][0]['trigger']['where']['detected'] = False
    original = definition['graph']['transitions'][0]
    definition['graph']['transitions'].append({**deepcopy(original), 'id': 'timer', 'trigger': timer})
    saved = workboards.save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '定时与信号共用起点',
        'behavior': {**behavior, 'definition': definition}}, env.session)
    assert len(saved['policies']) == 2


@pytest.mark.parametrize('initial_status', ['enabled', 'disabled'])
def test_pausing_or_resuming_shared_entrance_cannot_change_another_board(policy_env, initial_status):
    env = policy_env
    behavior = {'expected_revision': 0, 'name': '事件响应主图', 'definition': {
        'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
            'entry': 'start', 'terminals': ['done'], 'nodes': [
                {'id': 'start', 'field': 'body_state', 'value': 'idle'},
                {'id': 'done', 'field': 'body_state', 'value': 'idle'}],
            'transitions': [{'id': 'act', 'source': 'start', 'target': 'done',
                'steps': deepcopy(env.records[0]['definition']['steps'])}]}}}
    entry = {'expected_revision': 0, 'name': '事件入口', 'entry_node': 'start',
             'trigger': deepcopy(env.payload['definition']['trigger']), 'desired_status': initial_status}
    request = {'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '原白板', 'behavior': behavior, 'response_enabled': initial_status == 'enabled'}
    behavior['definition']['graph']['transitions'][0]['trigger'] = entry['trigger']
    saved = workboards.save(request, env.session)
    board, root, policy = saved['board'], saved['behavior'], saved['policies'][0]
    shared = workboards.save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '引用同一入口的白板',
        'policy_ids': [policy['policy_id']]}, env.session)['board']
    desired_status = 'disabled' if initial_status == 'enabled' else 'enabled'
    update = {**request, 'board_id': board['board_id'], 'expected_revision': board['revision'],
        'policy_ids': board['policy_ids'],
        'behavior': {**behavior, 'teaching_id': root['teaching_id'], 'expected_revision': root['revision']},
        'response_enabled': desired_status == 'enabled',
        'entry_settings': [{'policy_id': policy['policy_id'], 'expected_revision': policy['revision'],
                           'desired_status': desired_status}]}
    before, emitted = partition(env), deepcopy(env.emitted)
    with pytest.raises(training.TrainingError, match='workboard_shared_entry_conflict'):
        workboards.save(update, env.session)
    assert partition(env) == before
    assert env.emitted == emitted
    workboards.remove(shared['board_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': shared['revision'], 'capability_hash': env.catalog['hash']}, env.session)
    changed = workboards.save(update, env.session)
    assert changed['policies'][0]['desired_status'] == desired_status
    assert changed['board']['revision'] == board['revision'] + 1


@pytest.mark.parametrize('shared', [False, True])
def test_board_deletion_retires_only_unreferenced_owned_root(policy_env, shared):
    env = policy_env
    behavior = {'expected_revision': 0, 'name': '专属主图', 'definition': {
        'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
            'entry': 'start', 'terminals': ['done'], 'nodes': [
                {'id': 'start', 'field': 'body_state', 'value': 'idle'},
                {'id': 'done', 'field': 'body_state', 'value': 'idle'}],
            'transitions': [{'id': 'act', 'source': 'start', 'target': 'done',
                'steps': deepcopy(env.records[0]['definition']['steps'])}]}}}
    saved = workboards.save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '主图白板', 'behavior': behavior}, env.session)
    root = saved['behavior']
    if shared:
        caller = deepcopy(env.records[0])
        caller.update(teaching_id='shared-caller', name='共享调用方')
        caller['definition'].update(steps=[], graph={**deepcopy(root['definition']['graph']),
            'transitions': [{'id': 'call', 'source': 'start', 'target': 'done',
                             'behavior': {'teaching_id': root['teaching_id'], 'completion': 'return'}}]})
        store.commit(caller, expected_revision=0, proposal_id='shared-caller-fixture')
    before = partition(env)
    receipt = workboards.remove(saved['board']['board_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)
    current = partition(env)['records'][root['teaching_id']]
    assert current['desired_status'] == ('enabled' if shared else 'removed')
    if shared:
        assert receipt.get('removed_behavior') is None and current == root
    else:
        assert receipt['removed_behavior']['revision'] == root['revision'] + 1
        assert receipt['removed_behavior']['history'][0]['teaching_id'] == root['teaching_id']
    assert all(partition(env)['records'][key] == record for key, record in before['records'].items()
               if key != root['teaching_id'])
