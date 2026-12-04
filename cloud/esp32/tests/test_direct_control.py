"""Explicit lamp parameters do not load or inherit teaching defaults."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from cloud.esp32.capability_chain_checks import boundary, card, UNIT  # noqa: F401
from cloud.esp32.tool_executor import execute_physical


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    for variable in ('SSM_TRAINING_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))


def test_direct_lamp_never_loads_catalog_or_training_store(boundary, monkeypatch):
    from cloud.agents.common.training import service, store

    forbidden = Mock(side_effect=AssertionError('native control entered teaching processing'))
    monkeypatch.setattr(service, 'load_runtime', forbidden)
    monkeypatch.setattr(service, 'catalog_for', forbidden)
    monkeypatch.setattr(store, 'partition_lock', forbidden)
    params = {'r': 20, 'g': 30, 'b': 40}
    context = replace(boundary.context, direct_control=True)
    def run():
        return execute_physical(state=boundary.state, unit_id=UNIT, action='SET_STEADY',
            params=params, context=context, dispatch=boundary.dispatch,
            task_id='direct-lamp', card=card(), wait=False)
    first, replay = run(), run()
    assert first['result'] == 'accepted'
    assert first['training_refs'] == []
    assert replay['task_id'] == first['task_id']
    assert len(boundary.calls) == 1
    assert boundary.calls[0]['params'] == params
    forbidden.assert_not_called()


@pytest.mark.parametrize(('params', 'state', 'online', 'expected'), [
    ({'brightness': 0}, 'OFF', True, 'invalid_lamp_action'),
    ({}, 'UNKNOWN', True, 'lamp_action_unavailable'),
    ({}, 'OFF', False, 'lamp_unavailable'),
])
def test_direct_lamp_keeps_parameter_state_and_connection_checks(boundary, params, state, online, expected):
    boundary.state.on_agent_msg(UNIT, 'state', {'ism': state})
    declaration = card() | {'online': online}
    result = execute_physical(state=boundary.state, unit_id=UNIT, action='SET_STEADY',
        params=params, context=replace(boundary.context, direct_control=True),
        dispatch=boundary.dispatch, card=declaration, wait=False)
    assert result['error'] == expected
    assert boundary.calls == []
