"""Identity branches remain intact when repairing a duplicate ending marker."""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import role_messages
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.tests.test_training_conversation import Model, call
from cloud.agents.common.training import service, store, tools
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401


async def test_identity_condition_edit_can_repair_duplicate_completion(behavior_graph, tmp_path, monkeypatch):
    _, catalog, _, session = behavior_graph
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    goal = '主人再表演；陌生人保持距离并坐下'
    session['training_source'] = service.UserText(session['session_id'], goal)
    def step(action):
        return {'transition_ids': [next(edge['id'] for edge in catalog['transitions']
            if edge['action'] == action and edge['src'] == 'standing')]}
    pending = service.propose({'unit_id': 'go2', 'capability_hash': catalog['hash'],
        'behaviors': [{'key': 'performance', 'operation': 'create', 'name': '表演', 'definition': {
            'origins': ['user_delegated', 'agent_autonomous'],
            'steps': [step(action) for action in ('Stretch', 'Dance1', 'Content', 'Sit')]}}]}, session)
    performance, = service.confirm(pending['proposal_id'], 0, session)['behaviors']
    person = {'event_id': 'vision.person_presence', 'where': {'detected': True}}
    owner = {'event_id': 'vision.owner_recognized', 'where': {'recognized': True}}
    stranger = {'event_id': 'vision.stranger_recognized', 'where': {'recognized': True}}
    edit = {'expected_revision': 0, 'name': '看到人就表演',
        'behavior': {'expected_revision': 0, 'name': '看到人就表演', 'definition': {
            'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
                'entry': 'standing', 'nodes': [{'id': value, 'field': 'body_state', 'value': value}
                    for value in ('standing', 'sitting')], 'transitions': [{
                        'id': 'perform', 'source': 'standing', 'target': 'sitting', 'trigger': person,
                        'behavior': {'teaching_id': performance['teaching_id'], 'completion': 'finish'}}]}}},
        'entries': [{'expected_revision': 0, 'name': '看到人就表演',
            'entry_node': 'standing', 'trigger': person}]}
    pending = service.propose({'unit_id': 'go2', 'capability_hash': catalog['hash'], 'boards': [edit]}, session)
    saved = service.confirm(pending['proposal_id'], 0, session)
    board, root, policy = saved['boards'][0], saved['behaviors'][0], saved['policies'][0]
    edit.update(board_id=board['board_id'], expected_revision=1)
    edit['behavior'].update(teaching_id=root['teaching_id'], expected_revision=1)
    graph = edit['behavior']['definition']['graph']
    graph['transitions'][0]['trigger'] = owner
    graph['transitions'].append({'id': 'sit', 'source': 'standing', 'target': 'sitting',
        'trigger': stranger, 'steps': [step('Sit')], 'completion': 'finish'})
    edit['entries'][0].update(policy_id=policy['policy_id'], expected_revision=1, trigger=owner)
    edit['entries'].append({'expected_revision': 0, 'name': '陌生人坐下',
        'entry_node': 'standing', 'trigger': stranger})
    repaired = {'unit_id': 'go2', 'boards': [edit]}
    malformed = deepcopy(repaired)
    malformed['boards'][0]['behavior']['definition']['graph']['transitions'][0]['completion'] = 'finish'
    before = store.list_records('go2', space_id='main')
    model = Model([call('propose_training', 'malformed', **malformed),
                   call('propose_training', 'repair', **repaired)])
    requests = []
    async def api(path, payload, context, *, method):
        requests.append(method)
        return service.snapshot('go2', session) if method == 'GET' else service.propose(payload, session)
    async def execute(name, args, identifier):
        return {'result': 'ok', 'result_kind': 'training_proposal', **await tools.propose_training(
            args, {'proposal_attempts': current.steps[:-1]}, api)}
    current = GraphRun('identity-repair', session['session_id'], goal, time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=model, tool_schemas={'propose_training': tools.ProposeTraining},
        build_messages=lambda run: role_messages('保留用户的身份分支', run.goal), execute=execute,
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and requests == ['GET', 'POST']
    attempt = current.steps[0]
    assert attempt['result']['dispatched'] is False
    assert attempt['params'] == malformed
    proposal = service.get_proposal(current.steps[1]['result']['proposal_id'], session)
    assert proposal['confirmation_allowed']
    edges = proposal['behaviors'][0]['after']['definition']['graph']['transitions']
    assert [edge['trigger'] for edge in edges] == [owner, stranger]
    assert edges[0]['behavior'] == {'teaching_id': performance['teaching_id'], 'completion': 'finish'}
    assert edges[1]['steps'][0]['transition_ids'] == step('Sit')['transition_ids']
    assert store.list_records('go2', space_id='main') == before
    for change in ('event', 'where', 'reference', 'ending', 'action', 'revision'):
        wrong = deepcopy(repaired)
        edited = wrong['boards'][0]
        edges = edited['behavior']['definition']['graph']['transitions']
        if change == 'event':
            edges[0]['trigger'] = person
        elif change == 'where':
            edges[0]['trigger']['where']['recognized'] = False
        elif change == 'reference':
            edges[0]['behavior']['teaching_id'] = root['teaching_id']
        elif change == 'ending':
            edges[0]['behavior']['completion'] = 'return'
        elif change == 'action':
            edges[1]['steps'] = [step('Hello')]
        else:
            edited['expected_revision'] = 2
        with pytest.raises(ValueError, match='training_'):
            tools._preserve_event_request(wrong, [attempt], catalog)
