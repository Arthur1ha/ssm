"""Editing base-canvas conversions retains the standard authenticated write boundary."""
from copy import deepcopy

import pytest

from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.agents.common.training.tests.test_base_control_workboards import request_for
from cloud.api.tests.conftest import login_admin
from cloud.api.workboards import router


@pytest.mark.asyncio
async def test_base_control_metadata_round_trip_requires_cookie_csrf_and_real_card_source(client, app, policy_env):
    app.include_router(router)
    env = policy_env
    card = deepcopy(env.card)
    payload = request_for(env, trigger={'event_id': 'sensor.signal', 'where': {'detected': True}})
    path = '/api/training/workboards/save'
    assert (await client.post(path, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await client.post(path, json=payload)).status_code == 403
    invented = await client.post(path, json={**payload, 'source_transition_id': 'invented'}, headers=headers)
    assert invented.status_code == 422
    assert invented.json()['detail']['code'] == 'workboard_source_unavailable'
    response = await client.post(path, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['saved'] is True and saved['executed'] is False
    assert saved['policies'][0]['definition']['trigger'] == payload['behavior']['definition']['graph']['transitions'][0]['trigger']
    assert saved['behavior']['entry_policy_ids'] == saved['board']['policy_ids']
    board = saved['board']
    assert board['source_transition_id'] == payload['source_transition_id']
    reopened = (await client.get(f"/api/devices/{env.card['unit_id']}/workboards")).json()
    assert reopened['boards'] == [board]
    assert reopened['owned_behavior_ids'] == [saved['behavior']['teaching_id']]
    assert env.card == card
    duplicate = await client.post(path, json=payload, headers=headers)
    assert duplicate.status_code == 409
    assert duplicate.json()['detail']['code'] == 'workboard_source_conflict'
