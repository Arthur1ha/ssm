"""A/B/C authoring reaches the existing response and ordered execution boundary."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest

from cloud.agents.common.training import catalog as catalogs, service, store
from cloud.agents.common.training.responses import service as policies
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.agents.go2.workflows.free_explore import select_response
from cloud.api.tests.conftest import login_admin
from cloud.api.training import router
from cloud.space.execution import ExecutionContext


@pytest.fixture
def authoring_flow(monkeypatch, tmp_path, app):
    for name in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR', 'SPACE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    dog = {'unit_id': 'go2', 'agent_type': 'robot', 'observations': [],
           'skills': [{'invoke': {'action': action}, 'params_schema': {
               'type': 'object', 'properties': {}, 'additionalProperties': False}}
               for action in ('Dance1', 'Hello', 'Stretch')],
           'state_machine': {'regions': [{'id': 'body', 'state_field': 'body_state',
               'states': ['standing'], 'transitions': [
                   {'src': 'standing', 'dst': 'standing', 'trigger': action, 'action': action}
                   for action in ('Dance1', 'Hello', 'Stretch')]}]}}
    lamp = {'unit_id': 'desk_lamp', 'agent_type': 'actuator', 'skills': [],
            'state_machine': {'regions': [{'id': 'lamp', 'state_field': 'ism',
                'states': ['OFF', 'ON', 'BLINKING'], 'transitions': []}]}}
    source_catalog = catalogs.event_sources_for
    monkeypatch.setattr(catalogs, 'event_sources_for',
                        lambda card, _sources=None: source_catalog(card, [dog, lamp]))
    monkeypatch.setattr(service, '_targets', lambda space: {'go2': dog, 'desk_lamp': lamp}
                        if space == 'main' else {})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    monkeypatch.setattr(service, '_snapshot_execution_reasons', lambda *_a: [])
    app.include_router(router)
    catalog = catalogs.catalog_for(dog)

    def behavior(key, action, name):
        edge = next(row for row in catalog['transitions'] if row['action'] == action)
        following = next(row for row in catalog['transitions'] if row['action'] == 'Stretch')
        return {'key': key, 'operation': 'create', 'expected_revision': 0, 'name': name,
                'definition': {'origins': ['user_delegated', 'agent_autonomous'],
                               'steps': [{'transition_ids': [edge['id']], 'defaults': {}},
                                         {'transition_ids': [following['id']], 'defaults': {}}]}}

    def policy(mode, candidates):
        return {'operation': 'create', 'expected_revision': 0, 'name': '灯闪烁时回应',
                'desired_status': 'enabled', 'definition': {
                    'trigger': {'event_id': 'device.state_changed', 'where': {
                        'source_unit_id': 'desk_lamp', 'state_field': 'ism', 'value': 'BLINKING'}},
                    'mode': mode, 'instructions': '选择适合当前情境的行为，也可以暂不行动。'
                    if mode == 'agent' else '', 'candidates': candidates}}

    return SimpleNamespace(catalog=catalog, behavior=behavior, policy=policy, root=tmp_path)


async def propose(client, headers, env, *, behaviors=(), rules=(), text='请记住这个约定'):
    response = await client.post('/api/training/proposals', headers=headers, json={
        'unit_id': 'go2', 'capability_hash': env.catalog['hash'], 'user_text': text,
        'behaviors': list(behaviors), 'policies': list(rules)})
    assert response.status_code == 201, response.text
    return response.json()


async def confirm(client, headers, env, proposal):
    response = await client.post('/api/training/proposals/' + proposal['proposal_id'] + '/confirm',
        headers=headers, json={'expected_revision': 0, 'capability_hash': env.catalog['hash']})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_native_action_uses_board_proposal_instead_of_library(client, authoring_flow):
    env = authoring_flow
    headers = await login_admin(client)
    native = env.behavior('native', 'Hello', '挥手')
    native['definition']['steps'] = native['definition']['steps'][:1]
    body = {'unit_id': 'go2', 'capability_hash': env.catalog['hash'], 'user_text': '记住这个编排'}
    rejected = await client.post('/api/training/proposals', headers=headers, json={**body, 'behaviors': [native]})
    assert rejected.status_code == 422
    assert rejected.json()['detail']['code'] == 'single_action_requires_board'
    body['boards'] = [{'name': '互动', 'expected_revision': 0, 'entries': [],
        'behavior': {'name': '互动', 'expected_revision': 0, 'definition': {
            'origins': ['user_delegated'], 'graph': {'entry': 'ready', 'terminals': [],
                'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'standing'}],
                'transitions': [{'id': 'act', 'source': 'ready', 'target': 'ready',
                    'steps': native['definition']['steps'], 'completion': 'finish'}]}}}}]
    assert (await client.post('/api/training/proposals', json=body)).status_code == 403
    response = await client.post('/api/training/proposals', headers=headers, json=body)
    assert response.status_code == 201, response.text
    saved = await confirm(client, headers, env, response.json())
    assert saved['executed'] is False
    assert saved['boards'][0]['behavior_id'] == saved['behaviors'][0]['teaching_id']
    assert len(saved['behaviors'][0]['definition']['graph']['nodes']) == 1


@pytest.mark.asyncio
async def test_a_independent_behavior_is_confirmed_loaded_and_explicitly_executable(
        client, authoring_flow):
    env = authoring_flow
    headers = await login_admin(client)
    draft = await propose(client, headers, env,
                          behaviors=[env.behavior('dance', 'Dance1', '跳舞')])
    assert len(draft['behaviors']) == 1 and draft['policies'] == []
    assert store.list_records('go2', space_id='main') == []
    saved = await confirm(client, headers, env, draft)
    assert saved['saved'] is True and saved['policies'] == []
    record, = saved['behaviors']
    assert record['definition']['reusable'] is True
    assert record['definition'].get('trigger') is None
    assert record['loaded_revision'] is None
    assert policies.list_policies('go2') == []
    service.acknowledge('go2', {record['teaching_id']: {
        'revision': record['revision'], 'capability_hash': env.catalog['hash']}},
        service.ExecutorContext('go2', 'main'))
    prepared = {'unit_id': 'go2', 'catalog': env.catalog, 'record': record,
                'training_ref': record['teaching_id'], 'training_revision': record['revision'],
                'training_overrides': {}}
    context = ExecutionContext('explicit-dance', 'admin', True)
    calls = []
    result = await run_training_workflow(prepared, context, run_id='explicit-dance',
        snapshot=lambda: {'body_state': 'standing'},
        execute=lambda action, *_: calls.append(action) or {'result': 'ok'})
    assert result['result'] == 'ok' and calls == ['Dance1', 'Stretch']


@pytest.mark.asyncio
async def test_b_one_confirmation_saves_distinct_behavior_and_fixed_policy_then_executes_once(
        client, authoring_flow, api_env):
    env = authoring_flow
    headers = await login_admin(client)
    before = deepcopy(api_env[1].messages)
    draft = await propose(client, headers, env,
        behaviors=[env.behavior('dance', 'Dance1', '跳舞')],
        rules=[env.policy('fixed', [{'behavior_key': 'dance'}])], text='灯闪烁时跳舞')
    assert len(draft['behaviors']) == len(draft['policies']) == 1
    assert store.list_records('go2', space_id='main') == []
    assert policies.list_policies('go2') == []
    saved = await confirm(client, headers, env, draft)
    record, = saved['behaviors']
    policy, = saved['policies']
    reference, = policy['definition']['candidates']
    assert (reference['teaching_id'], reference['revision']) == (record['teaching_id'], 1)
    assert api_env[1].messages == before
    assert await confirm(client, headers, env, draft) == saved
    assert len(store.list_records('go2', space_id='main')) == len(policies.list_policies('go2')) == 1
    service.acknowledge('go2', {record['teaching_id']: {
        'revision': 1, 'capability_hash': env.catalog['hash']}}, service.ExecutorContext('go2', 'main'))
    now = time.time()
    event = {'id': 'device.state_changed', 'event_id': 'fresh-lamp-blink',
             'source_unit_id': 'desk_lamp', 'ts': now, 'deadline': now + 5,
             'goal_revision': 0, 'values': {'state_field': 'ism', 'value': 'BLINKING'}}
    prepared_response = prepare_response(event, [policy], store.list_records('go2', space_id='main'),
        env.catalog, {'state': {'body_state': 'standing'}, 'state_fresh': True})
    assert prepared_response['matched'] and len(prepared_response['candidates']) == 1
    decision = await select_response(policy, prepared_response['candidates'], event, {}, {})
    assert decision['choice'] == 'select' and decision['teaching_id'] == record['teaching_id']
    prepared = {'unit_id': 'go2', 'catalog': env.catalog, 'record': record,
                'training_ref': record['teaching_id'], 'training_revision': 1,
                'training_overrides': {}, 'response_policy_id': policy['policy_id'],
                'response_policy_revision': 1, 'trigger_event': event}
    context = ExecutionContext('fixed-response', 'visitor', False, origin_kind='agent_autonomous',
        expires_at=int(now + 120), trigger_event=event,
        response_policy_id=policy['policy_id'], response_policy_revision=1)
    calls = []
    async def run():
        return await run_training_workflow(prepared, context, run_id='lamp-response',
            snapshot=lambda: {'body_state': 'standing'},
            execute=lambda action, *_: calls.append(action) or {'result': 'ok'})
    assert (await run())['result'] == 'ok'
    assert (await run())['replayed'] is True and calls == ['Dance1', 'Stretch']


@pytest.mark.asyncio
async def test_c_policy_reuses_existing_behaviors_and_can_skip_without_a_dummy_behavior(
        client, authoring_flow):
    env = authoring_flow
    headers = await login_admin(client)
    behaviors = await confirm(client, headers, env, await propose(client, headers, env,
        behaviors=[env.behavior('dance', 'Dance1', '跳舞'), env.behavior('wave', 'Hello', '挥手')]))
    references = [{'teaching_id': row['teaching_id'], 'revision': row['revision']}
                  for row in behaviors['behaviors']]
    before = deepcopy(store.list_records('go2', space_id='main'))
    draft = await propose(client, headers, env, rules=[env.policy('agent', references)],
                          text='灯闪烁后，根据当前情境选择跳舞、挥手或暂不行动')
    assert draft['behaviors'] == []
    result = await confirm(client, headers, env, draft)
    assert result['behaviors'] == [] and len(result['policies']) == 1
    assert store.list_records('go2', space_id='main') == before

    class QuietModel:
        def with_structured_output(self, *_a, **_k):
            return self
        async def ainvoke(self, _messages):
            return {'choice': 'skip', 'teaching_id': None}

    decision = await select_response(result['policies'][0], references, {}, {}, {}, model=QuietModel())
    assert decision['choice'] == 'skip' and decision['teaching_id'] is None
    assert len(store.list_records('go2', space_id='main')) == 2


@pytest.mark.asyncio
async def test_old_drafts_are_not_read_or_confirmed_and_source_files_are_untouched(
        client, authoring_flow):
    env = authoring_flow
    old_path = env.root / 'SSM_TRAINING_DIR' / 'main' / 'go2.json'
    old_path.parent.mkdir(parents=True)
    old_path.write_text('{"schema_version":2,"proposals":{"old_draft":{}}}')
    before = old_path.read_bytes()
    headers = await login_admin(client)
    response = await client.get('/api/devices/go2/training')
    assert response.status_code == 200, response.text
    assert response.json()['records'] == [] and response.json()['proposals'] == []
    rejected = await client.post('/api/training/proposals/old_draft/confirm', headers=headers,
        json={'expected_revision': 0, 'capability_hash': env.catalog['hash']})
    assert rejected.status_code == 404
    assert old_path.read_bytes() == before
