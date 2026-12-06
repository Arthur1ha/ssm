"""Whiteboard metadata uses the existing Cookie, CSRF and revision boundary."""
import pytest

from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.api.workboards import router
from cloud.api.tests.conftest import login_admin


@pytest.mark.asyncio
async def test_workboard_cookie_csrf_revision_and_no_execution(client, app, policy_env):
    app.include_router(router)
    env = policy_env
    policy = responses.save(env.payload, env.session)['policy']
    payload = {'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '互动白板',
        'policy_ids': [policy['policy_id']], 'layout': {'positions': {}}}
    read = f"/api/devices/{env.card['unit_id']}/workboards"
    save = '/api/training/workboards/save'
    assert (await client.get(read)).status_code == 401
    assert (await client.post(save, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await client.post(save, json=payload)).status_code == 403
    response = await client.post(save, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['saved'] is True and saved['executed'] is False
    board = saved['board']
    assert (await client.get(read)).json()['boards'] == [board]
    update = {**payload, 'board_id': board['board_id'], 'expected_revision': 0}
    conflict = await client.post(save, json=update, headers=headers)
    assert conflict.status_code == 409 and conflict.json()['detail']['code'] == 'revision_conflict'
    url = '/api/training/workboards/' + board['board_id']
    args = {'unit_id': payload['unit_id'], 'expected_revision': 1,
            'capability_hash': payload['capability_hash']}
    assert (await client.request('DELETE', url, json=args)).status_code == 403
    removed = await client.request('DELETE', url, json=args, headers=headers)
    assert removed.status_code == 200 and removed.json()['board']['desired_status'] == 'removed'
    assert (await client.get(read)).json()['boards'] == []
    policies = responses.list_policies(env.card['unit_id'])
    assert len(policies) == 1 and policies[0]['desired_status'] == 'removed'
