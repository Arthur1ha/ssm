"""Native controls skip interpretation while retaining the physical boundary."""
from dataclasses import replace
from unittest.mock import AsyncMock, Mock
import time

import pytest

from cloud.go2.command_request_checks import device  # noqa: F401
from cloud.space.execution import ExecutionContext


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    for variable in ('SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))


@pytest.mark.asyncio
async def test_native_action_and_life_controls_never_build_or_read_teachings(device, monkeypatch):
    from cloud.agents.common.training import service, store
    from cloud.go2 import card, router
    from cloud.go2 import service as go2_service

    forbidden = Mock(side_effect=AssertionError('native control entered teaching processing'))
    monkeypatch.setattr(card, '_build_go2_card', forbidden)
    monkeypatch.setattr(service, 'load_runtime', forbidden)
    monkeypatch.setattr(service, 'catalog_for', forbidden)
    monkeypatch.setattr(store, 'partition_lock', forbidden)
    monkeypatch.setattr(go2_service, '_perform_life_control', AsyncMock(return_value={'result': 'ok'}))
    context = ExecutionContext('direct-user', 'visitor', False)
    action = await router.go2_command(router.CommandRequest(cmd='Sit'), context)
    life = await router.go2_life(router.LifeRequest(action='request_rest'), context)
    assert action['result'] == 'accepted'
    assert action['training_refs'] == life['training_refs'] == []
    assert life['result'] == 'ok'
    device[0].send_command.assert_awaited_once_with('Sit', {}, dispatch_only=True)
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_behavior_keeps_conditions_without_a_global_action_guard(device, monkeypatch):
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.check_fixtures import person_greeting_fixture
    from cloud.go2.router import CommandRequest, go2_command
    from cloud.go2.tools.executor import execute_tool

    record = person_greeting_fixture()['records'][0]
    record['definition'].update(trigger=None, cooldown_s=None)
    record['definition']['steps'][0]['conditions'] = [
        {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    with store.partition_lock('go2', space_id='main', write=True) as data:
        data['records'] = {record['teaching_id']: record}
    load = Mock(return_value=True)
    monkeypatch.setattr(service, 'load_runtime', load)
    user = ExecutionContext('direct-user', 'visitor', False)
    direct = await go2_command(CommandRequest(cmd='Hello'), user)
    assert direct['result'] == 'accepted'
    load.assert_not_called()
    selected = replace(user, training_ref=record['teaching_id'], training_revision=record['revision'],
                       training_step_index=0)
    language = await execute_tool('go2_sport', {'cmd': 'Hello'}, context=selected)
    assert language['result'] == 'blocked'
    assert {'code': 'condition_unknown', 'field': 'requester_is_owner'} in language['reasons']
    load.assert_called_once()
    device[0].send_command.assert_awaited_once()
    from cloud.go2.card import _build_go2_card
    unselected = service.evaluate_execution(_build_go2_card(), device[0].state_snapshot(), 'Hello', {},
        user, [record], lambda *_a: (True, None))
    assert unselected['allowed'] is True and unselected['training_refs'] == []


@pytest.mark.asyncio
async def test_direct_control_rechecks_goal_after_user_intervention(device, monkeypatch):
    from cloud.api import activity
    from cloud.go2.router import CommandRequest, go2_command
    from cloud.space.user_goals import get_goal_registry

    registry = get_goal_registry()
    user = ExecutionContext('direct-user', 'visitor', False,
                            expires_at=int(time.time()) + 60,
                            goal_revision=registry.advance('direct-user', 'first'))
    async def supersede():
        registry.advance('direct-user', 'second')
    monkeypatch.setattr(activity, 'user_intervention', supersede)
    result = await go2_command(CommandRequest(cmd='Sit'), user)
    # Supersession cancels the original task. Its cancellation receipt retains
    # uncertainty instead of claiming a physical stop or sending another ID.
    assert result['result'] == 'accepted'
    assert result['error'] == 'stop_unconfirmed'
    device[0].send_command.assert_not_awaited()


@pytest.mark.parametrize('changes', [
    {'origin_kind': 'agent_autonomous'}, {'training_ref': 'selected'},
    {'trigger_ref': 'event-rule'}, {'training_run_id': 'behavior-run'},
    {'manual_behavior': {}}, {'response_policy_id': 'policy'},
    {'training_revision': 1}, {'training_step_index': 0}, {'trigger_event': {}},
])
def test_behavior_context_cannot_be_reclassified_as_native_control(changes):
    context = replace(ExecutionContext('user', 'visitor', False, direct_control=True), **changes)
    with pytest.raises(ValueError, match='invalid_direct_control_context'):
        _ = context.uses_training
