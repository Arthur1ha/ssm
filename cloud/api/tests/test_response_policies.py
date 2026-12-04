"""Cookie and CSRF boundaries for confirmed response strategy edits."""
import pytest

from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.api.response_policies import router
from cloud.api.tests.conftest import login_admin


@pytest.mark.asyncio
async def test_response_policy_cookie_csrf_and_revision_boundaries(client, app, policy_env):
    app.include_router(router)
    payload = policy_env.payload
    read = f"/api/devices/{policy_env.card['unit_id']}/response-policies"
    save = '/api/response-policies/save'
    assert (await client.get(read)).status_code == 401
    assert (await client.post(save, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await client.post(save, json=payload)).status_code == 403
    response = await client.post(save, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    policy = response.json()['policy']
    assert (await client.get(read)).json()['policies'][0]['policy_id'] == policy['policy_id']
    conflict = await client.post(save, json=payload, headers=headers)
    assert conflict.status_code == 409 and conflict.json()['detail']['code'] == 'response_policy_conflict'
    remove = '/api/response-policies/' + policy['policy_id']
    args = {'unit_id': payload['unit_id'], 'expected_revision': 1,
            'capability_hash': payload['capability_hash']}
    assert (await client.request('DELETE', remove, json=args)).status_code == 403
    removed = await client.request('DELETE', remove, json=args, headers=headers)
    assert removed.status_code == 200 and removed.json()['policy']['desired_status'] == 'removed'
    stale = await client.request('DELETE', remove, json=args, headers=headers)
    assert stale.status_code == 409
    assert (await client.get(read)).json()['policies'] == []
