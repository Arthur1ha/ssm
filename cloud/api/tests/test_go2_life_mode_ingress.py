"""Both autonomy configuration and life buttons bind a trusted user goal."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from cloud.api import intents


@pytest.mark.asyncio
@pytest.mark.parametrize('action,params,path,body', [
    ('set_mode', {'axis': 'autonomy', 'value': 'free_explore'}, '/api/go2/autonomy', {'mode': 'free_explore'}),
    ('set_mode', {'axis': 'autonomy', 'value': 'manual'}, '/api/go2/autonomy', {'mode': 'manual'}),
    ('LIFE', {'action': 'start_explore'}, '/api/go2/life', {'action': 'start_explore', 'request_id': 'mode-request'}),
    ('LIFE', {'action': 'stop_explore'}, '/api/go2/life', {'action': 'stop_explore', 'request_id': 'mode-request'}),
])
async def test_mode_and_life_dispatch_share_goal_handoff(monkeypatch, action, params, path, body):
    session = {'actor': 'admin', 'session_id': 'mode-session'}
    bound = {**session, 'goal_revision': 7}
    begin = AsyncMock(return_value=bound)
    internal = AsyncMock(return_value={'result': 'ok'})
    monkeypatch.setattr(intents, 'begin_user_goal', begin)
    monkeypatch.setattr(intents, '_internal_request', internal)
    monkeypatch.setattr(intents, 'ensure_go2_action', lambda *_: None)
    await intents._dispatch_go2(action, params, session, request_id='mode-request')
    begin.assert_awaited_once_with(session, 'mode-request')
    internal.assert_awaited_once_with(path, 'PUT' if action == 'set_mode' else 'POST', bound, body)


@pytest.mark.asyncio
@pytest.mark.parametrize('actor,value,status', [('visitor', 'free_explore', 403), ('admin', 'invalid', 400)])
async def test_invalid_mode_does_not_interrupt_existing_goal(monkeypatch, actor, value, status):
    begin, internal = AsyncMock(), AsyncMock()
    monkeypatch.setattr(intents, 'begin_user_goal', begin)
    monkeypatch.setattr(intents, '_internal_request', internal)
    with pytest.raises(HTTPException) as exc:
        await intents._dispatch_go2('set_mode', {'axis': 'autonomy', 'value': value},
                                   {'actor': actor, 'session_id': 'mode-session'})
    assert exc.value.status_code == status
    begin.assert_not_awaited()
    internal.assert_not_awaited()
