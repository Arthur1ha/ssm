"""Teach/continue/repair uses one conversation and never invents a saved rule."""
from copy import deepcopy
import json
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context import thread_id_for
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import role_messages
from cloud.agents.common.outcomes import outcome_summary
from cloud.agents.common.replies import finalize_reply
from cloud.agents.common.messages import reply_messages
from cloud.agents.common.runner import GraphRun, run_role_graph
from cloud.agents.common.training import service, store, tools
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401


class Model(JsonReplyModel):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.inputs = []

    def bind_tools(self, *_args, **_kwargs):
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        return next(self.responses)


def call(tool_name, identifier, **args):
    return AIMessage(content='', tool_calls=[{'name': tool_name, 'id': identifier, 'args': args}])


@pytest.mark.parametrize('agent_id', ['go2', 'esp32_desk_led', 'cloud_orchestrator'])
async def test_tool_closing_keeps_previous_goal_and_receipt_in_the_same_session(
        agent_id, tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    saver = FileCheckpointSaver(tmp_path / 'checkpoints')
    ledger = FileEffectLedger(tmp_path / 'effects')
    original = '看到人蹲下，你也坐下，看到人站起来，你也站起来'
    first = GraphRun('first', 'same-session', original, time.time() + 30, agent_id=agent_id)
    await run_role_graph(first, model=Model([AIMessage(content='起坐教导还没有设置成功。')]),
        tool_schemas={}, build_messages=lambda run: role_messages('以当前角色回应', run.goal),
        execute=lambda *a: pytest.fail('unexpected execution'), checkpointer=saver, effect_ledger=ledger)

    class Arguments(BaseModel):
        unit_id: str

    receipt = {'result': 'ok', 'result_kind': 'query', 'connected': True, 'final': True}
    async def execute(name, args, identifier):
        assert name == 'read_status'
        return receipt

    async def request(session):
        planner = Model([call('read_status', 'query', unit_id='go2')])
        speaker = Model([AIMessage(content='起坐草案已整理好，请核对卡片后确认。')])
        current = GraphRun('follow-' + session, session, '记住呀', time.time() + 30, agent_id=agent_id)
        await run_role_graph(current, model=planner, tool_schemas={'read_status': Arguments},
            effectful=lambda _: False,
            build_messages=lambda run: role_messages('以当前角色回应', run.goal), execute=execute,
            finalize=lambda run: finalize_reply(run, model=speaker, instructions='仅根据真实结果回应'),
            checkpointer=saver, effect_ledger=ledger)
        return current, planner, speaker

    current, planner, speaker = await request('same-session')
    for messages in (planner.inputs[0], speaker.inputs[0]):
        contents = [message.content for message in messages]
        assert original in contents and '起坐教导还没有设置成功。' in contents
        assert contents.count('记住呀') == 1
    assert isinstance(speaker.inputs[0][-1], ToolMessage)
    assert json.loads(speaker.inputs[0][-1].content)['connected'] is True
    assert current.reply_source == 'persona_model'
    head = saver.get_tuple({'configurable': {'thread_id': thread_id_for(agent_id, 'same-session')}})
    assert head.checkpoint['channel_values']['messages'][-1].content == current.response
    _, _, isolated = await request('other-session')
    assert original not in [message.content for message in isolated.inputs[0]]


async def test_misnested_graph_origins_are_repaired_before_one_real_proposal(
        behavior_graph, tmp_path, monkeypatch):
    _, catalog, definition, session = behavior_graph
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    original = '看到人蹲下，你也坐下，看到人站起来，你也站起来'
    session['training_source'] = service.UserText(session['session_id'], original)
    definition.pop('reusable', None)
    definition['graph']['nodes'] = definition['graph']['nodes'][:2]
    definition['graph']['terminals'] = []
    definition['graph']['transitions'][0]['trigger'] = {
        'event_id': 'vision.body_posture', 'where': {'posture': 'crouching'}}
    definition['graph']['transitions'][1].update(target='start', trigger={
        'event_id': 'vision.body_posture', 'where': {'posture': 'standing'}})
    malformed = deepcopy(definition)
    malformed['graph']['origins'] = malformed.pop('origins')
    def arguments(value):
        return {'unit_id': 'go2', 'behaviors': [{'key': 'sit-rise', 'operation': 'create',
            'expected_revision': 0, 'name': '跟人起坐', 'definition': value}], 'policies': []}
    model = Model([
        call('list_training', 'query', unit_id='go2'),
        AIMessage(content='', tool_calls=[
            {'name': 'propose_training', 'id': 'bad', 'args': arguments(malformed)},
            {'name': 'propose_training', 'id': 'discarded', 'args': arguments(definition)}]),
        call('propose_training', 'repaired', **arguments(definition)),
    ])
    requests, executions = [], []
    async def api(path, payload, context, *, method):
        requests.append(method)
        if method == 'GET':
            return service.snapshot('go2', session)
        return service.propose(payload, session)

    async def execute(name, args, identifier):
        executions.append((name, identifier))
        if name == 'list_training':
            return {'result': 'ok', 'result_kind': 'query', **await tools.list_training(args, {}, api)}
        attempts = current.steps[:-1]
        return {'result': 'ok', 'result_kind': 'training_proposal', **await tools.propose_training(
            args, {'source_text': original, 'proposal_attempts': attempts}, api)}

    current = GraphRun('repair', session['session_id'], original, time.time() + 30, agent_id='go2')
    speaker = Model([AIMessage(content='跟人起坐的草案准备好了，确认卡片后保存。')])
    ledger = FileEffectLedger(tmp_path / 'effects')
    await run_role_graph(current, model=model, tool_schemas={
        'list_training': tools.ListTraining, 'propose_training': tools.ProposeTraining},
        effectful=lambda name: name != 'list_training',
        build_messages=lambda run: role_messages('保留完整用户目标', run.goal), execute=execute,
        finalize=lambda run: finalize_reply(run, model=speaker, instructions='只依据本次事实回复'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'), effect_ledger=ledger)
    assert executions == [('list_training', 'query'), ('propose_training', 'repaired')]
    assert requests.count('POST') == 1 and current.status == 'ok'
    feedback = json.loads(model.inputs[2][-1].content)
    assert feedback['dispatched'] is False and feedback['final'] is False
    assert {tuple(error['loc']) for error in feedback['validation_errors']} == {
        ('behaviors', 0, 'definition', 'graph', 'origins'),
        ('behaviors', 0, 'definition', 'origins')}
    assert all('input' not in error for error in feedback['validation_errors'])
    assert outcome_summary(current.steps)['unresolved_attempts'] == []
    assert ledger.read('go2', thread_id_for('go2', session['session_id']), 'repair', 'bad') is None
    assert store.list_records('go2', space_id='main') == []  # A proposal is not a confirmed save.
    proposal, = service.snapshot('go2', session)['proposals']
    assert proposal['behaviors'][0]['after']['definition']['reusable'] is True
    assert speaker.inputs == [] and current.reply_source == 'tool_receipt'
    closing_receipts = [json.loads(message.content) for message in reply_messages('本次真实结果', current)
                        if isinstance(message, ToolMessage)]
    assert closing_receipts[0]['catalog'] == current.steps[0]['result']['catalog']
    assert catalog['hash'] == proposal['capability_hash']


async def test_failed_teaching_cannot_become_saved_prose_from_an_old_query(tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    model = Model([call('list_training', 'query', unit_id='go2'),
                   call('propose_training', 'bad', unit_id='go2', behaviors='invalid'),
                   AIMessage(content='记住啦，皮皮灯变紫色我就跳舞。')])
    query = {'result': 'ok', 'result_kind': 'query', 'records': [
        {'name': '皮皮灯变紫色我就跳舞', 'saved': True}], 'proposals': []}
    executions = []
    async def execute(name, args, identifier):
        executions.append(name)
        return query
    current = GraphRun('failed-followup', 'session', '记住呀', time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=model,
        tool_schemas={'list_training': tools.ListTraining, 'propose_training': tools.ProposeTraining},
        effectful=lambda name: name != 'list_training',
        build_messages=lambda run: role_messages('只陈述真实结果', run.goal), execute=execute,
        finalize=lambda run: finalize_reply(run, model=None, instructions='只陈述真实结果'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert executions == ['list_training'] and len(model.inputs) == 3
    assert current.status == 'partial' and current.reply_source == 'runtime'
    assert '没有新增或修改教导' in current.response
    assert '记住啦' not in current.response and '紫色' not in current.response


async def test_new_board_reference_repair_keeps_the_new_behavior_and_null_policy_identity(
        behavior_graph, tmp_path, monkeypatch):
    _, catalog, _, session = behavior_graph
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    goal = '学会可复用的迎接行为：走到人旁边再打招呼；再建一块看到人就调用迎接的白板'
    session['training_source'] = service.UserText(session['session_id'], goal)
    steps = [{'transition_ids': [next(edge['id'] for edge in catalog['transitions']
        if edge['action'] == action and edge['src'] == 'standing')], 'defaults': params}
        for action, params in (('NAVIGATE', {'target_type': 'visual', 'target': '人', 'decision_reason': '走到人旁边迎接'}), ('Hello', {}))]
    original = {'unit_id': 'go2', 'behaviors': [{'key': 'welcome', 'operation': 'create',
        'name': '迎接', 'definition': {'steps': steps, 'origins': ['user_delegated', 'agent_autonomous']}}],
        'boards': [{'board_id': None, 'expected_revision': 0, 'name': '看到人迎接',
            'behavior': {'behavior_key': 'welcome', 'completion': 'finish'},
            'entries': [{'policy_id': None, 'expected_revision': 0, 'name': '看到人时迎接',
                'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}}}]}]}
    repaired = deepcopy(original)
    repaired['boards'][0]['behavior'] = {'expected_revision': 0, 'name': '看到人迎接',
        'definition': {'origins': ['user_delegated', 'agent_autonomous'], 'graph': {
            'entry': 'ready', 'nodes': [{'id': 'ready', 'field': 'body_state', 'value': 'standing'}],
            'transitions': [{'id': 'welcome', 'source': 'ready', 'target': 'ready',
                'behavior': {'behavior_key': 'welcome', 'completion': 'finish'}}]}}}
    repaired['boards'][0]['entries'][0]['entry_node'] = 'ready'
    model = Model([call('propose_training', 'bad-root', **original),
                   call('propose_training', 'fixed-root', **repaired)])
    requests = []
    async def api(path, payload, context, *, method):
        requests.append(method)
        return service.snapshot('go2', session) if method == 'GET' else service.propose(payload, session)
    async def execute(name, args, identifier):
        return {'result': 'ok', 'result_kind': 'training_proposal', **await tools.propose_training(
            args, {'proposal_attempts': current.steps[:-1]}, api)}
    current = GraphRun('board-repair', session['session_id'], goal, time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=model, tool_schemas={'propose_training': tools.ProposeTraining},
        build_messages=lambda run: role_messages('新白板须有独立主图', run.goal), execute=execute,
        finalize=lambda run: finalize_reply(run, model=None, instructions='依据真实回执'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and requests == ['GET', 'POST']
    assert current.steps[0]['result']['dispatched'] is False
    proposal, = service.snapshot('go2', session)['proposals']
    child = proposal['behaviors'][0]['after']
    board = proposal['boards'][0]['after']
    assert board['behavior_id'] != child['teaching_id']
    root = next(row['after'] for row in proposal['behaviors'] if row['after']['teaching_id'] == board['behavior_id'])
    assert root['definition']['graph']['transitions'][0]['behavior']['teaching_id'] == child['teaching_id']
    assert proposal['policies'][0]['after']['definition']['trigger'] == original['boards'][0]['entries'][0]['trigger']
    assert store.list_records('go2', space_id='main') == []

    # Null/missing identity equivalence must not allow replacing a real policy.
    original['boards'][0]['entries'][0]['policy_id'] = 'existing-policy'
    with pytest.raises(ValueError, match='training_board_bindings_changed_on_retry'):
        tools._preserve_event_request(tools.ProposeTraining.model_validate(repaired).model_dump(exclude_none=True),
            [{'tool': 'propose_training', 'params': original,
              'result': current.steps[0]['result']}], catalog)
    original['boards'][0]['entries'][0]['policy_id'] = None
    repaired['boards'][0]['entries'][0]['policy_id'] = 'existing-policy'
    repaired['boards'][0]['entries'][0]['expected_revision'] = 1
    with pytest.raises(ValueError, match='training_board_bindings_changed_on_retry'):
        tools._preserve_event_request(tools.ProposeTraining.model_validate(repaired).model_dump(exclude_none=True),
            [{'tool': 'propose_training', 'params': original,
              'result': current.steps[0]['result']}], catalog)


async def test_one_task_board_keeps_event_branches_and_allows_later_decision_edit(
        behavior_graph, tmp_path, monkeypatch):
    _, catalog, _, session = behavior_graph
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    goal = '以后可以模仿人，比如看到人蹲下你也坐下，人张掌你就挥手'
    session['training_source'] = service.UserText(session['session_id'], goal)
    graph = {'entry': 'standing', 'terminals': ['sitting'], 'nodes': [
        {'id': value, 'field': 'body_state', 'value': value} for value in ('standing', 'sitting')],
        'transitions': [], 'decisions': []}
    entries = []
    for action, event, where in (('Sit', 'vision.body_posture', {'posture': 'crouching'}),
                                 ('Hello', 'vision.hand_gesture', {'gesture': 'Open_Palm'})):
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == 'standing')
        trigger = {'event_id': event, 'where': where}
        graph['transitions'].append({'id': action, 'source': 'standing', 'target': edge['completion_state'],
            'trigger': trigger, 'completion': 'finish', 'steps': [{'transition_ids': [edge['id']]}]})
        graph['decisions'].append({'source': 'standing', 'trigger': trigger, 'mode': 'fixed'})
        entries.append({'expected_revision': 0, 'name': action, 'entry_node': 'standing', 'trigger': trigger})
    original = {'unit_id': 'go2', 'boards': [{'expected_revision': 0, 'name': '模仿人',
        'behavior': {'expected_revision': 0, 'name': '模仿人',
            'definition': {'graph': graph, 'origins': ['user_delegated']}}, 'entries': entries}]}
    repaired = deepcopy(original)
    for board in repaired['boards']:
        board['behavior']['definition']['origins'].append('agent_autonomous')
    model = Model([call('propose_training', 'bad-origin', **original),
                   call('propose_training', 'fixed-origin', **repaired)])
    requests = []
    async def api(path, payload, context, *, method):
        requests.append(method)
        return service.snapshot('go2', session) if method == 'GET' else service.propose(payload, session)
    async def execute(name, args, identifier):
        return {'result': 'ok', 'result_kind': 'training_proposal', **await tools.propose_training(
            args, {'proposal_attempts': current.steps[:-1]}, api)}
    current = GraphRun('origin-repair', session['session_id'], goal, time.time() + 30, agent_id='go2')
    await run_role_graph(current, model=model, tool_schemas={'propose_training': tools.ProposeTraining},
        build_messages=lambda run: role_messages('保留两种事件响应', run.goal), execute=execute,
        finalize=lambda run: finalize_reply(run, model=None, instructions='依据真实回执'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    assert current.status == 'ok' and requests == ['GET', 'POST']
    issues = current.steps[0]['result']['validation_errors']
    assert {tuple(issue['loc']) for issue in issues} == {
        ('boards', 0, 'behavior', 'definition', 'origins')}
    assert all('agent_autonomous' in issue['msg'] for issue in issues)
    proposal, = service.snapshot('go2', session)['proposals']
    assert len(proposal['boards']) == len(proposal['behaviors']) == 1
    assert len(proposal['policies']) == 2  # Internal event bindings share one task graph.
    assert {row['after']['definition']['trigger']['event_id'] for row in proposal['policies']} == {
        'vision.body_posture', 'vision.hand_gesture'}
    assert store.list_records('go2', space_id='main') == []
    saved = service.confirm(proposal['proposal_id'], 0, session)
    board, = saved['boards']
    root, = saved['behaviors']
    assert board['behavior_id'] == root['teaching_id']
    assert {edge['source'] for edge in root['definition']['graph']['transitions']} == {'standing'}
    assert {edge['target'] for edge in root['definition']['graph']['transitions']} == {'standing', 'sitting'}
    index = await tools.list_training({'unit_id': 'go2'}, {}, api)
    assert index['behaviors'] == [] and [row['board_id'] for row in index['boards']] == [board['board_id']]

    # Editing the decision for one event keeps the task board, its shared
    # state graph and the other event branch intact.
    edit = deepcopy(repaired)
    edit_board = edit['boards'][0]
    edit_board.update(board_id=board['board_id'], expected_revision=board['revision'])
    edit_board['behavior'].update(teaching_id=root['teaching_id'], expected_revision=root['revision'])
    decision = edit_board['behavior']['definition']['graph']['decisions'][1]
    decision.update(mode='agent', instructions='根据当前情境判断是否适合挥手，也可以不行动')
    for entry in edit_board['entries']:
        policy = next(row for row in saved['policies'] if row['definition']['trigger'] == entry['trigger'])
        entry.update(policy_id=policy['policy_id'], expected_revision=policy['revision'])
    session['training_source'] = service.UserText(session['session_id'], '模仿人的张掌分支改成由你判断是否适合挥手')
    changed = await tools.propose_training(edit, {}, api)
    updated = service.confirm(changed['proposal_id'], 0, session)
    assert [row['board_id'] for row in updated['boards']] == [board['board_id']]
    updated_root, = updated['behaviors']
    assert updated_root['teaching_id'] == root['teaching_id']
    assert updated_root['definition']['graph']['transitions'] == root['definition']['graph']['transitions']
    assert [row['mode'] for row in updated_root['definition']['graph']['decisions']] == ['fixed', 'agent']


@pytest.mark.parametrize('with_preference', [False, True])
async def test_greet_then_sit_policy_keeps_one_behavior_and_repairs_only_conflicting_mode(
        behavior_graph, tmp_path, monkeypatch, with_preference):
    _, catalog, _, session = behavior_graph
    monkeypatch.setattr('cloud.agents.common.runner.emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr('cloud.agents.common.replies.emit_agent_event', lambda *a, **k: None)
    goal = '以后看到人先打个招呼然后坐下' + ('，适合互动时才做' if with_preference else '')
    session['training_source'] = service.UserText(session['session_id'], goal)
    steps = [{'transition_ids': [next(edge['id'] for edge in catalog['transitions']
        if edge['action'] == action and edge['src'] == 'standing')]} for action in ('Hello', 'Sit')]
    original = {'unit_id': 'go2', 'behaviors': [{'key': 'greet-sit', 'operation': 'create',
        'name': '打招呼后坐下', 'effect_text': '先打招呼，完成后坐下，结束。',
        'definition': {'steps': steps, 'origins': ['user_delegated', 'agent_autonomous']}}],
        'policies': [{'operation': 'create', 'name': '看到人打招呼后坐下', 'definition': {
            'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}},
            'mode': 'fixed', 'candidates': [{'behavior_key': 'greet-sit',
                'situation': '适合互动时才做' if with_preference else ''}]}}]}
    repaired = deepcopy(original)
    if with_preference:
        repaired['policies'][0]['definition']['mode'] = 'agent'
    responses = [call('propose_training', 'initial', **original)]
    if with_preference:
        responses.append(call('propose_training', 'repair', **repaired))
    model = Model(responses)
    requests, executions = [], []
    async def api(path, payload, context, *, method):
        requests.append(method)
        if method == 'GET':
            return service.snapshot('go2', session)
        return service.propose(payload, session)
    async def execute(name, args, identifier):
        executions.append(identifier)
        return {'result': 'ok', 'result_kind': 'training_proposal', **await tools.propose_training(
            args, {'proposal_attempts': current.steps[:-1]}, api)}
    current = GraphRun('greet-sit', session['session_id'], goal, time.time() + 30, agent_id='go2')
    ledger = FileEffectLedger(tmp_path / 'effects')
    await run_role_graph(current, model=model, tool_schemas={'propose_training': tools.ProposeTraining},
        build_messages=lambda run: role_messages('保留用户要求的触发、顺序和选择偏好', run.goal),
        execute=execute, finalize=lambda run: finalize_reply(run, model=None, instructions='依据真实回执'),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'), effect_ledger=ledger)
    assert current.status == 'ok' and current.reply_source == 'tool_receipt'
    assert requests == ['GET', 'POST'] and len(executions) == 1
    assert outcome_summary(current.steps)['unresolved_attempts'] == []
    if with_preference:
        feedback = json.loads(model.inputs[1][-1].content)
        issue, = feedback['validation_errors']
        assert tuple(issue['loc']) == ('policies', 0, 'definition', 'mode')
        assert 'agent' in issue['msg'] and feedback['dispatched'] is False
        assert ledger.read('go2', thread_id_for('go2', session['session_id']), 'greet-sit', 'initial') is None
    proposal, = service.snapshot('go2', session)['proposals']
    behavior, = proposal['behaviors']
    response, = proposal['policies']
    assert behavior['after']['definition']['steps'] == tools.ProposeTraining.model_validate(
        repaired).behaviors[0].definition.model_dump()['steps']
    definition = response['after']['definition']
    assert definition['mode'] == ('agent' if with_preference else 'fixed')
    assert definition['trigger'] == original['policies'][0]['definition']['trigger']
    assert definition['candidates'][0]['situation'] == ('适合互动时才做' if with_preference else '')
    assert store.list_records('go2', space_id='main') == []
    saved = service.confirm(proposal['proposal_id'], 0, session)
    assert len(saved['behaviors']) == len(saved['policies']) == 1
