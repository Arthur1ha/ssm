"""Lamp teachings consume real sound/light events through the existing Graph."""

from copy import deepcopy
from queue import Queue
from types import SimpleNamespace
import time

from langgraph.checkpoint.memory import InMemorySaver
import pytest

from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.policy import validate_definition
from cloud.agents.lamp.workflows import reactive
from cloud.agents.lamp.workflows.runtime import ReactiveMind
from cloud.cards.builder import build_card_from_manifest
from edge.lamp_contract import FSM_VERSION, capabilities


@pytest.fixture
def sensor_teaching(monkeypatch, tmp_path):
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training import catalog as catalog_module
    from cloud.agents.common.training.events import event_sources_for
    from cloud.agents.lamp.personality import profile
    from cloud.cards import registry
    from cloud.peers import gateway, social
    from cloud.space import activity, context, user_goals

    for variable, suffix in [('SSM_TRAINING_DIR', 'training'),
                             ('SSM_CHECKPOINT_DIR', 'checkpoints'),
                             ('SSM_EFFECT_LEDGER_DIR', 'effects'),
                             ('SSM_RUN_INDEX_DIR', 'runs')]:
        monkeypatch.setenv(variable, str(tmp_path / suffix))
    now = time.time()
    source = {'unit_id': 'source_robot', 'agent_type': 'robot', 'name': '来源机器狗',
              'skills': [], 'state_machine': {'primary_region': 'body',
                  'execution_field': 'pending_action', 'regions': [{'id': 'body',
                      'state_field': 'body_state', 'states': ['standing', 'sitting'],
                      'transitions': [{'src': 'standing', 'dst': 'standing',
                          'trigger': 'Dance1', 'action': 'Dance1', 'label': '舞蹈1',
                          'completion': 'joint_posture'}]}]}}
    monkeypatch.setattr(catalog_module, 'event_sources_for',
                        lambda target, cards=None: event_sources_for(target, cards=[source]))
    goal = SimpleNamespace(current=lambda: {'revision': 7}, is_current=lambda revision: revision in {0, 7})
    monkeypatch.setattr(user_goals, 'get_goal_registry', lambda: goal)
    card = build_card_from_manifest({'unit_id': 'esp32_desk_led', 'name': '测试灯',
        'agent_type': 'actuator', 'firmware_ver': 'test', 'fsm_version': FSM_VERSION,
        'capabilities': capabilities()})
    catalog = catalog_for(card)
    records, policies = [], []
    sense = {'light_level': 'DIM', 'light_available': True,
             'sound_detected': False, 'time_period': '上午'}
    agent = SimpleNamespace(
        _command_epoch=1, _autonomy_epoch=1, _autonomy_since=now - 10, _last_reason_ts=0,
        _last_reason_sig=None, _peer_game_id=None, _event_queue=Queue(),
        _should_act=lambda: True, _device_online=lambda: True,
        _find_led_unit=lambda: card['unit_id'], _sense=lambda: dict(sense),
        _state=SimpleNamespace(actuator_snapshot=lambda: {
            card['unit_id']: {'state': {'ism': 'OFF', '_received_at': now}}},
            has_pending_tasks=lambda: False),
        _in_user_hold=lambda: False,
        _social_state=SimpleNamespace(opportunity=lambda *_a, **_k: None),
        _check_proactive=lambda _sense: [], _stable_light_level='NORMAL',
        _last_light_level='NORMAL', _last_proactive_ts=now,
        _belief_history=[], _beliefs_since_summary=0,
        _reply_gate=SimpleNamespace(should_reply=lambda *_a, **_k: False))
    agent._can_respond = lambda: ReactiveMind._can_respond(agent)
    monkeypatch.setattr(profile, 'get_profile', lambda: {
        'revision': 1, 'traits': {'adjustment_sensitivity': 50, 'social_initiative': 50}})
    monkeypatch.setattr(registry, 'get_registry', lambda: SimpleNamespace(get_card=lambda _uid: card))
    monkeypatch.setattr(gateway, 'list_visible_peers', lambda _uid: [])
    monkeypatch.setattr(context, 'get_space_context', lambda *_a, **_k: {
        'peers': [], 'recent_discoveries': []})
    monkeypatch.setattr(social, 'activity_peers', lambda *_a: (None, []))
    monkeypatch.setattr(activity, 'get_activity_store', lambda: SimpleNamespace(current=lambda: None))
    monkeypatch.setattr(service, 'load_runtime', lambda *_a, **_k: True)
    monkeypatch.setattr(service, '_target', lambda *_a: card)
    monkeypatch.setattr(store, 'list_records', lambda *_a, **_k: deepcopy(records))
    monkeypatch.setattr('cloud.agents.common.training.responses.service.list_policies', lambda *_a, **_k: deepcopy(policies))

    def record(event_id, where, actions=('BLINK',)):
        source, steps = 'OFF', []
        for action in actions:
            edge = next(row for row in catalog['transitions']
                        if row['src'] == source and row['action'] == action)
            params = {'r': 255, 'g': 0, 'b': 0} if action in {'BLINK', 'SET_STEADY'} else {}
            steps.append({'transition_ids': [edge['id']], 'defaults': params})
            source = edge['completion_state']
        definition = validate_definition({'reusable': True, 'origins': ['agent_autonomous'], 'steps': steps}, catalog)
        saved = {'teaching_id': 'sensor-teaching', 'unit_id': card['unit_id'],
                 'space_id': 'main', 'revision': 1, 'loaded_revision': 1,
                 'desired_status': 'enabled', 'capability_hash': catalog['hash'],
                 'name': '感知行为', 'source_text': '真实感知时响应', 'definition': definition,
                 'schema_version': 2, 'created_at': 0, 'updated_at': 0, 'history': []}
        records[:] = [saved]
        policy = {'schema_version': 1, 'policy_id': 'sensor-policy', 'unit_id': card['unit_id'],
            'space_id': 'main', 'revision': 1, 'name': '感知响应', 'desired_status': 'enabled',
            'capability_hash': catalog['hash'], 'created_at': 0, 'updated_at': 0, 'history': [],
            'definition': {'trigger': {'event_id': event_id, 'where': where},
                'mode': 'fixed', 'instructions': '', 'candidates': [{'teaching_id': saved['teaching_id'],
                    'revision': saved['revision'], 'conditions': [], 'situation': ''}]}}
        policies[:] = [policy]
        with store.partition_lock(card['unit_id'], space_id='main', write=True) as data:
            data['records'] = {saved['teaching_id']: saved}
            data['response_policies'] = {policy['policy_id']: policy}
        return saved

    def event(event_id, *, ts=None, event_kind='event', **values):
        unit = 'esp32_desk_sound' if event_id == 'sensor.sound_detected' else 'esp32_desk_light'
        return {'unit_id': unit, 'event_kind': event_kind,
                'payload': {**values, 'ts': now if ts is None else ts},
                'enqueue_ts': now, 'autonomy_epoch': agent._autonomy_epoch,
                'command_epoch': agent._command_epoch}

    return SimpleNamespace(agent=agent, card=card, catalog=catalog, now=now, goal=goal,
                           record=record, records=records, policies=policies, event=event, sense=sense)


@pytest.mark.parametrize(('event_id', 'where'), [
    ('sensor.sound_detected', {'detected': True}),
    ('sensor.light_changed', {'level': 'DIM'}),
])
@pytest.mark.parametrize('action', ['SET_STEADY', 'TURN_OFF', 'BLINK'])
def test_both_sensor_sources_can_start_every_lamp_action(sensor_teaching, event_id, where, action):
    env = sensor_teaching
    saved = env.record(event_id, where, (action,))
    prepared = reactive.prepare_sensor_event(env.agent, env.event(event_id, **where), now=env.now)
    assert prepared is not None
    intent = prepared[0]['response_selection']['candidates'][0]
    assert intent['teaching_id'] == saved['teaching_id']
    assert intent['params'] == saved['definition']['steps'][0]['defaults']
    assert saved['definition']['cooldown_s'] is None


@pytest.mark.parametrize('event_kind', ['state', 'status'])
def test_light_baseline_or_heartbeat_cannot_start_teaching(sensor_teaching, event_kind):
    env = sensor_teaching
    env.record('sensor.light_changed', {'level': 'DIM'})
    prepared = reactive.prepare_sensor_event(env.agent,
        env.event('sensor.light_changed', event_kind=event_kind, level='DIM'), now=env.now)
    assert prepared is None or not prepared[0].get('training_candidates')


@pytest.mark.parametrize('level', ['UNKNOWN', 'invalid', None])
def test_unrecognized_light_reading_is_not_an_observation(sensor_teaching, level):
    env = sensor_teaching
    env.record('sensor.light_changed', {'level': 'DIM'})
    prepared = reactive.prepare_sensor_event(env.agent,
        env.event('sensor.light_changed', level=level), now=env.now)
    assert prepared is None or not prepared[0].get('training_candidates')


@pytest.mark.parametrize(('event_id', 'where'), [
    ('sensor.sound_detected', {'detected': True}),
    ('sensor.light_changed', {'level': 'DIM'}),
])
def test_sensor_event_duplicate_is_consumed_once_but_later_event_is_new(sensor_teaching, event_id, where):
    env = sensor_teaching
    env.record(event_id, where)
    original = env.event(event_id, **where)
    assert reactive.prepare_sensor_event(env.agent, original, now=env.now)[0]['training_candidates']
    assert reactive.prepare_sensor_event(env.agent, original, now=env.now) is None
    assert reactive.prepare_sensor_event(env.agent,
        env.event(event_id, ts=env.now + 1, **where), now=env.now + 1)[0]['training_candidates']


def test_light_teaching_consumes_edge_category_without_delayed_generic_reinterpretation(sensor_teaching):
    env = sensor_teaching
    env.record('sensor.light_changed', {'level': 'DIM'})
    env.agent._check_proactive = lambda sense: ReactiveMind._check_proactive(env.agent, sense)
    prepared = reactive.prepare_sensor_event(env.agent,
        env.event('sensor.light_changed', level='DIM'), now=env.now)
    assert prepared[0]['light_level'] == 'DIM'
    assert env.agent._stable_light_level == env.agent._last_light_level == 'DIM'
    assert env.agent._pending_light_level == ''
    later = reactive.prepare_sensor_event(env.agent, {}, now=env.now + 30)
    assert later is None or not later[0]['lighting_eligible']


@pytest.mark.parametrize('gate', ['hold', 'offline', 'game', 'old_epoch', 'ineligible',
                                 'conversation', 'training', 'pending', 'dispatch'])
def test_sensor_teachings_keep_existing_admission_gates(sensor_teaching, gate):
    env = sensor_teaching
    env.record('sensor.light_changed', {'level': 'DIM'})
    item = env.event('sensor.light_changed', level='DIM')
    if gate == 'hold':
        env.agent._in_user_hold = lambda: True
    elif gate == 'offline':
        env.agent._device_online = lambda: False
    elif gate == 'game':
        env.agent._peer_game_id = 'active-game'
    elif gate == 'old_epoch':
        item['command_epoch'] = 0
    elif gate == 'conversation':
        env.agent._conversations = 1
    elif gate == 'training':
        env.agent._training_behavior_run_id = 'other-run'
    elif gate == 'pending':
        env.agent._state.has_pending_tasks = lambda: True
    elif gate == 'dispatch':
        env.agent._reactive_dispatches = 1
    else:
        item['eligible_at_arrival'] = False
    assert reactive.prepare_sensor_event(env.agent, item, now=env.now) is None


def test_queue_carries_trusted_ingress_kind(sensor_teaching):
    env = sensor_teaching
    ReactiveMind.push_sensor_event(env.agent, 'esp32_desk_light', {'level': 'DIM'}, event_kind='state')
    assert env.agent._event_queue.get_nowait()['event_kind'] == 'state'


@pytest.mark.parametrize(('event_id', 'where'), [
    ('sensor.sound_detected', {'detected': True}),
    ('sensor.light_changed', {'level': 'DIM'}),
])
def test_sensor_teaching_executes_ordered_chain_without_generic_second_decision(sensor_teaching, monkeypatch, event_id, where):
    from cloud.agents.lamp.workflows import runtime

    env = sensor_teaching
    saved = env.record(event_id, where, ('BLINK', 'SET_STEADY', 'TURN_OFF'))
    prepared = reactive.prepare_sensor_event(env.agent, env.event(event_id, **where), now=env.now)
    applied = []

    async def execute(prepared, context, **kwargs):
        applied.append((prepared, context))
        return {'result': 'ok', 'steps': [
            {'request_id': 'test-' + str(index), 'action': action, 'result': {'result': 'ok'}}
            for index, action in enumerate(('BLINK', 'SET_STEADY', 'TURN_OFF'))]}

    class NoSecondDecision:
        def bind_tools(self, *_a, **_k):
            return self

        def invoke(self, *_a, **_k):
            raise AssertionError('An unambiguous saved teaching must not replan native lighting')

    monkeypatch.setattr(runtime, 'run_training_behavior', execute)
    result = reactive.run_reactive_event(env.agent, prepared[0], model=NoSecondDecision(),
        publish=lambda *_a, **_k: None, checkpointer=InMemorySaver(), run_id='sensor-chain')
    assert result['status'] == 'ok'
    assert [step['tool'] for step in result['steps']] == ['blink_led', 'set_led_steady', 'turn_off_led']
    assert len(applied) == 1
    assert applied[0][0]['record']['definition'] == saved['definition']
    assert applied[0][1].response_policy_id == env.policies[0]['policy_id']


def test_light_categories_and_labels_come_from_card(sensor_teaching):
    event = next(item for item in sensor_teaching.card['observations']
                 if item['id'] == 'sensor.light_changed')
    field = event['params_schema']['properties']['level']
    assert field['enum'] == ['BRIGHT', 'NORMAL', 'DIM', 'DARK']
    assert field['x-enum-labels'] == {
        'BRIGHT': '明亮', 'NORMAL': '正常', 'DIM': '昏暗', 'DARK': '黑暗'}


@pytest.mark.parametrize(('event_id', 'where'), [
    ('sensor.sound_detected', {'detected': True}),
    ('sensor.light_changed', {'level': 'DIM'}),
])
def test_stale_sensor_payload_does_not_acquire_teaching_candidates(sensor_teaching, event_id, where):
    env = sensor_teaching
    env.record(event_id, where)
    prepared = reactive.prepare_sensor_event(env.agent,
        env.event(event_id, ts=env.now - 6, **where), now=env.now)
    assert prepared is None or not prepared[0].get('training_candidates')


def _shared_event(env, **changes):
    return {'id': 'device.action_started', 'event_id': 'source-dance-1',
            'source_unit_id': 'source_robot', 'ts': env.now,
            'deadline': env.now + 5, 'goal_revision': 7,
            'values': {'action': 'Dance1', 'params': {}}, **changes}


def _queue_shared(env, event):
    assert ReactiveMind.push_training_event(env.agent, event)
    return env.agent._event_queue.get_nowait()


def test_shared_occurrence_uses_same_worker_with_original_provenance(sensor_teaching):
    env = sensor_teaching
    env.record('device.action_started', {'source_unit_id': 'source_robot', 'action': 'Dance1'})
    occurrence = _shared_event(env)
    queued = _queue_shared(env, occurrence)
    occurrence['values']['action'] = 'tampered-after-queue'
    prepared = reactive.prepare_sensor_event(env.agent, queued, now=env.now)
    intent = prepared[0]['response_selection']['candidates'][0]
    assert intent['trigger_event']['event_id'] == 'source-dance-1'
    assert intent['trigger_event']['values']['action'] == 'Dance1'
    assert intent['goal_revision'] == 7
    assert prepared[0]['event_source_unit_id'] == 'source_robot'
    assert reactive.prepare_sensor_event(env.agent, queued, now=env.now) is None


def test_unmatched_shared_fact_never_becomes_generic_lighting_or_social(sensor_teaching):
    env = sensor_teaching
    env.agent._check_proactive = lambda _sense: ['env_changed']
    env.agent._social_state.opportunity = lambda *_a, **_k: {'kind': 'new_evidence'}
    assert reactive.prepare_sensor_event(env.agent,
        _queue_shared(env, _shared_event(env)), now=env.now) is None


@pytest.mark.parametrize('changes', [
    {'id': 'peer.message'}, {'source_unit_id': 'esp32_desk_led'},
    {'deadline': 0}, {'event_id': ''}, {'ts': float('nan')},
])
def test_shared_queue_excludes_peer_second_runs_and_invalid_sources(sensor_teaching, changes):
    env = sensor_teaching
    assert not ReactiveMind.push_training_event(env.agent, _shared_event(env, **changes))
    assert env.agent._event_queue.empty()


def test_queued_shared_fact_cannot_adopt_new_user_goal(sensor_teaching):
    env = sensor_teaching
    env.record('device.action_started', {'source_unit_id': 'source_robot', 'action': 'Dance1'})
    occurrence = _shared_event(env)
    occurrence.pop('goal_revision')
    queued = _queue_shared(env, occurrence)
    assert queued['trigger_event']['goal_revision'] == 7
    env.goal.is_current = lambda revision: revision == 8
    env.goal.current = lambda: {'revision': 8}
    assert reactive.prepare_sensor_event(env.agent, queued, now=env.now) is None


def test_explicit_unbound_shared_revision_is_preserved(sensor_teaching):
    env = sensor_teaching
    queued = _queue_shared(env, _shared_event(env, goal_revision=0))
    assert queued['trigger_event']['goal_revision'] == 0


def test_sensor_queue_captures_goal_before_user_takeover(sensor_teaching):
    env = sensor_teaching
    env.record('sensor.sound_detected', {'detected': True})
    ReactiveMind.push_sensor_event(env.agent, 'esp32_desk_sound', {'detected': True, 'ts': env.now})
    queued = env.agent._event_queue.get_nowait()
    assert queued['goal_revision'] == 7
    env.goal.current = lambda: {'revision': 8}
    env.goal.is_current = lambda revision: revision == 8
    assert reactive.prepare_sensor_event(env.agent, queued, now=env.now) is None


def test_sensor_worker_binds_original_generation_for_generic_adapters(sensor_teaching, monkeypatch):
    from cloud.space.execution import current_context

    env = sensor_teaching
    ReactiveMind.push_sensor_event(env.agent, 'esp32_desk_light', {'level': 'DIM', 'ts': env.now})
    queued = env.agent._event_queue.get_nowait()
    scopes = []
    monkeypatch.setattr(reactive, 'run_reactive_event', lambda *_a, **_k:
                        scopes.append(current_context().goal_revision) or {'status': 'ok', 'steps': []})
    reactive.run_reactive_sensor_event(env.agent, queued, now=env.now)
    assert scopes == [7]


def test_sensor_teaching_late_result_retains_original_generation(sensor_teaching, monkeypatch):
    from cloud.agents.lamp.workflows import runtime

    env = sensor_teaching
    env.record('sensor.sound_detected', {'detected': True})
    ReactiveMind.push_sensor_event(env.agent, 'esp32_desk_sound', {'detected': True, 'ts': env.now})
    queued = env.agent._event_queue.get_nowait()
    contexts = []

    async def execute(prepared, context, **kwargs):
        env.goal.current = lambda: {'revision': 8}
        env.goal.is_current = lambda revision: revision == 8
        contexts.append(context)
        return {'result': 'ok', 'steps': [
            {'request_id': 'late-sensor-step', 'action': 'BLINK', 'result': {'result': 'ok'}}]}

    class TeachingOnlyModel:
        def bind_tools(self, *_a, **_k):
            return self

        def invoke(self, *_a, **_k):
            raise AssertionError('Saved teaching must not trigger another lighting decision')

    monkeypatch.setattr(runtime, 'run_training_behavior', execute)
    result = reactive.run_reactive_sensor_event(env.agent, queued, now=env.now,
        model=TeachingOnlyModel(), publish=lambda *_a, **_k: None,
        checkpointer=InMemorySaver(), run_id='late-local-teaching')
    assert result['sense']['goal_revision'] == 7
    assert contexts[0].goal_revision == 7


@pytest.mark.parametrize(('ancestor_rgb', 'expected'), [
    ((255, 0, 0), 'blocked'), ((0, 0, 255), 'ok'),
])
def test_shared_cycle_guard_compares_exact_output_and_passes_provenance(
        sensor_teaching, monkeypatch, ancestor_rgb, expected):
    from cloud.agents.lamp.workflows import runtime

    env = sensor_teaching
    env.record('device.action_started', {'source_unit_id': 'source_robot', 'action': 'Dance1'})
    ancestor = {'unit_id': env.card['unit_id'], 'action': 'BLINK',
                'params': dict(zip(('r', 'g', 'b'), ancestor_rgb)) | {'count': 0}}
    prepared = reactive.prepare_sensor_event(env.agent,
        _queue_shared(env, _shared_event(env, causal_chain=[ancestor])), now=env.now)
    applied = []

    async def execute(prepared, context, **kwargs):
        applied.append((prepared, context))
        return {'result': 'ok', 'steps': [
            {'request_id': 'external-step', 'action': 'BLINK', 'result': {'result': 'ok'}}]}

    class TeachingOnlyModel:
        def bind_tools(self, *_a, **_k):
            return self

        def invoke(self, *_a, **_k):
            raise AssertionError('Shared teaching must not start native replanning')

    monkeypatch.setattr(runtime, 'run_training_behavior', execute)
    result = reactive.run_reactive_event(env.agent, prepared[0], model=TeachingOnlyModel(),
        publish=lambda *_a, **_k: None, checkpointer=InMemorySaver(), run_id='shared-output-test')
    assert result['status'] == expected
    if expected == 'blocked':
        assert not applied
        assert result['steps'][-1]['result']['error'] == 'event_effect_cycle'
    else:
        assert len(applied) == 1
        prepared_call, context = applied[0]
        assert prepared_call['trigger_event']['event_id'] == 'source-dance-1'
        assert context.trigger_event == prepared_call['trigger_event']
        assert context.goal_revision == 7


def test_shared_run_identity_is_stable_across_delivery(sensor_teaching, monkeypatch):
    env = sensor_teaching
    occurrence = _shared_event(env)
    env.agent._social_state = SimpleNamespace(evaluated=lambda _opportunity: None)
    monkeypatch.setattr(reactive, 'prepare_sensor_event',
                        lambda *_a, **_k: ({'trigger_event': occurrence}, ('shared',)))
    identities = []
    monkeypatch.setattr(reactive, 'run_reactive_event', lambda *_a, **kwargs:
                        identities.append(kwargs['run_id']) or {'status': 'ok', 'steps': []})
    reactive.run_reactive_sensor_event(env.agent, {}, now=env.now)
    reactive.run_reactive_sensor_event(env.agent, {}, now=env.now)
    assert identities[0] == identities[1]
    assert identities[0].startswith('shared_')


def _timer_event(env):
    from cloud.agents.common.training.timers import timer_event

    env.record('system.timer', {'kind': 'delay', 'minutes': 1})
    policy = env.policies[0]
    policy['updated_at'] = env.now - 60
    return timer_event(policy, env.now, goal_revision=7)


def test_timer_enters_original_lamp_graph_with_exact_confirmed_identity(sensor_teaching):
    env = sensor_teaching
    occurrence = _timer_event(env)
    queued = _queue_shared(env, occurrence)
    prepared = reactive.prepare_sensor_event(env.agent, queued, now=env.now)
    intent = prepared[0]['response_selection']['candidates'][0]
    assert intent['teaching_id'] == env.records[0]['teaching_id']
    assert intent['revision'] == env.records[0]['revision']
    assert intent['trigger_event']['target_unit_id'] == env.card['unit_id']
    assert intent['trigger_event']['due_at'] == env.now
    assert reactive.prepare_sensor_event(env.agent, queued, now=env.now) is None


@pytest.mark.parametrize('changes', [
    {'target_unit_id': 'another_lamp'}, {'source_unit_id': 'source_robot'},
    {'response_policy_id': ''}, {'response_policy_revision': 0}, {'response_policy_revision': True},
])
def test_timer_queue_rejects_other_targets_and_missing_identity(sensor_teaching, changes):
    env = sensor_teaching
    assert not ReactiveMind.push_training_event(env.agent, _timer_event(env) | changes)
    assert env.agent._event_queue.empty()


@pytest.mark.parametrize('changes', [{'response_policy_id': 'another_rule'}, {'response_policy_revision': 2}])
def test_timer_cannot_trigger_another_teaching_or_version(sensor_teaching, changes):
    env = sensor_teaching
    queued = _queue_shared(env, _timer_event(env) | changes)
    assert reactive.prepare_sensor_event(env.agent, queued, now=env.now) is None


@pytest.mark.parametrize('gate', ['hold', 'offline', 'offline_at_due',
                                 'game', 'expired', 'changed_policy_revision'])
def test_timer_never_catches_up_after_admission_is_lost(sensor_teaching, gate):
    env = sensor_teaching
    occurrence = _timer_event(env)
    if gate == 'hold':
        env.agent._in_user_hold = lambda: True
    elif gate == 'offline_at_due':
        env.agent._device_online = lambda: False
    if gate in {'hold', 'offline_at_due'}:
        assert not ReactiveMind.push_training_event(env.agent, occurrence)
        assert env.agent._event_queue.empty()
        return
    queued = _queue_shared(env, occurrence)
    if gate == 'offline':
        env.agent._device_online = lambda: False
    elif gate == 'game':
        env.agent._peer_game_id = 'active-game'
    elif gate == 'changed_policy_revision':
        env.policies[0]['revision'] = 2
    handled_at = env.now + 6 if gate == 'expired' else env.now
    prepared = reactive.prepare_sensor_event(env.agent, queued, now=handled_at)
    assert prepared is None or not prepared[0].get('training_candidates')


def test_timer_selection_follows_current_behavior_before_binding_run(sensor_teaching):
    env = sensor_teaching
    occurrence = _timer_event(env)
    queued = _queue_shared(env, occurrence)
    # The occurrence binds the schedule's policy version. Its behavior is
    # resolved to the current loaded content when selection actually happens.
    env.records[0]['revision'] = env.records[0]['loaded_revision'] = 2
    prepared = reactive.prepare_sensor_event(env.agent, queued, now=env.now)
    intent = prepared[0]['response_selection']['candidates'][0]
    assert intent['teaching_id'] == env.records[0]['teaching_id']
    assert intent['revision'] == 2
    assert intent['trigger_event']['response_policy_revision'] == 1


@pytest.mark.parametrize('source', ['sound', 'light', 'peer_action', 'timer'])
def test_manual_mode_executes_confirmed_response_without_ambient_model(
        sensor_teaching, monkeypatch, source):
    from cloud.agents.lamp.workflows import runtime

    env = sensor_teaching
    env.agent._should_act = lambda: False
    if source == 'timer':
        queued = _queue_shared(env, _timer_event(env))
    elif source == 'peer_action':
        env.record('device.action_started', {'source_unit_id': 'source_robot', 'action': 'Dance1'})
        queued = _queue_shared(env, _shared_event(env))
    else:
        event_id, values = ('sensor.sound_detected', {'detected': True}) if source == 'sound' else (
            'sensor.light_changed', {'level': 'DIM'})
        env.record(event_id, values)
        ReactiveMind.push_sensor_event(env.agent,
            'esp32_desk_sound' if source == 'sound' else 'esp32_desk_light',
            {**values, 'ts': env.now})
        queued = env.agent._event_queue.get_nowait()
    assert queued['eligible_at_arrival'] is True
    prepared = reactive.prepare_sensor_event(env.agent, queued, now=env.now)
    assert prepared is not None
    assert prepared[0]['lighting_eligible'] is False
    assert not prepared[0].get('social_opportunity')
    executions = []

    async def execute(saved, context, **_kwargs):
        executions.append((saved, context))
        return {'result': 'ok', 'steps': []}

    class SavedOnly:
        def bind_tools(self, *_a, **_k):
            return self

        def invoke(self, *_a, **_k):
            raise AssertionError('Manual mode cannot invoke ordinary autonomous lighting')

    monkeypatch.setattr(runtime, 'run_training_behavior', execute)
    result = reactive.run_reactive_event(env.agent, prepared[0], model=SavedOnly(),
        publish=lambda *_a, **_k: None, checkpointer=InMemorySaver(), run_id='manual-' + source)
    assert result['status'] == 'ok'
    assert len(executions) == 1
    assert executions[0][1].response_policy_id == env.policies[0]['policy_id']


def test_manual_mode_ignores_unmatched_sensor_and_ambient_wakeups(sensor_teaching):
    env = sensor_teaching
    env.agent._should_act = lambda: False
    env.agent._check_proactive = lambda _sense: ['env_changed']
    env.agent._social_state.opportunity = lambda *_a, **_k: {'kind': 'new_evidence'}
    assert reactive.prepare_sensor_event(env.agent, {}, now=env.now) is None
    assert reactive.prepare_sensor_event(env.agent,
        env.event('sensor.sound_detected', detected=True), now=env.now) is None


def test_autonomy_switch_keeps_queued_confirmed_response_but_revokes_ambient_event(sensor_teaching):
    env = sensor_teaching
    env.record('sensor.sound_detected', {'detected': True})
    item = env.event('sensor.sound_detected', detected=True)
    env.agent._autonomy_epoch += 1
    env.agent._autonomy_since = env.now + 1
    env.agent._should_act = lambda: False
    prepared = reactive.prepare_sensor_event(env.agent, item, now=env.now + 1)
    assert prepared[0]['response_selection']['matched']
    env.agent._should_act = lambda: True
    assert reactive.prepare_sensor_event(env.agent, {
        'enqueue_ts': env.now, 'autonomy_epoch': 1, 'command_epoch': 1}, now=env.now + 1) is None


@pytest.mark.parametrize('gate', ['hold', 'epoch', 'pending'])
def test_manual_response_rechecks_control_after_preparation(sensor_teaching, monkeypatch, gate):
    env = sensor_teaching
    env.agent._should_act = lambda: False
    env.record('sensor.sound_detected', {'detected': True})
    prepared = reactive.prepare_sensor_event(env.agent,
        env.event('sensor.sound_detected', detected=True), now=env.now)
    if gate == 'hold':
        env.agent._in_user_hold = lambda: True
    elif gate == 'epoch':
        env.agent._command_epoch += 1
    else:
        env.agent._state.has_pending_tasks = lambda: True

    class NoModel:
        def bind_tools(self, *_a, **_k):
            return self

        def invoke(self, *_a, **_k):
            raise AssertionError('A lost control lease cannot reach the model')

    result = reactive.run_reactive_event(env.agent, prepared[0], model=NoModel(),
        publish=lambda *_a, **_k: None, checkpointer=InMemorySaver(), run_id='blocked-' + gate,
        autonomy_epoch=1)
    assert result['status'] == 'blocked'
    assert not result.get('steps')
