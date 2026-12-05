"""Authenticated behavior saves preserve one graph identity and version."""
from copy import deepcopy

import pytest

from cloud.api.tests.conftest import login_admin
from cloud.api.training import router as training_router
from cloud.agents.common.training import store
from cloud.agents.common.training.authoring import authored_definition
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401


@pytest.mark.asyncio
async def test_whole_graph_save_read_update_and_retry(client, app, behavior_graph, api_env):
    app.include_router(training_router)
    _, catalog, definition, _ = behavior_graph
    body = {'unit_id': 'go2', 'operation': 'create', 'name': '人前互动',
            'save_id': 'api-graph-create', 'expected_revision': 0,
            'capability_hash': catalog['hash'], 'definition': definition}
    path = '/api/training/board/save'
    assert (await client.post(path, json=body)).status_code == 401
    headers = await login_admin(client)
    before = list(api_env[1].messages)
    response = await client.post(path, json=body, headers=headers)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['definition']['steps'] == []
    assert len(saved['definition']['graph']['transitions']) == 2
    assert len(store.list_records('go2', space_id='main')) == 1
    assert (await client.post(path, json=body, headers=headers)).json() == saved
    snapshot = (await client.get('/api/devices/go2/training')).json()
    assert len(snapshot['records']) == 1
    assert snapshot['records'][0]['teaching_id'] == saved['teaching_id']
    assert len(snapshot['records'][0]['transition_ids']) == 2
    updated_definition = authored_definition(saved['definition'])
    updated_definition['graph']['transitions'][1]['trigger']['where']['gesture'] = 'Open_Palm'
    update = {**body, 'operation': 'update', 'save_id': 'api-graph-update',
              'teaching_id': saved['teaching_id'], 'expected_revision': 1,
              'definition': updated_definition}
    response = await client.post(path, json=update, headers=headers)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated['teaching_id'] == saved['teaching_id'] and updated['revision'] == 2
    assert updated['history'][0]['definition']['graph'] == saved['definition']['graph']
    assert len(store.list_records('go2', space_id='main')) == 1
    stale = await client.post(path, json={**update, 'save_id': 'api-graph-stale'}, headers=headers)
    assert stale.status_code == 409
    assert api_env[1].messages == before
