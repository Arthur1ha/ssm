"""Authenticated visual editing and play reach the original role Graph."""
import pytest
from langchain_core.messages import AIMessage

from cloud.api import intents
from cloud.api.training import router as training_router
from cloud.api.tests.conftest import login_admin
from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.go2.tests.test_graph_entry import entry, ScriptedModel  # noqa: F401
from cloud.go2.command_request_checks import device  # noqa: F401
from cloud.space.execution import ExecutionContext
from cloud.agents.common.training.lamp_contract_checks import lamp_training  # noqa: F401


@pytest.fixture
def visual_api(monkeypatch, tmp_path):
    for variable in ('SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_CHECKPOINT_DIR',
                     'SSM_RUN_INDEX_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(variable, str(tmp_path / variable))
    from cloud.go2.card import _build_go2_card
    card = _build_go2_card()
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_targets', lambda *_args: {'go2': card})
    monkeypatch.setattr(service, '_emit', lambda *_args, **_kwargs: None)
    definition = {'origins': ['user_delegated', 'agent_autonomous'],
        'steps': [{'transition_ids': [next(edge['id'] for edge in catalog['transitions']
            if edge['action'] == action and edge['src'] == 'standing')], 'defaults': {}}
            for action in ('Hello', 'Dance1')]}
    return card, {'name': '自定义动作组合', 'capability_hash': catalog['hash'], 'definition': definition}


@pytest.mark.asyncio
async def test_visual_save_is_one_authenticated_commit_without_confirmation_or_dispatch(
        client, app, visual_api, api_env, monkeypatch):
    app.include_router(training_router)
    _, draft = visual_api
    payload = {'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0,
               'save_id': 'save_once', **draft}
    path = '/api/training/board/save'
    assert (await client.post(path, json=payload)).status_code == 401
    headers = await login_admin(client)
    assert (await client.post(path, json=payload)).status_code == 403
    assert (await client.post(path, json={**payload, 'actor': 'admin'}, headers=headers)).status_code == 422
    assert (await client.post(path, json={**payload, 'user_text': '不能伪造用户原话'}, headers=headers)).status_code == 422
    events = []
    monkeypatch.setattr(service, '_emit', lambda event, **_: events.append(event))
    before = list(api_env[1].messages)
    response = await client.post(path, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['revision'] == 1 and saved['loaded_revision'] is None
    assert len(store.list_records('go2', space_id='main')) == 1
    assert events == ['training.updated']
    assert api_env[1].messages == before
    assert (await client.get('/api/training/proposals?unit_id=go2')).json()['proposals'] == []
    snapshot = (await client.get('/api/devices/go2/training')).json()
    assert snapshot['proposals'] == [] and snapshot['records'][0]['teaching_id'] == saved['teaching_id']
    retry = await client.post(path, json=payload, headers=headers)
    assert retry.status_code == 200 and retry.json() == saved
    assert events == ['training.updated'] and len(store.list_records('go2', space_id='main')) == 1
    changed = await client.post(path, json={**payload, 'name': '不能复用同一次保存'}, headers=headers)
    assert changed.status_code == 409


@pytest.mark.asyncio
async def test_visual_save_renames_same_teaching_preserves_layout_and_rejects_stale_version(client, app, visual_api):
    app.include_router(training_router)
    _, draft = visual_api
    headers = await login_admin(client)
    payload = {'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0, 'save_id': 'first', **draft,
               'layout': {'nodes': [{'id': 'start', 'field': 'body_state', 'value': 'standing', 'x': 100, 'y': 150}], 'edges': []}}
    first = (await client.post('/api/training/board/save', json=payload, headers=headers)).json()
    update = {**payload, 'operation': 'update', 'teaching_id': first['teaching_id'],
              'expected_revision': 1, 'save_id': 'rename', 'name': '改后的教导名称'}
    result = await client.post('/api/training/board/save', json=update, headers=headers)
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved['teaching_id'] == first['teaching_id'] and saved['revision'] == 2
    assert saved['definition'] == first['definition'] and saved['layout'] == first['layout']
    assert saved['history'][0]['name'] == draft['name'] and saved['name'] == update['name']
    retry = await client.post('/api/training/board/save', json=update, headers=headers)
    assert retry.status_code == 200 and retry.json() == saved
    stale = await client.post('/api/training/board/save', json={**update, 'save_id': 'stale'}, headers=headers)
    assert stale.status_code == 409
    assert store.list_records('go2', space_id='main')[0]['revision'] == 2


@pytest.mark.asyncio
async def test_retired_connections_cannot_create_independent_teachings(client, app, visual_api):
    app.include_router(training_router)
    _, draft = visual_api
    headers = await login_admin(client)
    response = await client.post('/api/training/board/save', headers=headers, json={
        'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0,
        'save_id': 'retired-connections', **draft, 'connections': []})
    assert response.status_code == 422
    assert store.list_records('go2', space_id='main') == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['draft', 'overridden_definition', 'stale', 'missing'])
async def test_formal_play_rejects_unsaved_definitions_and_unavailable_saved_versions(
        client, visual_api, monkeypatch, kind):
    from cloud.agents.common.training.board import save_visual
    import time
    from unittest.mock import AsyncMock
    _, draft = visual_api
    saved = save_visual({'unit_id': 'go2', 'operation': 'create', 'save_id': 'formal-save',
        'expected_revision': 0, **draft}, {'actor': 'admin', 'space_id': 'main',
        'session_id': 'formal-editor', 'expires_at': time.time() + 300})
    params = {'teaching_id': saved['teaching_id'], 'revision': saved['revision']}
    if kind == 'draft':
        params = draft
    elif kind == 'overridden_definition':
        params['definition'] = draft['definition']
    elif kind == 'stale':
        params['revision'] += 1
    else:
        params['teaching_id'] = 'missing'
    internal = AsyncMock(side_effect=AssertionError('Invalid play must never reach a device'))
    monkeypatch.setattr(intents, '_internal_request', internal)
    headers = await login_admin(client)
    response = await client.post('/api/commands/go2', headers=headers, json={
        'action': 'run_behavior', 'params': params, 'request_id': 'rejected-play'})
    assert response.status_code == 422 and 'invalid_saved_behavior' in response.text
    internal.assert_not_awaited()
    assert len(store.list_records('go2', space_id='main')) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    {'capability_hash': '0' * 64},
    {'layout': {'nodes': [{'id': 'fake', 'field': 'body_state', 'value': 'invented', 'x': 0, 'y': 0}]}},
    {'definition': {'steps': [], 'origins': ['user_delegated']}},
])
async def test_visual_save_rejects_changed_capabilities_invented_states_and_incomplete_edits(client, app, visual_api, change):
    app.include_router(training_router)
    _, draft = visual_api
    headers = await login_admin(client)
    result = await client.post('/api/training/board/save', headers=headers, json={
        'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0, 'save_id': 'invalid', **draft, **change})
    assert result.status_code in (409, 422), result.text
    assert not store.list_records('go2', space_id='main')


@pytest.mark.asyncio
@pytest.mark.parametrize('edge_layout', [
    {'sourcePort': 'top', 'targetPort': 'right', 'inputSide': 'right', 'outputSide': 'left'},
    {'sourceAnchor': {'x': 0.23, 'y': 0}, 'targetAnchor': {'x': 1, 'y': 0.71},
     'inputSide': 'top', 'outputSide': 'bottom'},
])
async def test_teaching_layout_round_trips_with_full_chain_and_survives_chat_edits(
        client, app, visual_api, edge_layout):
    app.include_router(training_router)
    _, draft = visual_api
    layout = {'nodes': [{'id': 'behavior_start', 'field': 'body_state', 'value': 'standing',
                         'x': 125, 'y': 180}],
              'edges': [{'id': 'behavior_main', **edge_layout,
                         'position': {'x': 280, 'y': 90}}]}
    headers = await login_admin(client)
    saved = await client.post('/api/training/board/save', headers=headers, json={
        'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0,
        'save_id': 'layout-round-trip', 'layout': layout, **draft})
    assert saved.status_code == 200, saved.text
    record = saved.json()
    assert record['layout']['nodes'] == layout['nodes']
    assert [{key: value for key, value in edge.items() if value is not None}
            for edge in record['layout']['edges']] == layout['edges']
    assert len(record['definition']['steps']) == 2
    assert record['loaded_revision'] is None
    snapshot = await client.get('/api/devices/go2/training')
    assert snapshot.status_code == 200, snapshot.text
    reopened = snapshot.json()['records'][0]
    assert reopened['layout'] == record['layout']
    # Conversation updates edit the same teaching without resetting its board.
    changed = await client.post('/api/training/proposals', headers=headers, json={
        'unit_id': 'go2', 'capability_hash': draft['capability_hash'],
        'user_text': '保持动作顺序，修改行为名称', 'behaviors': [{
            'key': 'behavior', 'operation': 'update', 'expected_revision': 1,
            'teaching_id': record['teaching_id'], 'definition': draft['definition'], 'name': '见面回应'}]})
    assert changed.status_code == 201, changed.text
    after = changed.json()['behaviors'][0]['after']
    assert after['layout'] == record['layout']
    assert after['definition'] == record['definition']
    assert store.list_records('go2', space_id='main')[0]['revision'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('layout', [
    {'nodes': [{'id': 'fake', 'field': 'body_state', 'value': 'invented', 'x': 0, 'y': 0}]},
    {'nodes': [{'id': 'node', 'field': 'body_state', 'value': 'standing', 'x': 0, 'y': 0,
                'actor': 'admin'}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'action': 'Move'}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'inputSide': 'invented'}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'inputSide': 'right', 'outputSide': 'right'}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'inputSide': 'top', 'outputSide': 'top'}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'sourceAnchor': {'x': 0.4, 'y': 0.6}}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'targetAnchor': {'x': 0, 'y': 1.01}}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'sourceAnchor': {'x': -0.01, 'y': 0}}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'targetAnchor': {'x': 0, 'y': 0.7, 'actor': 'admin'}}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'sourceAnchor': {'x': '0', 'y': 0.7}}]},
    {'nodes': [], 'edges': [{'id': 'edge', 'targetAnchor': {'x': False, 'y': 0.7}}]},
    {'nodes': [{'id': 'node', 'field': 'body_state', 'value': 'standing', 'x': 100001, 'y': 0}]},
])
async def test_layout_cannot_declare_states_actions_or_authority(client, app, visual_api, layout):
    app.include_router(training_router)
    _, draft = visual_api
    headers = await login_admin(client)
    result = await client.post('/api/training/board/save', headers=headers, json={
        **draft, 'unit_id': 'go2', 'operation': 'create', 'expected_revision': 0,
        'save_id': 'invalid-layout', 'layout': layout})
    assert result.status_code == 422, result.text
    assert not store.list_records('go2', space_id='main')
    with store.partition_lock('go2', space_id='main') as partition:
        assert not partition['teaching_proposals']


@pytest.mark.parametrize('coordinate', [float('nan'), float('inf'), -float('inf')])
@pytest.mark.parametrize('role', ['sourceAnchor', 'targetAnchor'])
def test_layout_rejects_nonfinite_anchor_coordinates(coordinate, role):
    from pydantic import ValidationError
    from cloud.agents.common.training.models import BoardLayout

    with pytest.raises(ValidationError):
        BoardLayout.model_validate({'edges': [{'id': 'edge', role: {'x': 0, 'y': coordinate}}]})


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['ok', 'timeout', 'unselected_guard'])
async def test_triangle_executes_exact_saved_behavior_at_original_physical_gates(
        client, visual_api, device, entry, monkeypatch, outcome, connected_go2):
    from cloud.agents.go2 import graph
    from cloud.go2.router import ChatRequest, go2_chat
    from cloud.go2 import service as go2_service

    _, draft = visual_api
    from cloud.agents.common.training.board import save_visual
    import time
    saved = save_visual({'unit_id': 'go2', 'operation': 'create', 'save_id': 'triangle-save',
        'expected_revision': 0, **draft}, {'actor': 'admin', 'space_id': 'main',
        'session_id': 'saved-editor', 'expires_at': time.time() + 300})
    robot, _ = device
    monkeypatch.setattr(graph, 'go2', robot)
    monkeypatch.setattr('cloud.go2.router.go2', robot)
    monkeypatch.setattr(go2_service, 'prepare_user_goal',
                        _confirmed_handoff)
    model = ScriptedModel([AIMessage(content='动作组合已完成。')])
    monkeypatch.setattr(graph, 'get_text_llm', lambda: model)
    calls = []
    async def send(command, *args, **kwargs):
        calls.append(command)
        return {'result': 'timeout' if outcome == 'timeout' else 'ok',
                'confirmation_scope': 'completion', 'request_id': 'physical-' + command}
    robot.send_command.side_effect = send
    if outcome == 'unselected_guard':
        from copy import deepcopy
        guard = deepcopy(saved)
        guard['teaching_id'] = 'existing-owner-guard'
        guard['definition']['steps'] = guard['definition']['steps'][:1]
        guard['definition']['steps'][0]['conditions'] = [
            {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
        with store.partition_lock('go2', space_id='main', write=True) as data:
            data['records'][guard['teaching_id']] = guard
        monkeypatch.setattr(service, 'load_runtime', lambda *_args: True)
    async def internal(path, method, session, body=None):
        assert path == '/api/go2/chat' and method == 'POST'
        context = ExecutionContext(session['session_id'], session['actor'], True,
            expires_at=int(session['expires_at']), goal_revision=session['goal_revision'])
        return await go2_chat(ChatRequest(**body), context=context)
    monkeypatch.setattr(intents, '_internal_request', internal)
    headers = await login_admin(client)
    run_id = 'triangle-' + outcome
    payload = {'action': 'run_behavior', 'params': {
        'teaching_id': saved['teaching_id'], 'revision': saved['revision']}, 'request_id': run_id}
    response = await client.post('/api/commands/go2', json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()['result']
    assert result['result'] == ('timeout' if outcome == 'timeout' else 'ok'), result
    assert result['run_id'] == run_id
    expected_calls = ['Hello'] if outcome == 'timeout' else ['Hello', 'Dance1']
    assert calls == expected_calls
    # Unknown physical completion uses its receipt; successful runs may compose
    # a final reply, but neither path asks a model to plan these saved actions.
    assert len(model.inputs) == (0 if outcome == 'timeout' else 1)
    assert len(store.list_records('go2', space_id='main')) == (2 if outcome == 'unselected_guard' else 1)
    again = await client.post('/api/commands/go2', json=payload, headers=headers)
    assert again.status_code == 200 and calls == expected_calls
    assert not any(fields.get('fact_kind') == 'observation' for _, fields in entry)


async def _confirmed_handoff(_context):
    return {'result': 'ok'}


@pytest.mark.asyncio
async def test_lamp_triangle_uses_original_graph_mqtt_boundary_and_stable_tasks(
        client, visual_api, monkeypatch, tmp_path):
    from types import SimpleNamespace
    import time
    from threading import RLock
    from langchain_core.messages import HumanMessage
    from cloud.agents.lamp import graph
    from cloud.esp32 import service as lamp_service, physical_tasks
    from cloud.esp32.state import ESP32State
    from cloud.esp32.capability_chain_checks import card as lamp_card

    card = lamp_card()
    unit_id = card['unit_id']
    catalog = catalog_for(card)
    state = ESP32State()
    state.on_agent_msg(unit_id, 'state', {'ism': 'OFF', 'brightness': 100}, received_at=time.time())
    model = ScriptedModel([AIMessage(content='灯光组合已完成。')])
    agent = SimpleNamespace(_llm=model, _state=state, _conversation_lock=RLock(),
                            mark_user_command=lambda _unit: None)
    agent.run_user_loop = lambda message, uid, context, dispatch, **kwargs: graph.run_lamp_loop(
        agent, message, uid, context, dispatch, **kwargs)
    monkeypatch.setattr(lamp_service, 'get_agent', lambda: agent)
    monkeypatch.setattr(intents, '_configured_card', lambda uid: card if uid == unit_id else None)
    monkeypatch.setattr(service, '_targets', lambda *_args: {unit_id: card})
    monkeypatch.setattr(graph.cards, 'get_registry', lambda: SimpleNamespace(
        get_card=lambda _: card, get_all_cards=lambda: {unit_id: card}))
    monkeypatch.setattr(graph, 'decision_messages', lambda run, **_: [HumanMessage(content=run.goal)])
    monkeypatch.setattr(graph, 'get_profile', lambda: {'prompt': '灯', 'name': '灯', 'traits': {}})
    monkeypatch.setattr(graph, 'persona_reply_prompt', lambda *_a, **_k: 'reply')
    monkeypatch.setattr(physical_tasks, 'PHYSICAL_TASKS_DIR', tmp_path / 'physical')
    monkeypatch.setattr('cloud.go2.service.prepare_user_goal', _confirmed_handoff)
    monkeypatch.setattr(intents, 'publish_agent_event', lambda *_a, **_k: {})
    calls = []
    def dispatch(uid, action, params, session, *, source, task_id):
        calls.append((action, params, task_id))
        state.on_agent_msg(uid, 'state', {'ism': 'ON', 'brightness': 100, **params}, received_at=time.time())
        state.store_task_result(task_id, {'result': 'ok'})
        return task_id
    monkeypatch.setattr(intents, '_dispatch_mqtt_task', dispatch)
    on = next(edge for edge in catalog['transitions'] if edge['action'] == 'SET_STEADY'
              and edge['src'] == 'OFF' and edge['dst'] == 'ON')
    color = next(edge for edge in catalog['transitions'] if edge['action'] == 'SET_STEADY'
                 and edge['src'] == 'ON')
    draft = {
        'name': '灯光组合', 'capability_hash': catalog['hash'],
        'definition': {'origins': ['user_delegated'], 'steps': [
            {'transition_ids': [on['id']], 'defaults': {}},
            {'transition_ids': [color['id']], 'defaults': {'r': 10, 'g': 20, 'b': 30}}]}}
    from cloud.agents.common.training.board import save_visual
    saved = save_visual({'unit_id': unit_id, 'operation': 'create', 'save_id': 'lamp-save',
        'expected_revision': 0, **draft}, {'actor': 'admin', 'space_id': 'main',
        'session_id': 'lamp-editor', 'expires_at': time.time() + 300})
    payload = {'action': 'run_behavior', 'request_id': 'lamp-triangle', 'params': {
        'teaching_id': saved['teaching_id'], 'revision': saved['revision']}}
    headers = await login_admin(client)
    response = await client.post('/api/commands/' + unit_id, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()['result']
    assert result['result'] == 'ok', result
    assert [item[0] for item in calls] == ['SET_STEADY', 'SET_STEADY']
    assert len({item[2] for item in calls}) == 2
    assert len(model.inputs) == 1
    assert len(store.list_records(unit_id, space_id='main')) == 1
    again = await client.post('/api/commands/' + unit_id, json=payload, headers=headers)
    assert again.status_code == 200 and len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('defaults', [{'r': 0, 'g': 0, 'b': 0}, {'brightness': 0},
                                     {'r': 120}, {'r': 120, 'g': 30}])
async def test_visual_lamp_save_rejects_dark_or_partial_steady_defaults(client, app, lamp_training, defaults):
    app.include_router(training_router)
    headers = await login_admin(client)
    response = await client.post('/api/training/board/save',
                                 json={**lamp_training.request(defaults), 'save_id': 'invalid-lamp'}, headers=headers)
    assert response.status_code == 422, response.text
    assert store.list_records(lamp_training.card['unit_id'], space_id='main') == []
    assert service.snapshot(lamp_training.card['unit_id'], lamp_training.session)['proposals'] == []
