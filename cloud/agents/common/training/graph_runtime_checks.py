"""Event Graphs persist waits and reuse the original physical step boundary."""
from copy import deepcopy
from dataclasses import replace
import time
from types import SimpleNamespace
import asyncio

import pytest

from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.graph_runtime import active_event_intent, prepare_event_resume, cancel_active_behavior
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.agents.common.run_index import FileRunIndex
from cloud.space.execution import ExecutionContext
from cloud.go2.command_request_checks import device  # noqa: F401
from cloud.agents.common.training.lamp_contract_checks import lamp_training  # noqa: F401


@pytest.fixture
def graph_env(monkeypatch, tmp_path):
    for name in ('SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_CHECKPOINT_DIR',
                 'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr('cloud.agents.common.training.catalog.event_sources_for', lambda *_a, **_k: [])
    card = {'unit_id': 'graph-test', 'agent_type': 'robot',
        'observations': [{'id': 'sensor.signal', 'fields': {'detected': 'boolean'}}],
        'state_machine': {'regions': [{'id': 'body', 'state_field': 'pose',
            'states': ['idle', 'active'], 'transitions': [
                {'src': 'idle', 'dst': 'active', 'trigger': 'UP', 'action': 'UP'},
                {'src': 'active', 'dst': 'idle', 'trigger': 'DOWN', 'action': 'DOWN'}]}]}}
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    monkeypatch.setattr(service, '_targets', lambda *_args: {card['unit_id']: card})
    edges = {row['action']: row['id'] for row in catalog['transitions']}
    def step(action):
        return {'transition_ids': [edges[action]], 'conditions': [], 'defaults': {}, 'goal_state': None}
    definition = validate_definition({'reusable': True, 'steps': [], 'origins': ['user_delegated', 'agent_autonomous'],
        'trigger': None, 'situation': None, 'emotion': None, 'cooldown_s': None,
        'graph': {'entry': 'start', 'terminals': ['finished'], 'nodes': [
            {'id': 'start', 'field': 'pose', 'value': 'idle'},
            {'id': 'waiting', 'field': 'pose', 'value': 'active'},
            {'id': 'finished', 'field': 'pose', 'value': 'idle'}],
            'transitions': [
                {'id': 'rise', 'source': 'start', 'target': 'waiting', 'trigger': None,
                 'conditions': [], 'steps': [step('UP')]},
                {'id': 'lower', 'source': 'waiting', 'target': 'finished',
                 'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
                 'conditions': [], 'steps': [step('DOWN')]}]}}, catalog)
    record = store.commit({'schema_version': 2, 'unit_id': card['unit_id'], 'space_id': 'main',
        'teaching_id': 'graph-behavior', 'revision': 1, 'name': 'graph', 'source_text': 'test',
        'definition': definition, 'desired_status': 'enabled', 'capability_hash': catalog['hash'],
        'loaded_revision': 1, 'history': [], 'created_at': 0, 'updated_at': 0},
        expected_revision=0, proposal_id='fixture')
    context = ExecutionContext('graph-user', 'visitor', False, expires_at=int(time.time() + 300))
    prepared = {'unit_id': card['unit_id'], 'record': record, 'catalog': catalog,
        'steps': [], 'training_ref': record['teaching_id'], 'training_revision': 1, 'training_overrides': {}}
    state = {'pose': 'idle', 'connected': True, 'epoch': 'connection-1'}
    calls = []
    async def execute(action, params, trusted, request_id):
        from cloud.agents.common.training.responses.service import list_policies
        allowed = service.evaluate_execution(card, state, action, params, trusted,
            store.list_records(card['unit_id'], space_id='main'), lambda *_: (True, None),
            response_policies=list_policies(card['unit_id']))
        assert allowed['allowed'], allowed
        calls.append((action, request_id, trusted))
        state['pose'] = 'active' if action == 'UP' else 'idle'
        return {'result': 'ok'}
    def event(**changes):
        now = time.time()
        return {'id': 'sensor.signal', 'event_id': 'signal-1', 'ts': now,
                'deadline': now + 5, 'values': {'detected': True}, 'goal_revision': 0, **changes}
    return SimpleNamespace(card=card, catalog=catalog, record=record, context=context,
        prepared=prepared, state=state, calls=calls, execute=execute, event=event)


async def run(env, prepared=None, context=None, **callbacks):
    return await run_training_workflow(prepared or env.prepared, context or env.context,
        run_id='whole-graph', snapshot=lambda: env.state,
        execute=callbacks.pop('execute', env.execute), **callbacks)


@pytest.mark.asyncio
async def test_graph_wait_does_not_execute_later_edge_until_fresh_event(graph_env):
    env = graph_env
    first = await run(env)
    assert first['result'] == 'ok' and first['behavior_graph_waiting']
    assert first['node_id'] == 'waiting' and [call[0] for call in env.calls] == ['UP']
    assert (await run(env))['replayed'] and len(env.calls) == 1
    event = env.event()
    intent = active_event_intent(env.card['unit_id'], event, env.state)
    assert intent and intent['matched']
    prepared, context, run_id = prepare_event_resume(intent, env.context)
    assert run_id == 'whole-graph'
    result = await run(env, prepared, context)
    assert result['result'] == 'ok' and result['behavior_graph_finished']
    assert result['node_id'] == 'finished'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']
    assert env.calls[0][1] != env.calls[1][1]
    assert env.calls[1][2].training_graph_event['event_id'] == event['event_id']
    assert (await run(env))['replayed'] and len(env.calls) == 2
    assert active_event_intent(env.card['unit_id'], event, env.state)['replayed'], \
        'A consumed internal event cannot fall through to global rules after graph completion.'


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['ok', 'unknown', 'accepted_without_observation'])
async def test_finishing_self_loop_runs_once_and_requires_observed_completion(graph_env, outcome):
    env = graph_env
    definition = deepcopy(env.record['definition'])
    graph = definition['graph']
    graph['nodes'] = [graph['nodes'][0]]
    graph['terminals'] = []
    graph['transitions'] = [{'id': 'once', 'source': 'start', 'target': 'start', 'trigger': None,
        'conditions': [], 'completion': 'finish', 'steps': [
            *graph['transitions'][0]['steps'], *graph['transitions'][1]['steps']]}]
    definition = validate_definition(definition, env.catalog)
    # Transient execution retains all ordinary state, goal and checkpoint checks.
    prepared = {**env.prepared, 'record': {**env.record, 'definition': definition}, 'transient': True}
    calls = []
    async def execute(action, params, trusted, request_id):
        calls.append((action, request_id))
        if outcome == 'unknown':
            return {'result': 'unknown'}
        env.state['pose'] = 'active' if action == 'UP' or outcome == 'accepted_without_observation' else 'idle'
        return {'result': 'ok'}
    result = await run(env, prepared, execute=execute)
    assert result['behavior_graph_finished']
    assert result['result'] == {'ok': 'ok', 'unknown': 'unknown', 'accepted_without_observation': 'blocked'}[outcome]
    assert [call[0] for call in calls] == (['UP'] if outcome == 'unknown' else ['UP', 'DOWN'])
    replay = await run(env, prepared, execute=execute)
    assert replay['replayed'] and len(calls) <= 2


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['old_event', 'wrong_event', 'disconnect', 'connection_epoch', 'version'])
async def test_stale_or_invalid_graph_cannot_resume(graph_env, change):
    env = graph_env
    await run(env)
    event = env.event()
    if change == 'old_event':
        event['ts'] -= 10
    elif change == 'wrong_event':
        event['values'] = {'detected': False}
    elif change == 'disconnect':
        env.state['connected'] = False
    elif change == 'connection_epoch':
        env.state['epoch'] = 'connection-2'
    else:
        store.commit({**env.record, 'name': 'changed'}, expected_revision=1, proposal_id='changed')
    assert active_event_intent(env.card['unit_id'], event, env.state) is None
    assert len(env.calls) == 1


@pytest.mark.asyncio
async def test_missing_observed_target_is_blocked_not_waiting(graph_env):
    env = graph_env
    async def accepted(*_args):
        return {'result': 'accepted'}
    result = await run(env, execute=accepted)
    assert result['result'] == 'blocked'
    assert result['error'] == 'source_state_unavailable'
    assert not result['behavior_graph_waiting']


@pytest.mark.asyncio
async def test_matching_body_value_without_fresh_telemetry_is_not_completion(graph_env):
    env = graph_env
    definition = deepcopy(env.record['definition'])
    for node in definition['graph']['nodes']:
        node['field'] = 'body_state'
    env.state.update(body_state='idle', body_telemetry_fresh=True)
    env.card['state_machine']['regions'][0]['state_field'] = 'body_state'
    env.catalog = catalog_for(env.card)
    env.record = {**env.record, 'definition': definition, 'capability_hash': env.catalog['hash']}
    env.prepared.update(record=env.record, catalog=env.catalog, transient=True)
    context = replace(env.context, manual_behavior=env.prepared)
    async def execute(*_args):
        env.state.update(body_state='active', body_telemetry_fresh=False)
        return {'result': 'ok'}
    result = await run(env, context=context, execute=execute)
    assert result['result'] == 'blocked' and result['error'] == 'state_unknown'
    assert not result['behavior_graph_waiting']


@pytest.mark.asyncio
async def test_unknown_graph_action_queries_original_request_without_redispatch(graph_env):
    env = graph_env
    calls, queries = [], []
    async def unknown(*args):
        calls.append(args)
        return {'result': 'unknown', 'task_id': 'original-task'}
    def observe(receipt):
        queries.append(receipt['request_id'])
        return {'result': 'ok', 'task_id': 'original-task'}
    result = await run(env, execute=unknown, observe=observe)
    assert result['result'] == 'unknown'
    replay = await run(env, execute=unknown, observe=observe)
    assert replay['replayed'] and replay['last_step_result']['task_id'] == 'original-task'
    assert len(calls) == 1 and queries == [calls[0][3]]


@pytest.mark.asyncio
async def test_automatic_event_authority_renews_without_extending_manual_authority(graph_env):
    env = graph_env
    from cloud.agents.common.training.responses.service import save
    policy = save({'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '自动启动行为', 'definition': {
            'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
            'mode': 'fixed', 'candidates': [{'teaching_id': env.record['teaching_id'], 'revision': 1}]}},
        {'session_id': 'editor', 'actor': 'admin', 'space_id': 'main', 'expires_at': time.time() + 300})['policy']
    occurrence = env.event(event_id='start-signal', values={'detected': False})
    auto = replace(env.context, origin_kind='agent_autonomous', actor='visitor',
        response_policy_id=policy['policy_id'], response_policy_revision=1, trigger_event=occurrence)
    prepared = {**env.prepared, 'response_policy_id': policy['policy_id'],
                'response_policy_revision': 1, 'trigger_event': occurrence}
    await run(env, prepared=prepared, context=auto)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    fresh = replace(auto, actor='admin', persist=True, expires_at=int(time.time() + 60))
    _, restored, _ = prepare_event_resume(intent, fresh)
    assert restored.actor == 'visitor' and restored.persist is False
    assert restored.expires_at == fresh.expires_at


@pytest.mark.asyncio
async def test_autonomous_behavior_requires_policy_before_creating_a_run_or_effect(graph_env):
    env = graph_env
    result = await run(env, context=replace(env.context, origin_kind='agent_autonomous'))
    assert result == {'result': 'blocked', 'error': 'response_policy_required'}
    assert env.calls == []
    assert FileRunIndex().active_behavior(env.card['unit_id']) is None


@pytest.mark.asyncio
async def test_cancel_after_event_selection_cannot_resume_old_graph(graph_env):
    env = graph_env
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    prepared, context, _ = prepare_event_resume(intent, env.context)
    cancel_active_behavior(env.card['unit_id'])
    result = await run(env, prepared, context)
    assert result['result'] == 'cancelled'
    assert len(env.calls) == 1


def change_graph(env, definition):
    checked = validate_definition(definition, env.catalog)
    env.record = store.commit({**env.record, 'definition': checked},
        expected_revision=env.record['revision'], proposal_id='change-graph')
    env.prepared.update(record=env.record, training_revision=env.record['revision'])


@pytest.mark.asyncio
async def test_event_consumed_once_across_nodes_and_loop_visits(graph_env):
    env = graph_env
    definition = deepcopy(env.record['definition'])
    graph = definition['graph']
    graph['terminals'] = []
    graph['nodes'][-1]['id'] = 'again'
    graph['transitions'][1]['target'] = 'again'
    graph['transitions'].append({**deepcopy(graph['transitions'][0]), 'id': 'repeat',
        'source': 'again', 'target': 'waiting', 'trigger': deepcopy(graph['transitions'][1]['trigger'])})
    change_graph(env, definition)
    await run(env)
    event = env.event()
    prepared, context, _ = prepare_event_resume(active_event_intent(env.card['unit_id'], event, env.state), env.context)
    result = await run(env, prepared, context)
    assert result['behavior_graph_waiting'] and result['node_id'] == 'again'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']
    assert active_event_intent(env.card['unit_id'], event, env.state)['replayed']
    next_event = env.event(event_id='signal-2')
    prepared, context, _ = prepare_event_resume(active_event_intent(env.card['unit_id'], next_event, env.state), env.context)
    assert (await run(env, prepared, context))['behavior_graph_waiting']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN', 'UP']
    assert len({call[1] for call in env.calls}) == 3


@pytest.mark.asyncio
async def test_unknown_branch_guard_cannot_fall_back_to_known_branch(graph_env):
    env = graph_env
    definition = deepcopy(env.record['definition'])
    lower = definition['graph']['transitions'][1]
    lower['conditions'] = [{'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    alternative = deepcopy(lower)
    alternative.update(id='known', conditions=[{'field': 'pose', 'op': 'eq', 'value': 'active'}])
    definition['graph']['transitions'].append(alternative)
    change_graph(env, definition)
    await run(env)
    intent = active_event_intent(env.card['unit_id'], env.event(), env.state)
    prepared, context, _ = prepare_event_resume(intent, env.context)
    result = await run(env, prepared, context)
    assert result['error'] == 'behavior_condition_unknown'
    assert len(env.calls) == 1


def test_manual_graph_internal_sensor_event_ignores_global_reactive_gate(graph_env, monkeypatch):
    env = graph_env
    asyncio.run(run(env))
    event = env.event()
    from cloud.agents.lamp.workflows import runtime, reactive
    async def execute(prepared, context, *, run_id, agent):
        assert context.origin_kind == 'user_delegated'
        return await run(env, prepared, context)
    monkeypatch.setattr(runtime, 'run_training_behavior', execute)
    agent = SimpleNamespace(_autonomy_epoch=1, _peer_game_id=None,
        _device_online=lambda: True, _find_led_unit=lambda: env.card['unit_id'],
        _should_act=lambda: False, _state=SimpleNamespace(actuator_snapshot=lambda: {
            env.card['unit_id']: {'state': env.state}}))
    result = reactive.run_reactive_sensor_event(agent, {'kind': 'training_event',
        'trigger_event': event, 'autonomy_epoch': 1, 'eligible_at_arrival': False})
    assert result['status'] == 'ok'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']


def test_active_pointer_claim_is_atomic(graph_env):
    from concurrent.futures import ThreadPoolExecutor
    from cloud.agents.common.run_index import FileRunIndex
    index = FileRunIndex()
    with ThreadPoolExecutor(max_workers=2) as workers:
        claims = list(workers.map(lambda value: index.claim_active_behavior(
            'graph-test', 'main', value, 'thread-' + value, expected_run_id=None), ['first', 'second']))
    assert sum(claims) == 1


@pytest.mark.asyncio
async def test_go2_observer_graph_releases_parent_lease_and_resumes_after_person_leaves(
        graph_env, device, monkeypatch):
    from cloud.go2.card import _build_go2_card
    from cloud.go2 import service as go2_service, training_events
    from cloud.go2.tools import executor
    from cloud.agents.common.training.responses import service as response_service
    from cloud.api import intents
    robot, lease = device
    card = _build_go2_card()
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    monkeypatch.setattr(service, '_targets', lambda *_args: {'go2': card})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    monkeypatch.setattr(training_events, 'go2', robot)
    monkeypatch.setattr(training_events, 'control_lease', lease)
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *_a, **_k: {})
    def step(action, source):
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == source)
        return {'transition_ids': [edge['id']], 'conditions': [], 'defaults': {}}
    definition = validate_definition({'reusable': True, 'steps': [],
        'origins': ['user_delegated', 'agent_autonomous'], 'trigger': None,
        'situation': None, 'emotion': None, 'cooldown_s': None,
        'graph': {'entry': 'begin', 'terminals': ['finished'], 'nodes': [
            {'id': 'begin', 'field': 'body_state', 'value': 'standing'},
            {'id': 'seated', 'field': 'body_state', 'value': 'sitting'},
            {'id': 'finished', 'field': 'body_state', 'value': 'standing'}],
            'transitions': [
                {'id': 'greet_and_sit', 'source': 'begin', 'target': 'seated', 'trigger': None,
                 'conditions': [], 'steps': [step('Hello', 'standing'), step('Sit', 'standing')]},
                {'id': 'rise', 'source': 'seated', 'target': 'finished', 'conditions': [],
                 'trigger': {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Closed_Fist'}},
                 'steps': [step('RiseSit', 'sitting')]}]}}, catalog)
    record = store.commit({'schema_version': 2, 'teaching_id': 'go2-graph', 'unit_id': 'go2',
        'space_id': 'main', 'revision': 1, 'name': '人前互动', 'source_text': 'test',
        'definition': definition, 'desired_status': 'enabled', 'capability_hash': catalog['hash'],
        'loaded_revision': 1, 'history': [], 'created_at': 0, 'updated_at': 0},
        expected_revision=0, proposal_id='go2-fixture')
    saved = response_service.save({'unit_id': 'go2', 'expected_revision': 0, 'name': '看到人互动',
        'capability_hash': catalog['hash'], 'definition': {'mode': 'fixed',
            'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}},
            'candidates': [{'teaching_id': record['teaching_id'], 'revision': 1}]}},
        {'session_id': 'editor', 'actor': 'admin', 'space_id': 'main', 'expires_at': time.time() + 300})
    listener = training_events._ObservationTeachingListener()
    listener.configure(connected=True, owner_session_id='graph-user')
    listener._presence, listener._frame_ts = True, time.time()
    event = {'id': 'vision.person_presence', 'event_id': 'person-1', 'ts': time.time(),
             'deadline': time.time() + 5, 'values': {'detected': True}, 'goal_revision': 0}
    policy = saved['policy']
    context = replace(listener._context, expires_at=int(time.time() + 180),
        training_run_id='go2-whole', trigger_mode_epoch=listener._generation, trigger_event=event,
        response_policy_id=policy['policy_id'], response_policy_revision=policy['revision'])
    listener._dispatching_task = asyncio.current_task()
    listener._admitted_behavior = listener._behavior_identity(context)
    calls = []
    async def physical(name, arguments, *, context, request_id):
        command = arguments['cmd']
        calls.append(command)
        acquired = lease.acquire(context)
        go2_service.note_training_lease(context, acquired)
        assert listener.allows(context)
        robot.runtime.body('sitting' if command == 'Sit' else 'standing', confirmation='observed')
        if command == 'Hello':
            listener._presence, listener._frame_ts = False, 0
        return {'result': 'ok'}
    monkeypatch.setattr(executor, 'execute_tool', physical)
    prepared = {'unit_id': 'go2', 'record': record, 'catalog': catalog, 'steps': [],
        'training_ref': record['teaching_id'], 'training_revision': 1, 'training_overrides': {},
        'response_policy_id': policy['policy_id'], 'response_policy_revision': policy['revision'],
        'trigger_event': event}
    first = await go2_service.run_training_behavior(prepared, context, run_id='go2-whole',
                                                   availability=listener.allows)
    assert first['behavior_graph_waiting'] and calls == ['Hello', 'Sit']
    assert lease.snapshot() is None
    gesture = {'id': 'vision.hand_gesture', 'event_id': 'fist-1', 'ts': time.time(),
        'deadline': time.time() + 5, 'values': {'gesture': 'Closed_Fist'}, 'goal_revision': 0}
    internal = active_event_intent('go2', gesture, robot.state_snapshot())
    resumed, trusted, _ = prepare_event_resume(internal, context)
    result = await go2_service.run_training_behavior(resumed, trusted, run_id='go2-whole')
    assert result['behavior_graph_finished'] and calls == ['Hello', 'Sit', 'RiseSit']
    assert lease.snapshot() is None


def test_manual_lamp_graph_resumes_through_sensor_worker_and_original_wrapper(
        graph_env, lamp_training, monkeypatch):
    from cloud.agents.lamp.workflows import runtime, reactive
    from cloud.esp32 import tool_executor
    from cloud.cards import registry
    from cloud.api import intents
    card, catalog = lamp_training.card, lamp_training.catalog
    card['online'] = True
    monkeypatch.setattr(service, '_target', lambda *_args: card)
    monkeypatch.setattr(registry, 'get_registry', lambda: SimpleNamespace(
        get_card=lambda _uid: card, get_all_cards=lambda: {card['unit_id']: card}))
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *_a, **_k: {})
    def step(action, source):
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == source)
        return {'transition_ids': [edge['id']], 'conditions': [], 'defaults': {}}
    definition = validate_definition({'reusable': True, 'steps': [], 'origins': ['user_delegated'],
        'trigger': None, 'situation': None, 'emotion': None, 'cooldown_s': None,
        'graph': {'entry': 'off', 'terminals': ['finished'], 'nodes': [
            {'id': 'off', 'field': 'ism', 'value': 'OFF'},
            {'id': 'on', 'field': 'ism', 'value': 'ON'},
            {'id': 'finished', 'field': 'ism', 'value': 'OFF'}], 'transitions': [
                {'id': 'light_on', 'source': 'off', 'target': 'on', 'trigger': None,
                 'conditions': [], 'steps': [step('SET_STEADY', 'OFF')]},
                {'id': 'light_off', 'source': 'on', 'target': 'finished',
                 'trigger': {'event_id': 'sensor.sound_detected', 'where': {'detected': True}},
                 'conditions': [], 'steps': [step('TURN_OFF', 'ON')]}]}}, catalog)
    record = {**graph_env.record, 'unit_id': card['unit_id'], 'definition': definition,
              'capability_hash': catalog['hash']}
    prepared = {'unit_id': card['unit_id'], 'record': record, 'catalog': catalog, 'steps': [],
        'training_ref': record['teaching_id'], 'training_revision': 1, 'training_overrides': {}, 'transient': True}
    context = replace(graph_env.context, manual_behavior=prepared)
    state = {'ism': 'OFF', '_received_at': time.time()}
    agent = SimpleNamespace(_command_epoch=1, _autonomy_epoch=1, _peer_game_id=None,
        _training_behavior_run_id=None, _device_online=lambda: True,
        _should_act=lambda: False, get_autonomy_mode=lambda: 'manual', _in_user_hold=lambda: True,
        _find_led_unit=lambda: card['unit_id'], _state=SimpleNamespace(actuator_snapshot=lambda: {
            card['unit_id']: {'state': state}}))
    calls = []
    def physical(*, action, params, context, task_id, preflight, **_kwargs):
        assert preflight(state, params) is None
        checked = service.evaluate_execution(card, state, action, params, context,
            [], lambda *_args: (True, None))
        assert checked['allowed'], checked
        calls.append((action, task_id, context))
        state.update(ism='ON' if action == 'SET_STEADY' else 'OFF', _received_at=time.time())
        return {'result': 'ok', 'task_id': task_id}
    monkeypatch.setattr(tool_executor, 'execute_physical', physical)
    first = asyncio.run(runtime.run_training_behavior(prepared, context, run_id='whole-lamp', agent=agent))
    assert first['behavior_graph_waiting'] and agent._training_behavior_run_id is None
    result = reactive.run_reactive_sensor_event(agent, {'unit_id': 'source_sound',
        'payload': {'detected': True, 'ts': time.time()}, 'autonomy_epoch': 1,
        'eligible_at_arrival': False, 'goal_revision': 0})
    assert result['behavior_result']['behavior_graph_finished']
    assert [call[0] for call in calls] == ['SET_STEADY', 'TURN_OFF']
    assert all(call[2].origin_kind == 'user_delegated' for call in calls)
    assert calls[0][1] != calls[1][1]
    assert agent._training_behavior_run_id is None


@pytest.mark.parametrize('kind', ['ordinary', 'graph', 'cancelled_graph'])
def test_peer_dispatch_preserves_manual_graph_authority_without_self_takeover(graph_env, monkeypatch, kind):
    from unittest.mock import Mock
    from cloud.peers import inbound
    from cloud.api import intents
    from cloud.esp32 import service as lamp_service
    from cloud.agents.common.run_index import FileRunIndex
    unit = 'esp32_desk_led'
    dispatched = []
    messenger = SimpleNamespace(send_result=Mock(), send_progress=Mock(), send_message=Mock(),
        get_status=lambda _id: {}, get_received_task_id=lambda _id: None)
    monkeypatch.setattr(inbound, 'message_activity_allows', lambda _message: True)
    def send(_unit, _action, _params, session, *, task_id, source):
        dispatched.append((session, source))
        return task_id
    monkeypatch.setattr(intents, '_dispatch_mqtt_task', send)
    def role(_text, _unit, incoming, dispatch, **_kwargs):
        context = incoming
        if kind != 'ordinary':
            context = replace(graph_env.context, training_graph_run_id='whole-peer',
                training_transition_id='known-edge')
        if kind == 'graph':
            dispatch(unit, 'TURN_OFF', {}, context, 'peer_autonomous', task_id='original-task')
            return {'result': 'ok', 'reply': '已处理'}
        with pytest.raises(PermissionError, match='lamp_autonomy_manual|behavior_run_cancelled'):
            dispatch(unit, 'TURN_OFF', {}, context, 'peer_autonomous', task_id='forbidden')
        return {'result': 'blocked'}
    agent = SimpleNamespace(_command_epoch=0, _autonomy_epoch=0,
        get_autonomy_mode=lambda: 'manual', mark_peer_command=Mock(), run_user_loop=role)
    monkeypatch.setattr(lamp_service, 'get_agent', lambda: agent)
    if kind == 'graph':
        FileRunIndex().set_active_behavior(unit, 'main', 'whole-peer', 'graph-thread')
    incoming = {'kind': 'message', 'message_id': 'peer-message', 'conversation_id': 'conversation',
        'sender': 'go2', 'target': unit, 'content': '继续', 'deadline': time.time() + 60,
        '_received_at': time.time(), 'round': 1, 'reply_kind': 'reply'}
    inbound.handle_api_peer_message(messenger, incoming, None)
    assert len(dispatched) == (1 if kind == 'graph' else 0)
    if dispatched:
        assert dispatched[0][0]['session_id'] == graph_env.context.session_id
        assert dispatched[0][0]['origin_kind'] == 'user_delegated'
        assert dispatched[0][1] == 'lamp_training'
    agent.mark_peer_command.assert_not_called()
    assert (agent._command_epoch, agent._autonomy_epoch) == (0, 0)
