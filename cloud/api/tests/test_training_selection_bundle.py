"""Selected bundle members keep their exact draft identity through chat ingress."""
from copy import deepcopy

import pytest

from cloud.agents.common.training import service, store
from cloud.api import intents
from cloud.api.tests.conftest import login_admin
from cloud.api.tests.test_training_authoring_flow import authoring_flow, propose, confirm  # noqa: F401


@pytest.fixture
def selection_api(authoring_flow, monkeypatch):
    env = authoring_flow
    env.forwarded = []
    async def begin(session, *_args, **_kwargs):
        return {**session, 'goal_revision': 1}
    async def internal(path, method, session, body=None):
        assert (path, method) == ('/api/go2/chat', 'POST')
        env.forwarded.append((deepcopy(session), deepcopy(body)))
        return {'result': 'ok'}
    monkeypatch.setattr(intents, 'begin_user_goal', begin)
    monkeypatch.setattr(intents, '_internal_request', internal)
    return env


def selection(env, proposal, index=0, *, identity=True):
    member = proposal['behaviors'][index]['after']
    value = {'unit_id': 'go2', 'proposal_id': proposal['proposal_id'],
             'transition_id': member['definition']['steps'][0]['transition_ids'][0]}
    if identity:
        value['teaching_id'] = member['teaching_id']
    return value


async def chat(client, headers, selected):
    return await client.post('/api/commands/go2', headers=headers,
        json={'action': 'chat', 'params': {'message': '把选中的行为名称改短一点', 'selection': selected}})


@pytest.mark.asyncio
async def test_chat_accepts_exact_unsaved_bundle_member_and_keeps_cookie_csrf_boundary(client, selection_api):
    env = selection_api
    headers = await login_admin(client)
    draft = await propose(client, headers, env, behaviors=[
        env.behavior('first-dance', 'Dance1', '跳舞'), env.behavior('second-dance', 'Dance1', '另一种跳舞')])
    selected = selection(env, draft, 1)
    assert store.list_records('go2', space_id='main') == []
    assert (await chat(client, {}, selected)).status_code == 403
    response = await chat(client, headers, selected)
    assert response.status_code == 200, response.text
    context, forwarded = env.forwarded[-1]
    assert forwarded['selection'] == selected
    assert context['actor'] == 'admin' and intents._context(context)['persist'] is True
    assert store.list_records('go2', space_id='main') == []


@pytest.mark.asyncio
async def test_member_identity_is_required_for_ambiguous_transition_and_derived_for_unique_member(client, selection_api):
    env = selection_api
    headers = await login_admin(client)
    ambiguous = await propose(client, headers, env, behaviors=[
        env.behavior('one', 'Dance1', '跳舞一'), env.behavior('two', 'Dance1', '跳舞二')])
    assert (await chat(client, headers, selection(env, ambiguous, identity=False))).status_code == 422
    assert env.forwarded == []
    unique = await propose(client, headers, env, behaviors=[env.behavior('wave', 'Hello', '挥手')])
    response = await chat(client, headers, selection(env, unique, identity=False))
    assert response.status_code == 200, response.text
    assert env.forwarded[-1][1]['selection']['teaching_id'] == unique['behaviors'][0]['after']['teaching_id']


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['other_member_transition', 'other_proposal_identity', 'missing_proposal', 'unit', 'authority'])
async def test_selection_cannot_mix_member_proposal_unit_or_authority(client, selection_api, change):
    env = selection_api
    headers = await login_admin(client)
    draft = await propose(client, headers, env, behaviors=[
        env.behavior('dance', 'Dance1', '跳舞'), env.behavior('wave', 'Hello', '挥手')])
    selected = selection(env, draft)
    if change == 'other_member_transition':
        selected['transition_id'] = selection(env, draft, 1)['transition_id']
    elif change == 'other_proposal_identity':
        other = await propose(client, headers, env, behaviors=[env.behavior('other', 'Dance1', '另一个行为')])
        selected['teaching_id'] = other['behaviors'][0]['after']['teaching_id']
    elif change == 'missing_proposal':
        selected.pop('proposal_id')
    elif change == 'unit':
        selected['unit_id'] = 'desk_lamp'
    else:
        selected['actor'] = 'admin'
    response = await chat(client, headers, selected)
    assert response.status_code == 422, response.text
    assert env.forwarded == []


@pytest.mark.asyncio
async def test_another_authenticated_session_cannot_select_the_proposal(client, selection_api):
    env = selection_api
    headers = await login_admin(client)
    draft = await propose(client, headers, env, behaviors=[env.behavior('dance', 'Dance1', '跳舞')])
    selected = selection(env, draft)
    client.cookies.clear()
    other_headers = await login_admin(client)
    response = await chat(client, other_headers, selected)
    assert response.status_code == 422
    assert env.forwarded == []


@pytest.mark.asyncio
@pytest.mark.parametrize('inactive', ['confirmed', 'cancelled', 'superseded', 'expired', 'capability_changed'])
async def test_inactive_or_capability_stale_proposals_cannot_reenter_chat(client, selection_api, monkeypatch, inactive):
    env = selection_api
    headers = await login_admin(client)
    draft = await propose(client, headers, env, behaviors=[env.behavior('dance', 'Dance1', '跳舞')])
    selected = selection(env, draft)
    if inactive == 'confirmed':
        await confirm(client, headers, env, draft)
    elif inactive == 'cancelled':
        response = await client.post('/api/training/proposals/' + draft['proposal_id'] + '/cancel', headers=headers)
        assert response.status_code == 200
    elif inactive == 'superseded':
        response = await client.post('/api/training/proposals', headers=headers, json={
            **draft['request'], 'supersedes_proposal_id': draft['proposal_id'], 'user_text': '修改这份草案'})
        assert response.status_code == 201, response.text
    elif inactive == 'expired':
        monkeypatch.setattr(service, '_now', lambda: draft['expires_at'] + 1)
    else:
        card = service._target('go2', 'main')
        card['skills'][0]['params_schema']['properties']['new_parameter'] = {'type': 'integer'}
    response = await chat(client, headers, selected)
    assert response.status_code == 422, response.text
    assert env.forwarded == []


@pytest.mark.asyncio
async def test_changed_base_revision_rejects_draft_selection_even_when_identity_exists(client, selection_api):
    env = selection_api
    headers = await login_admin(client)
    initial = await propose(client, headers, env, behaviors=[env.behavior('dance', 'Dance1', '跳舞')])
    record = (await confirm(client, headers, env, initial))['behaviors'][0]
    edit = env.behavior('dance', 'Dance1', '新跳舞名称')
    edit.update(operation='update', teaching_id=record['teaching_id'], expected_revision=1)
    draft = await propose(client, headers, env, behaviors=[edit])
    concurrent = await propose(client, headers, env, behaviors=[{**edit, 'name': '其他修改'}])
    await confirm(client, headers, env, concurrent)
    response = await chat(client, headers, selection(env, draft))
    assert response.status_code == 422, response.text
    assert env.forwarded == []
