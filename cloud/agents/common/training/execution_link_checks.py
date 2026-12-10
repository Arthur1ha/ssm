"""Saved user objects link real executor phases to another device's Graph.

Only physical calls are fixtures. Proposals, confirmation, loading, event
matching, execution checkpoints and deduplication use the production paths.
"""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import time

import pytest

from cloud.agents.common.training import catalog as catalogs, service, store, tools
from cloud.agents.common.training.board import prepare_saved
from cloud.agents.common.training.events import event_sources_for
from cloud.agents.common.training.execution_events import configure_event_sink
from cloud.agents.common.training.peer_action_chain_checks import native_board
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.responses.runtime import prepare_response, response_run_id
from cloud.agents.common.training.responses.service import list_policies
from cloud.agents.common.training.shared_event_checks import lamp
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.go2.card import _build_go2_card
from cloud.space.execution import ExecutionContext


@pytest.fixture
def execution_link(monkeypatch, tmp_path):
    for name in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR', 'SPACE_DATA_DIR', 'GO2_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    source, target = _build_go2_card(), lamp('linked-lamp')
    cards = {row['unit_id']: row for row in (source, target)}

    def sources(card, *_args):
        return event_sources_for(card, cards=cards, source_partitions={
            unit: store.read_partition_snapshot(unit, space_id='main') for unit in cards})

    monkeypatch.setattr(catalogs, 'event_sources_for', sources)
    monkeypatch.setattr(service, '_target', lambda unit, _space: cards[unit])
    monkeypatch.setattr(service, '_targets', lambda _space: cards)
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    source_catalog = catalogs.catalog_for(source)
    hello = next(row for row in source_catalog['transitions']
                 if row['action'] == 'Hello' and row['src'] == 'standing')
    definition = validate_definition({'origins': ['user_delegated', 'agent_autonomous'],
        'reusable': True, 'graph': {'entry': 'ready', 'terminals': [],
            'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'standing'}],
            'transitions': [{'id': 'welcome', 'source': 'ready', 'target': 'ready',
                'trigger': None, 'completion': 'finish', 'steps': [
                    {'transition_ids': [hello['id']], 'defaults': {}},
                    {'transition_ids': [hello['id']], 'defaults': {}}]}]}}, source_catalog)
    record = store.commit({'schema_version': 2, 'unit_id': source['unit_id'], 'space_id': 'main',
        'teaching_id': 'welcome-behavior', 'revision': 1, 'name': '迎宾', 'source_text': '迎宾流程',
        'definition': definition, 'desired_status': 'enabled', 'capability_hash': source_catalog['hash'],
        'loaded_revision': None, 'history': [], 'created_at': 0, 'updated_at': 0},
        expected_revision=0, proposal_id='source-fixture')
    events = []
    configure_event_sink(lambda occurrences: events.extend(deepcopy(occurrences)))
    try:
        yield SimpleNamespace(source=source, target=target, cards=cards,
                              record=record, source_catalog=source_catalog, events=events)
    finally:
        configure_event_sink(None)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['behavior', 'task'])
@pytest.mark.parametrize('phase', ['started', 'ended', 'failed', 'cancelled'])
async def test_saved_execution_phase_runs_other_device_once(execution_link, kind, phase):
    env = execution_link
    if kind == 'task':
        with store.partition_lock('go2', space_id='main', write=True) as data:
            data['workboards']['welcome-task'] = {
                'board_id': 'welcome-task', 'unit_id': 'go2', 'space_id': 'main',
                'name': '迎宾任务', 'revision': 1, 'policy_ids': [],
                'behavior_id': env.record['teaching_id'], 'desired_status': 'enabled',
                'created_at': 0, 'updated_at': 0}
    reference = 'welcome-task' if kind == 'task' else env.record['teaching_id']
    catalog = catalogs.catalog_for(env.target)
    board = native_board(catalog, 'go2', 'Hello', {'r': 100, 'g': 160, 'b': 255, 'count': 3})
    trigger = {'event_id': 'device.execution', 'where': {
        'source_unit_id': 'go2', 'execution_kind': kind, 'execution_id': reference, 'phase': phase}}
    for entry in board['entries']:
        entry['trigger'] = deepcopy(trigger)
    for edge in board['behavior']['definition']['graph']['transitions']:
        edge['trigger'] = deepcopy(trigger)
    session = {'session_id': 'execution-editor', 'actor': 'admin', 'space_id': 'main',
               'expires_at': time.time() + 300}
    session['training_source'] = service.UserText(session['session_id'], '以后皮皮狗迎宾时灯闪烁三次')
    proposed = service.propose({'unit_id': env.target['unit_id'], 'capability_hash': catalog['hash'],
                                'boards': [board]}, session)
    saved = service.confirm(proposed['proposal_id'], 0, session)
    target_record = saved['behaviors'][0]
    service.acknowledge(env.target['unit_id'], {target_record['teaching_id']: {
        'revision': target_record['revision'], 'capability_hash': target_record['capability_hash']}},
        service.ExecutorContext('lamp', 'main'))

    context = ExecutionContext('execution-user', 'visitor', False, expires_at=int(time.time() + 300))
    prepared = prepare_saved({'teaching_id': env.record['teaching_id'], 'revision': 1},
                             env.source, context, request_id='source-welcome')
    context = replace(context, manual_behavior=prepared)
    source_calls = []

    async def source_execute(action, params, trusted, request_id):
        source_calls.append(request_id)
        if phase == 'failed':
            return {'result': 'error', 'error': 'fixture_device_failure', 'dispatch_status': 'not_dispatched'}
        if phase == 'cancelled':
            return {'result': 'cancelled', 'dispatch_status': 'not_dispatched'}
        return {'result': 'ok', 'confirmation_scope': 'completion'}

    snapshot = {'body_state': 'standing', 'body_telemetry_fresh': True,
                'connected': True, 'epoch': 'execution-connection'}
    await run_training_workflow(prepared, context, run_id='source-welcome',
                               snapshot=lambda: snapshot, execute=source_execute)
    event = next(row for row in env.events if row['values']['phase'] == phase)
    assert event['values']['execution_kind'] == kind
    assert event['values']['execution_id'] == reference
    assert event['values']['teaching_revision'] == 1
    assert event['goal_revision'] == context.goal_revision
    assert len(source_calls) == (1 if phase in {'failed', 'cancelled'} else 2)

    records = store.list_records(env.target['unit_id'], space_id='main')
    policies = list_policies(env.target['unit_id'])
    response = prepare_response(event, policies, records, catalog,
        {'state': {'ism': 'OFF'}, 'state_fresh': True})
    candidate = response['candidates'][0]
    policy = response['policy']
    autonomous = replace(context, session_id='linked-response', origin_kind='agent_autonomous', manual_behavior=None,
        response_policy_id=policy['policy_id'], response_policy_revision=policy['revision'],
        response_entry_node=candidate.get('entry_node'), trigger_event=event)
    application = await tools.prepare_training_application({
        'unit_id': env.target['unit_id'], 'teaching_id': target_record['teaching_id'],
        'revision': target_record['revision']}, autonomous)
    target_calls = []

    async def target_execute(action, params, trusted, request_id):
        assert action == 'BLINK' and params['count'] == 3
        target_calls.append(request_id)
        return {'result': 'ok', 'confirmation_scope': 'completion'}

    async def apply():
        return await run_training_workflow(application, autonomous,
            run_id=response_run_id(env.target['unit_id'], event['event_id']),
            snapshot=lambda: {'ism': 'OFF', 'connected': True, 'epoch': 'lamp-connection',
                              '_received_at': time.time()},
            execute=target_execute)

    result = await apply()
    assert result['result'] == 'ok' and result['behavior_graph_finished'], str(result)
    assert (await apply())['replayed']
    assert len(target_calls) == 1
    assert len({row['event_id'] for row in env.events}) == len(env.events)
