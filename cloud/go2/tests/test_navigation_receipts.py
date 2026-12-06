"""Finite navigation uses the same nearby completion proof for every caller."""

import pytest

from cloud.go2.service import finite_training_result


@pytest.mark.parametrize('goal,target', [
    ({'target_type': 'location', 'target': 'home'}, 'home'),
    ({'target_type': 'coordinate', 'x': 1., 'y': 2.}, {'x': 1., 'y': 2.}),
    ({'target_type': 'visual', 'target': '面前的人'}, '面前的人'),
])
def test_nearby_and_stopped_completion_is_kept_for_all_destination_types(goal, target):
    receipt = {'result': 'ok', 'target_type': goal['target_type'], 'target': target,
               'task_id': 'navigation_original', 'arrived': True, 'stop': {'result': 'ok'},
               'navigation': {'status': 'succeeded'}}
    if goal['target_type'] == 'visual':
        receipt.update(confirmation='visual_nearby', found=True, outcome='nearby')
    assert finite_training_result('NAVIGATE', goal, receipt)['result'] == 'ok'
    uncertain = finite_training_result('NAVIGATE', goal, {
        **receipt, 'stop': {'result': 'accepted', 'reason': 'stop_unconfirmed'}})
    assert uncertain['result'] == 'unknown'
    progress = finite_training_result('NAVIGATE', goal, {**receipt, 'arrived': False})
    assert progress['result'] == 'blocked'


@pytest.mark.asyncio
async def test_tool_timeout_preserves_original_navigation_id_and_unknown_stop(tmp_path, monkeypatch):
    import asyncio
    import time
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cloud.agents.common.effects import FileEffectLedger
    from cloud.go2.navigation.scope import current_navigation_request, navigation_effect_identity
    from cloud.go2.tools import executor, tools
    from cloud.space.execution import ExecutionContext

    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    context = ExecutionContext('timeout-test', 'visitor', False,
        expires_at=int(time.time() + 60), origin_kind='agent_autonomous')
    spec = replace(executor.get_tool_spec('go2_navigate'), timeout_s=.01)
    monkeypatch.setattr(executor, 'get_tool_spec', lambda _: spec)
    monkeypatch.setattr(executor, 'go2', SimpleNamespace(is_connected=True))
    monkeypatch.setattr(executor, 'runtime_for', lambda _: None)
    monkeypatch.setattr(executor, '_check_motion_owner', lambda *_: None)
    monkeypatch.setattr(executor, 'check_motion_preconditions', lambda *_: None)
    goal = {'target_type': 'visual', 'target': '面前的人'}
    monkeypatch.setattr(executor, '_training_preflight', AsyncMock(return_value={'allowed': True, 'params': goal}))

    async def interrupted_navigation(**params):
        task_id, _ = current_navigation_request()
        ledger = FileEffectLedger()
        identity = navigation_effect_identity(context, task_id)
        ledger.reserve(*identity, 'go2_navigate', params)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ledger.mark_result(*identity, {'result': 'accepted', 'task_id': task_id,
                'stop': {'result': 'accepted', 'reason': 'stop_unconfirmed'},
                'motion_receipts': [{'task_id': 'original-physical-task', 'status': 'unknown'}]})
            raise

    monkeypatch.setitem(tools.TOOL_FN_MAP, 'go2_navigate', interrupted_navigation)
    result = await executor.execute_tool('go2_navigate', goal, context=context, request_id='original-request')
    assert result['result'] == 'unknown'
    assert result['request_id'] == 'original-request'
    assert result['task_id'].startswith('navigation_')
    assert result['stop']['reason'] == 'stop_unconfirmed'
    assert result['motion_receipts'][0]['task_id'] == 'original-physical-task'
