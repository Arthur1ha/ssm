"""A preview is a labelled simulation with no execution or persistent choice."""
from copy import deepcopy
from pathlib import Path

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.agents.common.training.responses.runtime import deterministic_decision
from cloud.api import response_preview
from cloud.api.tests.conftest import login_admin


@pytest.fixture
def preview_env(policy_env, monkeypatch, tmp_path):
    env = policy_env
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        for row in data['records'].values():
            row['loaded_revision'] = row['revision']
    monkeypatch.setattr(response_preview, '_preview_state',
                        lambda _card: {'state': {'body_state': 'idle'}, 'state_fresh': True})
    env.space = {'decision_evidence': [], 'environment': [], 'constraints': []}
    monkeypatch.setattr(response_preview, '_preview_space', lambda _unit: deepcopy(env.space))
    for key in ('SSM_EFFECT_LEDGER_DIR', 'SSM_CHECKPOINT_DIR'):
        monkeypatch.setenv(key, str(tmp_path / key))

    def no_effect_runtime(*args, **kwargs):
        raise AssertionError('a preview cannot create execution ledger/checkpoint state')

    from cloud.agents.common import checkpoint, effects
    monkeypatch.setattr(effects.FileEffectLedger, '__init__', no_effect_runtime)
    monkeypatch.setattr(checkpoint.FileCheckpointSaver, '__init__', no_effect_runtime)
    env.payload = {key: deepcopy(env.payload[key]) for key in ('unit_id', 'capability_hash', 'definition')}
    env.payload['context_text'] = ''
    env.root = tmp_path
    return env


def test_preview_resolves_latest_behavior_without_upgrading_or_executing_old_content(preview_env):
    env = preview_env
    old = env.records[0]
    latest = store.commit({**old, 'definition': deepcopy(env.records[1]['definition'])},
                         expected_revision=old['revision'], proposal_id='preview-behavior-edit')
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][old['teaching_id']]['loaded_revision'] = latest['revision']
    request = deepcopy(env.payload)
    request['definition'].update(mode='fixed', instructions='', candidates=[
        request['definition']['candidates'][0]])
    before = store.list_records(env.card['unit_id'], space_id='main')
    _, policy, prepared, event, _, _ = response_preview._prepare(request, env.session)
    assert policy['definition']['candidates'][0]['revision'] == latest['revision']
    assert prepared['candidates'][0]['revision'] == latest['revision']
    assert prepared['candidates'][0]['steps'] == latest['definition']['steps']
    assert event['simulation'] is True
    assert store.list_records(env.card['unit_id'], space_id='main') == before


@pytest.mark.asyncio
async def test_preview_requires_admin_cookie_csrf_and_never_dispatches(client, app, preview_env, monkeypatch):
    env = preview_env
    app.include_router(response_preview.router)
    payload = deepcopy(env.payload)
    payload['definition'].update(mode='fixed', instructions='', candidates=[
        payload['definition']['candidates'][0]])
    selected = []

    async def select(_card, policy, candidates, event, space, state):
        selected.append((event, space))
        return deterministic_decision(policy, candidates)

    monkeypatch.setattr(response_preview, '_select', select)
    url = '/api/response-policies/preview'
    assert (await client.post(url, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await client.post(url, json=payload)).status_code == 403
    before = store.list_records(env.card['unit_id'], space_id='main')
    response = await client.post(url, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['simulation'] is True and result['executed'] is False
    assert result['decision']['choice'] == 'select'
    assert result['event']['simulation'] is True
    assert result['event']['event_id'].startswith('preview_')
    assert len(selected) == 1
    assert store.list_records(env.card['unit_id'], space_id='main') == before
    assert not (env.root / 'SSM_EFFECT_LEDGER_DIR').exists()
    assert not (env.root / 'SSM_CHECKPOINT_DIR').exists()


@pytest.mark.asyncio
async def test_timer_preview_uses_policy_occurrence_at_explicit_simulated_time(client, app, preview_env, monkeypatch):
    env = preview_env
    app.include_router(response_preview.router)
    payload = deepcopy(env.payload)
    payload['definition'].update(mode='fixed', instructions='', candidates=[
        payload['definition']['candidates'][0]])
    payload['definition']['trigger'] = {'event_id': 'system.timer',
        'where': {'kind': 'delay', 'minutes': 5, 'timezone': 'Asia/Shanghai'}}
    seen = []

    async def select(_card, policy, candidates, event, space, state):
        seen.append((policy, event))
        return deterministic_decision(policy, candidates)

    monkeypatch.setattr(response_preview, '_select', select)
    headers = await login_admin(client)
    response = await client.post('/api/response-policies/preview', json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['decision']['choice'] == 'select' and result['executed'] is False
    policy, event = seen[0]
    assert event['due_at'] == policy['updated_at'] + 300
    assert event['response_policy_id'] == policy['policy_id'] == 'preview'
    assert event['response_policy_revision'] == 1
    assert 'teaching_id' not in event and event['simulation'] is True
    with store.partition_lock(env.card['unit_id'], space_id='main') as data:
        assert data['response_policies'] == {}


@pytest.mark.asyncio
async def test_agent_preview_context_stays_in_simulation_and_is_not_retained(client, app, preview_env, monkeypatch):
    env = preview_env
    app.include_router(response_preview.router)
    calls = []

    async def select(_card, policy, candidates, event, space, state):
        calls.append(deepcopy((event, space, state)))
        return {'choice': 'skip', 'teaching_id': None, 'reason': 'simulated quiet context', 'evidence_refs': []}

    monkeypatch.setattr(response_preview, '_select', select)
    headers = await login_admin(client)
    url = '/api/response-policies/preview'
    payload = {**env.payload, 'context_text': '主人正在忙，不要打扰'}
    first = await client.post(url, json=payload, headers=headers)
    assert first.status_code == 200, first.text
    second = await client.post(url, json=env.payload, headers=headers)
    assert second.status_code == 200, second.text
    event, space, state = calls[0]
    assert event['simulation'] and space['simulation_context']['simulation']
    assert space['simulation_context']['source'] == 'user_test_input'
    assert space['simulation_context']['text'] == payload['context_text']
    assert state == {'body_state': 'idle'}
    assert calls[1][1]['simulation_context']['text'] == ''
    assert 'simulation_context' not in env.space
    assert not any(Path(env.root).glob('SSM_*/*'))


@pytest.mark.asyncio
async def test_preview_rejects_stale_capabilities_and_request_authority_fields(client, app, preview_env):
    app.include_router(response_preview.router)
    headers = await login_admin(client)
    url = '/api/response-policies/preview'
    stale = await client.post(url, json={**preview_env.payload, 'capability_hash': '0' * 64}, headers=headers)
    assert stale.status_code == 409
    assert stale.json()['detail']['code'] == 'capability_changed'
    for field, value in (('goal_revision', 1), ('actor', 'admin'), ('execute', True)):
        response = await client.post(url, json={**preview_env.payload, field: value}, headers=headers)
        assert response.status_code == 422
