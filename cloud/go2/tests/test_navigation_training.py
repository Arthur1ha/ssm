"""One navigation goal retains its original teaching at internal motion gates."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock
from types import SimpleNamespace
import time

import pytest

from cloud.go2.tests.test_relative_move_training import movement, taught_move  # noqa: F401


def test_navigation_teachings_validate_target_types_and_readonly_coordinate_session():
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.agents.common.training.policy import step_parameters, validate_definition
    from cloud.go2.card import _build_go2_card
    card = _build_go2_card()
    card['state'] = {'connected': True, 'localization_session_id': 'current-map'}
    catalog = catalog_for(card)
    edge = next(row for row in catalog['transitions'] if row['action'] == 'NAVIGATE')

    def record(params, selected_catalog=catalog):
        return {'definition': validate_definition({'reusable': True, 'origins': ['user_delegated'],
            'steps': [{'transition_ids': [edge['id']], 'defaults': params}]}, selected_catalog)}

    for params in ({'target_type': 'visual', 'target': '人'}, {'target_type': 'location', 'target': '门口'},
                   {'target_type': 'coordinate', 'x': 1, 'y': 2, 'localization_session_id': 'current-map'}):
        assert step_parameters(record(params), catalog, 0)['params'] == params
    visual = record({'target_type': 'visual', 'target': '人'})
    assert step_parameters(visual, catalog, 0, {'target': '门口的人'})['params'] == {
        'target_type': 'visual', 'target': '门口的人'}
    with pytest.raises(ValueError):
        step_parameters(visual, catalog, 0, {'x': 1, 'y': 2})
    coordinate = {'target_type': 'coordinate', 'x': 1, 'y': 2, 'localization_session_id': 'old-map'}
    with pytest.raises(ValueError, match='localization_session_changed'):
        record(coordinate)
    with pytest.raises(ValueError, match='localization_session_changed'):
        record({**coordinate, 'localization_session_id': 'current-map'}, {**catalog, 'bindings': {}})
    with pytest.raises(ValueError):
        record({'target_type': 'visual', 'target': '人', 'x': 1, 'y': 2})
    assert edge['params_schema']['properties']['localization_session_id']['readOnly'] is True


@pytest.mark.asyncio
async def test_navigation_native_motion_and_child_tasks_recheck_original_goal_and_revision(taught_move, monkeypatch):
    from cloud.agents.common.training import service
    from cloud.go2.navigation.scope import navigation_context, bind_navigation_lease
    from cloud.go2.tools.executor import _training_preflight, check_direct_motion, control_lease
    f = taught_move
    params = {'target_type': 'visual', 'target': '人'}
    prepared = f.prepare([('NAVIGATE', params)])
    context = replace(f.context, training_ref=prepared['training_ref'], training_revision=1,
        training_step_index=0, training_run_id='navigation', manual_behavior=prepared)
    load = Mock(side_effect=AssertionError('internal movement repeated the runtime HTTP ACK'))
    monkeypatch.setattr(service, 'load_runtime', load)
    with navigation_context(context, params):
        ready = await _training_preflight('EnterMoveControl', {}, context)
        assert ready['allowed']
        f.robot.body_state = 'moving'
        moving = await asyncio.create_task(_training_preflight('Move', {'x': .1}, context))
        assert moving['allowed']
        assert (await _training_preflight('NAVIGATE', params, context))['allowed']
        prepared['record']['definition']['steps'][0]['defaults']['target'] = '另一人'
        changed = await _training_preflight('Move', {'x': .1}, context)
        assert changed['reasons'] == [{'code': 'training_parameters_changed'}]
        prepared['record']['definition']['steps'][0]['defaults'] = deepcopy(params)
        prepared['record']['revision'] = 2
        changed = await _training_preflight('Move', {'x': .1}, context)
        assert changed['reasons'] == [{'code': 'training_revision_changed'}]
    load.assert_not_called()
    from cloud.go2 import control
    monkeypatch.setattr(control, 'control_lease', control_lease)
    ordinary = replace(f.context, training_run_id=None)
    with navigation_context(ordinary, params):
        lease = control_lease.acquire(ordinary)
        bind_navigation_lease(ordinary, lease)
        check_direct_motion('EnterMoveControl', {}, ordinary)
        assert control_lease.snapshot().generation == lease.generation
    f.robot.send_command.assert_not_awaited()


def test_started_navigation_keeps_admission_after_event_expiry_but_rechecks_versions(monkeypatch):
    from cloud.agents.common.training import service
    from cloud.agents.common.training.board import prepare_manual
    from cloud.agents.common.training.catalog import catalog_for
    from cloud.go2 import control
    from cloud.go2.card import _build_go2_card
    from cloud.go2.navigation.scope import navigation_context, bind_navigation_lease, mark_navigation_started
    from cloud.space.execution import ExecutionContext
    clock = [time.time()]
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda: clock[0]))
    lease = control.ControlLease()
    monkeypatch.setattr(control, 'control_lease', lease)
    card = _build_go2_card()
    catalog = catalog_for(card)
    goal = {'target_type': 'visual', 'target': '人'}
    native = next(edge for edge in catalog['transitions'] if edge['action'] == 'NAVIGATE')
    user = ExecutionContext('navigation-event', 'admin', True, expires_at=int(clock[0] + 300))
    prepared = prepare_manual({'name': '迎接', 'capability_hash': catalog['hash'], 'definition': {
        'origins': ['user_delegated'], 'steps': [{'transition_ids': [native['id']], 'defaults': goal}]}}, card, user)
    record = prepared['record']
    record['definition']['origins'].append('agent_autonomous')
    occurrence = {'id': 'vision.person_presence', 'event_id': 'original-occurrence',
        'ts': clock[0], 'deadline': clock[0] + 5, 'values': {'detected': True}, 'goal_revision': 0}
    policy = {'policy_id': 'welcome', 'unit_id': 'go2', 'space_id': 'main', 'revision': 1,
        'desired_status': 'enabled', 'capability_hash': catalog['hash'], 'definition': {
            'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}},
            'mode': 'fixed', 'instructions': '', 'candidates': [{'teaching_id': record['teaching_id'],
                'revision': 1, 'conditions': [{'field': 'body_state', 'op': 'eq', 'value': 'standing'}], 'situation': ''}]}}
    context = replace(user, origin_kind='agent_autonomous', training_ref=record['teaching_id'],
        training_revision=1, training_step_index=0, training_run_id='long-navigation',
        response_policy_id='welcome', response_policy_revision=1, trigger_event=occurrence)
    current = {'body_state': 'standing', 'activity_state': 'active', 'body_telemetry_fresh': True, 'connected': True}

    def checked():
        return service.evaluate_execution(card, current, 'NAVIGATE', goal, context, [record],
            lambda *_a: (True, None), response_policies={'welcome': policy})

    with navigation_context(context, goal):
        bind_navigation_lease(context, lease.acquire(context))
        assert checked()['allowed']
        clock[0] += 6
        assert checked()['reasons'] == [{'code': 'trigger_event_expired'}]
        clock[0] -= 6
        mark_navigation_started(context)  # The first nonzero dispatch marks this in production.
        current['body_state'] = 'moving'
        clock[0] += 6
        assert checked()['allowed']  # Entry standing condition is not a continuous motion condition.
        record['revision'] = 2
        assert checked()['reasons'] == [{'code': 'training_revision_changed'}]
        record['revision'] = 1
        policy['revision'] = 2
        assert checked()['reasons'] == [{'code': 'response_policy_revision_changed'}]
