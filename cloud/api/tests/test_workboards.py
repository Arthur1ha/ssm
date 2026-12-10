"""Whiteboard graphs own their listeners through the authenticated save boundary."""
from copy import deepcopy
import pytest

from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.api.workboards import router
from cloud.api.tests.conftest import login_admin
from cloud.agents.common.training import store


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


def graph_payload(env):
    steps = [row['definition']['steps'][0] for row in env.records]
    return {'unit_id': env.card['unit_id'], 'expected_revision': 0,
        'capability_hash': env.catalog['hash'], 'name': '迎宾流程',
        'behavior': {'expected_revision': 0, 'name': '迎宾流程', 'definition': {'graph': {
            'entry': 'start', 'terminals': ['finished'], 'nodes': [
                {'id': node, 'field': 'body_state', 'value': 'idle'}
                for node in ('start', 'waiting', 'finished')], 'transitions': [
                    {'id': 'greet', 'source': 'start', 'target': 'waiting',
                     'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}},
                     'steps': [deepcopy(steps[0])]},
                    {'id': 'dance', 'source': 'waiting', 'target': 'finished',
                     'trigger': {'event_id': 'sensor.signal', 'where': {'detected': False}},
                     'steps': [deepcopy(steps[1])]}]}}}}


@pytest.mark.asyncio
async def test_saved_graph_is_only_source_of_listener_and_replacement(
        client, app, policy_env, api_env):
    app.include_router(router)
    env = policy_env
    headers = await login_admin(client)
    path = '/api/training/workboards/save'
    payload = graph_payload(env)
    messages = list(api_env[1].messages)
    response = await client.post(path, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first['executed'] is False
    assert len(first['policies']) == 1, 'A later wait at the same physical state cannot become a listener'
    assert first['policies'][0]['definition']['trigger']['where'] == {'detected': True}
    assert first['behavior']['entry_policy_ids'] == first['board']['policy_ids']
    assert first['behavior']['definition']['graph']['nodes'] == payload['behavior']['definition']['graph']['nodes']

    updated = deepcopy(payload)
    updated.update(board_id=first['board']['board_id'], expected_revision=first['board']['revision'])
    updated['behavior'].update(teaching_id=first['behavior']['teaching_id'],
                               expected_revision=first['behavior']['revision'])
    updated['behavior']['definition']['graph']['transitions'][0]['trigger']['where']['detected'] = False
    response = await client.post(path, json=updated, headers=headers)
    assert response.status_code == 200, response.text
    second = response.json()
    active = [row for row in responses.list_policies(env.card['unit_id']) if row['desired_status'] == 'enabled']
    assert len(active) == 1
    assert active[0]['definition']['trigger']['where'] == {'detected': False}
    assert second['board']['policy_ids'] == [active[0]['policy_id']]
    stale = await client.post(path, json=updated, headers=headers)
    assert stale.status_code == 409
    assert api_env[1].messages == messages, 'Editing and saving must never execute physical actions'

    updated.update(expected_revision=second['board']['revision'])
    updated['behavior']['expected_revision'] = second['behavior']['revision']
    updated['behavior']['definition']['graph']['transitions'][0]['trigger'] = {
        'event_id': 'user.request', 'where': {}}
    response = await client.post(path, json=updated, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['board']['policy_ids'] == []
    assert all(row['desired_status'] == 'removed' for row in responses.list_policies(env.card['unit_id']))


@pytest.mark.asyncio
async def test_paused_listener_stays_paused_when_first_event_changes(client, app, policy_env):
    app.include_router(router)
    env = policy_env
    headers = await login_admin(client)
    payload = graph_payload(env)
    payload['response_enabled'] = False
    response = await client.post('/api/training/workboards/save', json=payload, headers=headers)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first['policies'][0]['desired_status'] == 'disabled'
    payload.pop('response_enabled')
    payload.update(board_id=first['board']['board_id'], expected_revision=first['board']['revision'])
    payload['behavior'].update(teaching_id=first['behavior']['teaching_id'],
                               expected_revision=first['behavior']['revision'])
    payload['behavior']['definition']['graph']['transitions'][0]['trigger']['where']['detected'] = False
    response = await client.post('/api/training/workboards/save', json=payload, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['policies'][0]['desired_status'] == 'disabled'
    before = store.list_records(env.card['unit_id'], space_id='main')
    injected = {**payload, 'entries': [{'trigger': {'event_id': 'sensor.signal', 'where': {'detected': True}}}]}
    assert (await client.post('/api/training/workboards/save', json=injected, headers=headers)).status_code == 422
    assert store.list_records(env.card['unit_id'], space_id='main') == before
