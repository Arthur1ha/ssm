"""Execution lifecycle facts use real Graph identities and isolated fixtures."""
from copy import deepcopy

import pytest

from cloud.agents.common.training import execution_events as events, store
from cloud.agents.common.training.graph_runtime import active_event_intent, prepare_event_resume, cancel_active_behavior
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401
from cloud.agents.common.training.hierarchy_checks import hierarchy
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.run_index import FileRunIndex
from cloud.cards.builder import build_card_from_manifest
from edge.lamp_contract import FSM_VERSION


@pytest.fixture
def occurrences():
    captured = []
    events.configure_event_sink(lambda rows: captured.extend(deepcopy(rows)))
    yield captured
    events.configure_event_sink(None)


def phases(rows):
    return [(row['values']['execution_id'], row['values']['phase']) for row in rows]


@pytest.mark.asyncio
async def test_wait_resume_and_completed_replay_publish_one_start_and_one_end(graph_env, occurrences):
    env = graph_env
    first = await run(env)
    assert first['behavior_graph_waiting']
    assert phases(occurrences) == [('graph-behavior', 'started')]
    start = occurrences[0]
    assert start['id'] == 'device.execution' and start['source_unit_id'] == env.card['unit_id']
    assert start['values']['execution_kind'] == 'behavior'
    assert start['values']['run_id'] == start['source_request_id'] == 'whole-graph'
    assert start['values']['revision'] == start['values']['teaching_revision'] == 1
    assert start['goal_revision'] == env.context.goal_revision
    assert start['deadline'] == start['ts'] + 5
    await run(env)
    assert len(occurrences) == 1
    prepared, context, _ = prepare_event_resume(
        active_event_intent(env.card['unit_id'], env.event(), env.state), env.context)
    done = await run(env, prepared, context)
    assert done['behavior_graph_finished']
    assert phases(occurrences) == [('graph-behavior', 'started'), ('graph-behavior', 'ended')]
    await run(env)
    assert len(occurrences) == 2
    assert {effect['action'] for effect in occurrences[-1]['causal_chain']} >= {'UP', 'DOWN'}


@pytest.mark.asyncio
@pytest.mark.parametrize('completion', ['return', 'finish'])
async def test_child_and_parent_keep_distinct_invocation_and_terminal_identities(graph_env, occurrences, completion):
    env = graph_env
    hierarchy(env, completion=completion)
    await run(env)
    assert phases(occurrences) == [('graph-behavior', 'started'), ('child-behavior', 'started')]
    child = occurrences[1]['values']
    assert child['run_id'] != 'whole-graph'
    assert child['root_run_id'] == child['parent_run_id'] == 'whole-graph'
    prepared, context, _ = prepare_event_resume(
        active_event_intent(env.card['unit_id'], env.event(), env.state), env.context)
    await run(env, prepared, context)
    assert phases(occurrences) == [
        ('graph-behavior', 'started'), ('child-behavior', 'started'),
        ('child-behavior', 'ended'), ('graph-behavior', 'ended')]


@pytest.mark.asyncio
async def test_task_root_uses_board_identity_instead_of_internal_behavior(graph_env, occurrences):
    env = graph_env
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['workboards']['welcome-task'] = {
            'board_id': 'welcome-task', 'unit_id': env.card['unit_id'], 'space_id': 'main',
            'name': '迎宾', 'revision': 3, 'behavior_id': env.record['teaching_id'],
            'desired_status': 'enabled', 'created_at': 0, 'updated_at': 0}
    await run(env)
    assert phases(occurrences) == [('welcome-task', 'started')]
    assert occurrences[0]['values']['execution_kind'] == 'task'
    assert occurrences[0]['values']['revision'] == 3
    assert occurrences[0]['values']['teaching_id'] == env.record['teaching_id']
    assert occurrences[0]['values']['teaching_revision'] == 1


@pytest.mark.asyncio
async def test_explicit_repeated_child_calls_are_distinct_process_occurrences(graph_env, occurrences):
    env = graph_env
    hierarchy(env, chain=True)
    definition = deepcopy(env.record['definition'])
    definition['graph']['nodes'][-1]['value'] = 'idle'
    definition['graph']['transitions'][-1] = {
        'id': 'call-again', 'source': 'returned', 'target': 'done', 'steps': [],
        'behavior': {'teaching_id': 'child-behavior', 'completion': 'return'}}
    definition = validate_definition(definition, env.catalog)
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']]['definition'] = definition
    env.record['definition'] = definition
    env.prepared['record'] = env.record
    assert (await run(env))['behavior_graph_finished']
    assert phases(occurrences) == [
        ('graph-behavior', 'started'), ('child-behavior', 'started'), ('child-behavior', 'ended'),
        ('child-behavior', 'started'), ('child-behavior', 'ended'), ('graph-behavior', 'ended')]
    children = [row['values']['run_id'] for row in occurrences
                if row['values']['execution_id'] == 'child-behavior' and row['values']['phase'] == 'started']
    assert len(set(children)) == 2


@pytest.mark.asyncio
async def test_wait_cancellation_is_a_single_confirmed_terminal(graph_env, occurrences):
    env = graph_env
    await run(env)
    cancel_active_behavior(env.card['unit_id'])
    cancel_active_behavior(env.card['unit_id'])
    assert phases(occurrences) == [('graph-behavior', 'started'), ('graph-behavior', 'cancelled')]


@pytest.mark.asyncio
async def test_cancel_revokes_pointer_before_publication_and_cannot_resume_from_sink(graph_env, occurrences):
    env = graph_env
    await run(env)
    def observe_revocation(rows):
        assert FileRunIndex().active_behavior(env.card['unit_id']) is None
        assert active_event_intent(env.card['unit_id'], env.event(), env.state) is None
        occurrences.extend(deepcopy(rows))
    events.configure_event_sink(observe_revocation)
    cancel_active_behavior(env.card['unit_id'])
    assert phases(occurrences)[-1] == ('graph-behavior', 'cancelled')


@pytest.mark.asyncio
async def test_cancel_does_not_publish_from_stale_wait_checkpoint_during_active_resume(graph_env, occurrences):
    env = graph_env
    await run(env)
    index, saver = FileRunIndex(), FileCheckpointSaver()
    pointer = index.active_behavior(env.card['unit_id'])
    # This is the resume interval before its next checkpoint is committed:
    # the physical invocation owns the run lock, but the saved head is a wait.
    async with saver.async_run_lock(pointer['thread_id']):
        head = saver.get_tuple({'configurable': {'thread_id': pointer['thread_id']}})
        assert head.checkpoint['channel_values']['waiting']
        with saver.try_run_lock(pointer['thread_id']) as acquired:
            assert not acquired
        cancel_active_behavior(env.card['unit_id'])
        assert index.active_behavior(env.card['unit_id']) is None
        assert phases(occurrences) == [('graph-behavior', 'started')]
    with saver.try_run_lock(pointer['thread_id']) as acquired:
        assert acquired
    assert phases(occurrences) == [('graph-behavior', 'started')]


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome,expected', [('error', 'failed'), ('unknown', None), ('timeout', None)])
async def test_real_failure_and_uncertainty_are_distinct(graph_env, occurrences, outcome, expected):
    env = graph_env
    async def execute(*_args):
        return {'result': outcome}
    await run(env, execute=execute)
    assert phases(occurrences) == [('graph-behavior', 'started')] + (
        [('graph-behavior', expected)] if expected else [])


@pytest.mark.asyncio
async def test_ordered_behavior_emits_once_and_preserves_physical_receipts(graph_env, occurrences):
    env = graph_env
    record = deepcopy(env.record)
    record['teaching_id'] = 'ordered-behavior'
    record['definition']['steps'] = [deepcopy(edge['steps'][0])
                                   for edge in record['definition']['graph']['transitions']]
    record['definition']['graph'] = None
    record = store.commit(record, expected_revision=0, proposal_id='ordered-fixture')
    prepared = {**env.prepared, 'record': record, 'training_ref': record['teaching_id'],
                'steps': record['definition']['steps']}
    async def execute():
        return await run_training_workflow(prepared, env.context, run_id='ordered-run',
            snapshot=lambda: env.state, execute=env.execute)
    assert (await execute())['result'] == 'ok'
    assert (await execute())['replayed']
    assert phases(occurrences) == [('ordered-behavior', 'started'), ('ordered-behavior', 'ended')]
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']


def test_start_trigger_cycle_is_blocked_before_publishing_another_start(graph_env, occurrences):
    env = graph_env
    original = events.bind_execution(env.record, env.context, 'first')
    events.start_execution(original)
    cause = occurrences[-1]
    repeated = events.bind_execution(env.record, env.context, 'second', cause=cause)
    with pytest.raises(ValueError, match='event_execution_cycle'):
        events.start_execution(repeated)
    events.finish_execution(repeated, {'result': 'blocked'})
    assert phases(occurrences) == [('graph-behavior', 'started')]


@pytest.mark.parametrize('result', [
    {'result': 'ok', 'status': 'waiting'}, {'result': 'ok', 'behavior_graph_waiting': True},
    {'result': 'ok', 'device_result': 'accepted'},
    {'result': 'error', 'confirmation_scope': 'request'},
    {'result': 'cancelled', 'physical_stop': 'unknown'},
    {'result': 'cancelled', 'stop': {'result': 'ok', 'physical_stop': 'unknown'}},
    {'result': 'blocked', 'stop': {'result': 'blocked'}},
    {'result': 'error', 'last_step_result': {'result': 'unknown'}},
])
def test_waits_acceptance_and_unknown_stops_are_not_terminal_events(result):
    assert events.terminal_phase(result) is None


def test_continuous_blink_requires_a_later_confirmed_output_to_end():
    blink = {'action': 'BLINK', 'params': {'count': 0}, 'result': {'result': 'ok'}}
    assert events.terminal_phase({'result': 'ok'}, steps=[blink]) is None
    assert events.terminal_phase({'result': 'cancelled'}, steps=[blink]) is None
    off = {'action': 'TURN_OFF', 'params': {}, 'result': {'result': 'ok'}}
    assert events.terminal_phase({'result': 'ok'}, steps=[blink, off]) == 'ended'
    assert events.terminal_phase({'result': 'ok'}, steps=[{**blink, 'params': {'count': 3}}]) == 'ended'


def test_optional_sink_failure_cannot_change_execution_and_is_not_retried(graph_env, occurrences):
    env = graph_env
    def unavailable(_rows):
        raise RuntimeError('sink unavailable')
    events.configure_event_sink(unavailable)
    binding = events.bind_execution(env.record, env.context, 'sink-failure')
    events.start_execution(binding)
    events.finish_execution(binding, {'result': 'ok'})
    events.configure_event_sink(lambda rows: occurrences.extend(rows))
    events.start_execution(binding)
    events.finish_execution(binding, {'result': 'ok'})
    assert occurrences == []


def test_optional_ledger_read_failure_cannot_abort_execution(graph_env, monkeypatch):
    binding = events.bind_execution(graph_env.record, graph_env.context, 'ledger-failure')
    def unavailable(*_args):
        raise OSError('ledger unavailable')
    monkeypatch.setattr(events.FileEffectLedger, 'read', unavailable)
    events.start_execution(binding)
    events.finish_execution(binding, {'result': 'ok'})


@pytest.mark.asyncio
@pytest.mark.parametrize('count,outcome,observed,expected', [
    (3, 'ok', 'OFF', 'ok'), (3, 'ok', 'ON', 'blocked'),
    (0, 'ok', 'OFF', 'blocked'), (3, 'unknown', 'OFF', 'unknown'),
    (3, 'accepted', 'OFF', 'blocked'),
])
async def test_finite_blink_graph_finishes_at_confirmed_declared_restore_state(
        graph_env, occurrences, monkeypatch, count, outcome, observed, expected):
    env = graph_env
    from cloud.agents.common.training import service
    import time
    card = build_card_from_manifest({'unit_id': 'finite-lamp', 'name': '灯', 'firmware_ver': 'test',
        'agent_type': 'actuator', 'fsm_version': FSM_VERSION,
        'capabilities': [{'action': action} for action in ('SET_STEADY', 'TURN_OFF', 'BLINK')]})
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    edge = next(row for row in catalog['transitions'] if row['action'] == 'BLINK' and row['src'] == 'OFF')
    definition = validate_definition({'origins': ['user_delegated'], 'graph': {
        'entry': 'off', 'terminals': [], 'nodes': [
            {'id': 'off', 'field': 'ism', 'value': 'OFF'},
            {'id': 'blinking', 'field': 'ism', 'value': 'BLINKING'}],
        'transitions': [{'id': 'flash', 'source': 'off', 'target': 'blinking', 'completion': 'finish',
            'steps': [{'transition_ids': [edge['id']], 'defaults': {'count': count}}]}]}}, catalog)
    record = store.commit({'schema_version': 2, 'unit_id': card['unit_id'], 'space_id': 'main',
        'teaching_id': 'flash-behavior', 'revision': 1, 'name': '闪烁', 'source_text': 'test',
        'definition': definition, 'desired_status': 'enabled', 'capability_hash': catalog['hash'],
        'loaded_revision': 1, 'history': [], 'created_at': 0, 'updated_at': 0},
        expected_revision=0, proposal_id='flash-fixture')
    prepared = {'unit_id': card['unit_id'], 'record': record, 'catalog': catalog,
                'steps': [], 'training_ref': record['teaching_id'], 'training_revision': 1,
                'training_overrides': {}}
    state = {'ism': 'OFF', '_received_at': time.time(), 'connected': True, 'epoch': 'lamp-connection'}
    async def execute(*_args):
        state['ism'] = observed
        return {'result': outcome}
    result = await run_training_workflow(prepared, env.context, run_id='finite-blink',
        snapshot=lambda: state, execute=execute)
    assert result['result'] == expected
    ended = [row for row in occurrences if row['values']['phase'] == 'ended']
    assert bool(ended) == (expected == 'ok')
