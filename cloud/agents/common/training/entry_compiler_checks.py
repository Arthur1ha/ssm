"""One graph definition drives visual and natural-language startup listeners."""
from copy import deepcopy
from dataclasses import replace
import time

import pytest
from pydantic import ValidationError

from cloud.agents.common.training import board, service, store, workboards
from cloud.agents.common.training.graph_runtime_checks import graph_env  # noqa: F401
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401


@pytest.fixture
def graph_author(graph_env, monkeypatch):
    env = graph_env
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    env.session = {'session_id': 'entry-author', 'actor': 'admin', 'space_id': 'main',
        'expires_at': time.time() + 300,
        'training_source': service.UserText('entry-author', '收到信号开始，等待下一个信号后结束')}
    env.definition = deepcopy(env.record['definition'])
    env.definition['graph']['transitions'][0]['trigger'] = {
        'event_id': 'sensor.signal', 'where': {'detected': True}}
    env.definition['graph']['transitions'][1]['trigger']['where'] = {'detected': False}
    env.definition = {key: env.definition[key] for key in ('graph', 'origins')}
    return env


def visual(env, previous=None, **changes):
    return board.save_visual({'unit_id': env.card['unit_id'],
        'capability_hash': env.catalog['hash'], 'save_id': 'save-' + str((previous or {}).get('revision', 0)),
        'operation': 'update' if previous else 'create',
        'teaching_id': previous['teaching_id'] if previous else None,
        'expected_revision': previous['revision'] if previous else 0,
        'name': '信号互动', 'definition': deepcopy(env.definition), **changes}, env.session)


def active(env):
    return [row for row in responses.list_policies(env.card['unit_id']) if row['desired_status'] != 'removed']


def test_library_first_event_save_replace_and_clear_listener_atomically(graph_author):
    env = graph_author
    first = visual(env)
    policy, = active(env)
    assert first['entry_policy_ids'] == [policy['policy_id']]
    assert policy['definition']['trigger']['where'] == {'detected': True}
    assert policy['definition']['candidates'][0]['entry_node'] == 'start'
    env.definition['graph']['transitions'][0]['trigger']['where'] = {'detected': False}
    second = visual(env, first)
    policy, = active(env)
    assert policy['policy_id'] == first['entry_policy_ids'][0]
    assert policy['definition']['trigger']['where'] == {'detected': False}
    env.definition['graph']['transitions'][0]['trigger'] = None
    third = visual(env, second)
    assert third['entry_policy_ids'] == [] and active(env) == []


def test_graph_edit_preserves_pause_and_policy_cannot_drift(graph_author):
    env = graph_author
    first = visual(env, response_enabled=False)
    policy, = active(env)
    assert policy['desired_status'] == 'disabled'
    env.definition['graph']['transitions'][0]['trigger']['where'] = {'detected': False}
    changed = visual(env, first)
    policy, = active(env)
    assert policy['desired_status'] == 'disabled'
    with pytest.raises(ValueError, match='graph_policy_requires_graph_edit'):
        responses.save({'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
            'policy_id': policy['policy_id'], 'expected_revision': policy['revision'], 'name': '隐藏更改',
            'desired_status': 'enabled', 'definition': policy['definition']}, env.session)
    with pytest.raises(ValueError, match='graph_policy_requires_graph_edit'):
        responses.save({'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
            'expected_revision': 0, 'name': '不同事件', 'definition': {
                **policy['definition'], 'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}}}}, env.session)
    assert changed['revision'] == 2


def test_task_and_natural_language_compile_same_entry_without_authored_binding(graph_author):
    env = graph_author
    request = {'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
        'name': '信号任务', 'expected_revision': 0, 'behavior': {'name': '信号任务',
            'expected_revision': 0, 'definition': env.definition}}
    proposal = service.propose({'unit_id': request['unit_id'], 'capability_hash': request['capability_hash'],
                                'boards': [{key: value for key, value in request.items()
                                            if key not in {'unit_id', 'capability_hash'}}]}, env.session)
    saved = service.confirm(proposal['proposal_id'], 0, env.session)
    root = saved['behaviors'][0]
    policy, = active(env)
    assert root['entry_policy_ids'] == [policy['policy_id']]
    assert policy['definition']['trigger'] == env.definition['graph']['transitions'][0]['trigger']
    with pytest.raises(ValidationError):
        workboards.save({**request, 'entries': []}, env.session)


def test_non_entry_event_does_not_create_global_listener(graph_author):
    env = graph_author
    env.definition['graph']['transitions'][0]['trigger'] = None
    saved = visual(env)
    assert saved['entry_policy_ids'] == [] and active(env) == []


def test_timer_is_authored_on_entry_and_internal_timer_rejected(graph_author):
    env = graph_author
    timer = {'event_id': 'system.timer', 'where': {'kind': 'daily', 'time': '09:00', 'timezone': 'Asia/Shanghai'}}
    env.definition['graph']['transitions'][0]['trigger'] = timer
    saved = visual(env)
    policy, = active(env)
    assert policy['definition']['trigger'] == timer
    env.definition['graph']['transitions'][1]['trigger'] = timer
    with pytest.raises(ValueError, match='invalid_definition'):
        visual(env, saved)


def test_stale_entry_settings_rejects_whole_saved_graph(graph_author):
    env = graph_author
    saved = visual(env)
    policy, = active(env)
    before = store.read_partition_snapshot(env.card['unit_id'], space_id='main')
    with pytest.raises(ValueError, match='revision_conflict'):
        visual(env, saved, entry_settings=[{'policy_id': policy['policy_id'],
            'expected_revision': policy['revision'] + 1, 'desired_status': 'disabled'}])
    assert store.read_partition_snapshot(env.card['unit_id'], space_id='main') == before


def test_pause_survives_removing_all_events_then_adding_one(graph_author):
    env = graph_author
    first = visual(env, response_enabled=False)
    env.definition['graph']['transitions'][0]['trigger'] = {'event_id': 'user.request', 'where': {}}
    second = visual(env, first)
    assert second['response_enabled'] is False and not second['entry_policy_ids']
    env.definition['graph']['transitions'][0]['trigger'] = {'event_id': 'sensor.signal', 'where': {'detected': False}}
    third = visual(env, second)
    policy, = active(env)
    assert third['response_enabled'] is False and policy['desired_status'] == 'disabled'


def test_library_delete_retires_derived_listener(graph_author):
    env = graph_author
    saved = visual(env)
    service.remove_record(saved['teaching_id'], saved['revision'], env.catalog['hash'], env.session)
    assert active(env) == []


def test_delete_legacy_library_graph_does_not_require_missing_browser_policy_settings(graph_author):
    env = graph_author
    saved = visual(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][saved['teaching_id']]['entry_policy_ids'] = []
    service.remove_record(saved['teaching_id'], saved['revision'], env.catalog['hash'], env.session)
    assert active(env) == []


@pytest.mark.asyncio
async def test_compiled_entry_starts_once_then_waits_for_new_internal_event(graph_author):
    from cloud.agents.common.training.responses.runtime import prepare_response
    from cloud.agents.common.training.workflow import run_training_workflow
    env = graph_author
    env.definition['graph']['transitions'][1]['trigger']['where'] = {'detected': True}
    saved = visual(env)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][saved['teaching_id']]['loaded_revision'] = saved['revision']
    saved['loaded_revision'] = saved['revision']
    policy, = active(env)
    occurrence = env.event()
    selected = prepare_response(occurrence, [policy], [saved], env.catalog,
                                {'state': env.state, 'state_fresh': True})
    assert len(selected['candidates']) == 1
    context = replace(env.context, actor='agent', origin_kind='agent_autonomous', response_policy_id=policy['policy_id'],
        response_policy_revision=policy['revision'], response_entry_node='start', trigger_event=occurrence)
    prepared = {**env.prepared, 'record': saved, 'training_ref': saved['teaching_id'],
        'training_revision': saved['revision'], 'trigger_event': occurrence,
        'response_policy_id': policy['policy_id'], 'response_policy_revision': policy['revision'],
        'response_entry_node': 'start'}
    result = await run_training_workflow(prepared, context, run_id='compiled-start',
        snapshot=lambda: env.state, execute=env.execute)
    assert result.get('behavior_graph_waiting'), result
    assert [call[0] for call in env.calls] == ['UP']


def test_explicit_orphan_projection_requires_versions_and_cannot_adopt_owned_policy(policy_env):
    env = policy_env
    policy = responses.save(env.payload, env.session)['policy']
    trigger = {'event_id': 'sensor.signal', 'where': {'detected': False}}
    graph = {'entry': 'ready', 'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'idle'}],
        'terminals': [], 'transitions': [{'id': 'act', 'source': 'ready', 'target': 'ready',
            'trigger': trigger, 'steps': deepcopy(env.records[0]['definition']['steps']), 'completion': 'finish'}]}
    request = {'unit_id': env.card['unit_id'], 'capability_hash': env.catalog['hash'],
        'name': '显式编辑旧响应', 'expected_revision': 0, 'policy_ids': [policy['policy_id']],
        'behavior': {'name': '显式编辑旧响应', 'expected_revision': 0,
                     'definition': {'graph': graph}}}
    with pytest.raises(ValueError, match='graph_policy_ids_are_read_only'):
        workboards.save(request, env.session)
    request['entry_settings'] = [{'policy_id': policy['policy_id'], 'expected_revision': policy['revision'],
                                  'desired_status': 'disabled'}]
    saved = workboards.save(request, env.session)
    assert saved['policies'][0]['definition']['trigger'] == trigger
    assert saved['policies'][0]['desired_status'] == 'disabled'
    owned = saved['policies'][0]
    request.update(policy_ids=[owned['policy_id']], entry_settings=[{
        'policy_id': owned['policy_id'], 'expected_revision': owned['revision'], 'desired_status': 'disabled'}])
    with pytest.raises(ValueError, match='graph_policy_ids_are_read_only'):
        workboards.save(request, env.session)


def test_timer_first_behavior_cannot_be_reused_as_internal_wait(graph_author):
    env = graph_author
    env.definition['graph']['transitions'][0]['trigger'] = {
        'event_id': 'system.timer', 'where': {'kind': 'delay', 'minutes': 1}}
    child = visual(env)
    graph = {'entry': 'start', 'terminals': ['done'], 'nodes': [
        {'id': 'start', 'field': 'pose', 'value': 'idle'}, {'id': 'done', 'field': 'pose', 'value': 'idle'}],
        'transitions': [{'id': 'call', 'source': 'start', 'target': 'done',
                         'behavior': {'teaching_id': child['teaching_id'], 'completion': 'return'}}]}
    with pytest.raises(ValueError, match='timer_entry_requires_root_execution'):
        visual(env, definition={'graph': graph}, save_id='parent-timer-reference')
