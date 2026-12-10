"""Autonomous lighting preferences preserve the current physical goal."""
from types import SimpleNamespace
import pytest

from cloud.api import intents
from cloud.api.tests.conftest import login_admin


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', ['command', 'autonomy'])
async def test_lamp_autonomy_configuration_keeps_goal_and_control(client, app, monkeypatch, endpoint):
    from cloud.esp32.router import router
    app.include_router(router)
    changes = []
    agent = SimpleNamespace(set_autonomy_mode=changes.append, get_autonomy_mode=lambda: changes[-1])
    monkeypatch.setattr('cloud.esp32.service.get_agent', lambda: agent)
    monkeypatch.setattr(intents, '_configured_card', lambda _uid: {'unit_id': 'esp32_desk_led'})

    async def forbidden(*_a, **_k):
        raise AssertionError('An autonomy preference cannot take over the current goal')

    monkeypatch.setattr(intents, 'begin_user_goal', forbidden)
    monkeypatch.setattr('cloud.api.activity.user_intervention', forbidden)
    body = {'action': 'set_mode', 'params': {'axis': 'autonomy', 'value': 'manual'}}
    path = '/api/commands/esp32_desk_led' if endpoint == 'command' else '/api/esp32/autonomy'
    request = client.post if endpoint == 'command' else client.put
    payload = body if endpoint == 'command' else {'mode': 'manual'}
    assert (await request(path, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await request(path, json=payload)).status_code == 403
    result = await request(path, json=payload, headers=headers)
    assert result.status_code == 200, result.text
    assert changes == ['manual']
