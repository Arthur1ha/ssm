"""MQTT ingress uses accepted shared facts, never a second state projection."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import time

import pytest


def ingress(change, monkeypatch, *, agent=None, reservation=None):
    tree = ast.parse(Path('cloud/api/main.py').read_text())
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == '_on_esp32_message')
    from cloud.esp32 import physical_tasks
    monkeypatch.setattr(physical_tasks, 'reservation_metadata', lambda _task: reservation)
    state, events, order = [], [], []

    def store(*args, **kwargs):
        state.append((args, kwargs))
        order.append('state')

    def queue(items):
        events.extend(items)
        order.append('events')

    namespace = dict(json=json, time=time, os=SimpleNamespace(getenv=lambda _key, default=None: default),
        get_registry=lambda: SimpleNamespace(handle_message=lambda *_a, **_k: change),
        get_constraint_store=lambda: SimpleNamespace(handle_message=lambda *_a: None),
        get_activity_store=lambda: SimpleNamespace(handle_message=lambda *_a: None),
        _agent_messenger=None, peer_gateway=SimpleNamespace(handle_peer_result=lambda *_a: False),
        intents_module=SimpleNamespace(handle_mqtt_message=lambda *_a: None),
        esp32_agent_mod=SimpleNamespace(get_agent=lambda: agent),
        _esp32_state=SimpleNamespace(on_agent_msg=store), _queue_shared_events=queue,
        _event_reservation=lambda _task: reservation)
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<mqtt-ingress>', 'exec'), namespace)
    return namespace['_on_esp32_message'], state, events, order


def message(unit, payload, *, kind='state', retained=False):
    return SimpleNamespace(topic=f'ssm/agents/{unit}/{kind}',
                           payload=json.dumps(payload).encode(), retain=retained)


def test_shared_fact_is_visible_in_existing_context_before_delivery(monkeypatch):
    now = time.time()
    current = {'phase': 'working', 'ts': now}
    change = {'unit_id': 'peer_fixture', 'card': {'unit_id': 'peer_fixture',
        'state_machine': {'regions': [{'state_field': 'phase', 'states': ['idle', 'working']}]}}
        , 'previous': {'phase': 'idle'}, 'current': current, 'received_at': now, 'baseline': False}
    handle, state, events, order = ingress(change, monkeypatch)
    handle(None, None, message('peer_fixture', current))
    assert state and events
    assert order == ['state', 'events']
    assert events[0]['source_unit_id'] == 'peer_fixture'
    assert events[0]['values'] == {'state_field': 'phase', 'value': 'working'}


def test_rejected_snapshot_cannot_overwrite_shared_environment(monkeypatch):
    handle, state, events, _ = ingress(None, monkeypatch)
    handle(None, None, message('go2', {'epoch': 'old', 'revision': 1}))
    assert state == events == []


@pytest.mark.parametrize('kind,retained,expected', [
    ('event', False, 'event'), ('event', True, 'baseline'), ('state', False, 'state')])
def test_sensor_teaching_ingress_distinguishes_live_event_from_baseline(monkeypatch, kind, retained, expected):
    sensor = Mock()
    sensor._sense.return_value = {'light_available': False}
    if kind == 'state':
        sensor._sense.side_effect = [{'light_available': False}, {'light_available': True}]
    change = {'unit_id': 'esp32_desk_light', 'card': {}, 'previous': {},
              'current': {}, 'baseline': True, 'received_at': time.time()}
    handle, _, _, _ = ingress(change, monkeypatch, agent=sensor)
    handle(None, None, message('esp32_desk_light', {'level': 'DIM', 'ts': time.time()},
                               kind=kind, retained=retained))
    assert sensor.push_sensor_event.call_args.kwargs['event_kind'] == expected


def test_uncorrelated_lamp_state_updates_display_without_starting_linked_action(monkeypatch):
    current = {'ism': 'ON', 'task_id': 'unowned', 'ts': time.time()}
    change = {'unit_id': 'esp32_desk_led', 'card': {'unit_id': 'esp32_desk_led',
        'state_machine': {'regions': [{'state_field': 'ism', 'states': ['OFF', 'ON']}]}}
        , 'previous': {'ism': 'OFF'}, 'current': current,
        'received_at': time.time(), 'baseline': False}
    handle, state, events, _ = ingress(change, monkeypatch)
    handle(None, None, message('esp32_desk_led', current))
    assert state
    assert events == []


def test_root_lamp_state_carries_exact_reserved_effect_and_old_goal(monkeypatch):
    current = {'ism': 'ON', 'task_id': 'task_original', 'ts': time.time()}
    change = {'unit_id': 'esp32_desk_led', 'card': {'unit_id': 'esp32_desk_led',
        'state_machine': {'regions': [{'state_field': 'ism', 'states': ['OFF', 'ON']}]}}
        , 'previous': {'ism': 'OFF'}, 'current': current,
        'received_at': time.time(), 'baseline': False}
    effective = {'r': 0, 'g': 0, 'b': 255, 'brightness': 30}
    reservation = {'task_id': 'task_original', 'unit_id': 'esp32_desk_led',
                   'action': 'SET_STEADY', 'training': {'goal_revision': 23,
                                                       'effective_params': effective}}
    handle, _, events, _ = ingress(change, monkeypatch, reservation=reservation)
    handle(None, None, message('esp32_desk_led', current))
    assert events[0]['goal_revision'] == 23
    assert events[0]['causal_chain'] == [{'unit_id': 'esp32_desk_led',
                                         'action': 'SET_STEADY', 'params': effective}]
