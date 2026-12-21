"""A role keeps durable preferences when the task and model entry change."""

from copy import deepcopy
import json
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from cloud.agents.common.runner import GraphRun
from cloud.space.execution import ExecutionContext, use_context


PROFILES = {
    'go2': {'agent_id': 'go2', 'name': '狗', 'prompt': '温柔好奇', 'revision': 3,
            'traits': {'curiosity': 70, 'extraversion': 80, 'boldness': 50}},
    'lamp': {'agent_id': 'esp32_desk_led', 'name': '灯', 'prompt': '温柔有主见', 'revision': 4,
             'traits': {'social_initiative': 60, 'adjustment_sensitivity': 40}},
    'steward': {'agent_id': 'cloud_orchestrator', 'name': '管家', 'prompt': '沉稳耐心',
                'revision': 5, 'traits': {'warmth': 60, 'clarification_tendency': 50}},
}
for role, saved in PROFILES.items():
    direction = 'coordination' if role == 'steward' else 'cooperation'
    saved.update(motivations={direction: 'high'},
                 motivation_specs={direction: {'label': '同伴配合', 'description': '在可选方案中重视配合。'}},
                 autonomy_preferences={'sharing': 'reserved', 'interruption': 'quiet'})


def core_context(messages):
    for message in messages:
        if not isinstance(message, HumanMessage) or not isinstance(message.content, str):
            continue
        text = message.content.split('\n', 1)[1] if message.name else message.content
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and 'agent_context' in data:
            return data['agent_context']
    raise AssertionError('Role model request omitted its common context')


@pytest.fixture
def contexts(tmp_path, monkeypatch):
    from cloud.agents.common.memory import remember
    from cloud.agents.go2 import prompts as go2
    from cloud.agents.lamp import prompts as lamp
    from cloud.agents.steward import prompts as steward
    from cloud.agents.go2.memory import recall

    monkeypatch.setenv('SSM_MEMORY_DIR', str(tmp_path / 'long-term'))
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    space = {'peers': [], 'activity': None, 'environment': [],
             'interaction_history': {'kind': 'history', 'events': []}}
    for role, module in [('go2', go2), ('lamp', lamp), ('steward', steward)]:
        monkeypatch.setattr(module, 'get_profile', lambda role=role: deepcopy(PROFILES[role]))
        if module is not steward:
            monkeypatch.setattr(module, 'agent_names', lambda: {})
        monkeypatch.setattr('cloud.agents.' + role + '.personality.profile.get_profile',
                            lambda role=role: deepcopy(PROFILES[role]))
        remember(role, key='quiet', kind='preference', content='用户喜欢安静陪伴，少主动打扰',
                 source={'run_id': 'teach-' + role, 'user_text': '请记住，我喜欢安静陪伴'})
        remember(role, key='relation_lamp', kind='preference', topic='relationship',
                 subject={'type': 'agent', 'id': 'esp32_desk_led'}, content='邀请灯前先问是否愿意参加。',
                 source={'run_id': 'relation-' + role, 'user_text': '记住，邀请灯前先问它是否愿意参加'})
        remember(role, key='reading_zone', kind='fact', topic='environment',
                 subject={'type': 'area', 'id': 'reading'}, content='窗边是阅读区。',
                 source={'run_id': 'environment-' + role, 'user_text': '请记住窗边是阅读区'})
    monkeypatch.setattr(go2, 'prompt_space_context', lambda: deepcopy(space))
    monkeypatch.setattr(go2.go2, 'state_snapshot', lambda: {'body_state': 'standing'})
    monkeypatch.setattr(go2, 'decision_context', lambda *a, **k: {})
    monkeypatch.setattr(lamp, 'get_space_context', lambda *a, **k: deepcopy(space))
    monkeypatch.setattr(lamp, 'decision_context', lambda *a, **k: {})
    monkeypatch.setattr('cloud.space.context.get_space_context', lambda *a, **k: deepcopy(space))
    monkeypatch.setattr('cloud.agents.common.training.context.decision_context', lambda *a, **k: {})
    monkeypatch.setattr(steward, 'get_space_context', lambda *a, **k: deepcopy(space))
    monkeypatch.setattr(steward, 'emit_agent_event', lambda *a, **k: None)
    monkeypatch.setattr(recall, 'recall_memory', lambda *a, **k: SimpleNamespace(
        fragments=(), sources=(), text=''))
    monkeypatch.setattr('cloud.agents.lamp.memory.episode.recent', lambda *a, **k: [])
    agent = SimpleNamespace(_state=SimpleNamespace(actuator_snapshot=lambda: {}),
                            _belief_history=[], _belief_summary='',
                            _find_led_unit=lambda: 'esp32_desk_led')
    return go2, lamp, steward, agent, space


@pytest.mark.parametrize('role', ['go2', 'lamp', 'steward'])
def test_durable_preference_and_identity_survive_new_session_and_unrelated_goal(contexts, role):
    go2, lamp, steward, agent, _ = contexts
    snapshots = []
    for session, goal, actor, persist in [
            ('owner', '刚才说过什么', 'admin', True),
            ('later', '今天周几', 'visitor', False)]:
        trusted = ExecutionContext(session, actor, persist)
        run = GraphRun('run-' + session, session, goal, time.time() + 30)
        if role == 'go2':
            messages = go2.build_messages(run, execution_context=trusted)
        elif role == 'lamp':
            messages = lamp.decision_messages(run, agent=agent, unit_id='esp32_desk_led',
                                               execution_context=trusted)
        else:
            messages = steward.build_messages(run, execution_context=trusted)
        snapshots.append(core_context(messages))
    assert snapshots[0]['identity'] == snapshots[1]['identity'] == PROFILES[role]
    assert snapshots[0]['long_term'] == snapshots[1]['long_term']
    assert snapshots[1]['long_term']['entries'][0]['content'] == '用户喜欢安静陪伴，少主动打扰'
    assert snapshots[1]['relationships']['entries'][0]['key'] == 'relation_lamp'
    assert snapshots[1]['environment']['known'][0]['key'] == 'reading_zone'
    assert snapshots[0]['relationships'] == snapshots[1]['relationships']
    assert snapshots[0]['environment'] == snapshots[1]['environment']


@pytest.mark.parametrize('role', ['go2', 'lamp'])
async def test_response_choice_receives_same_long_term_identity_as_chat(contexts, role):
    go2, lamp, _, agent, space = contexts
    from cloud.agents.go2.workflows import free_explore
    from cloud.agents.lamp.workflows import reactive

    trusted = ExecutionContext('activity', 'visitor', False, origin_kind='agent_autonomous')
    chat_run = GraphRun('chat', 'chat-session', '你好', time.time() + 30)
    chat = (go2.build_messages(chat_run, execution_context=trusted) if role == 'go2' else
            lamp.decision_messages(chat_run, agent=agent, unit_id='esp32_desk_led', execution_context=trusted))
    seen = []

    class Model:
        def with_structured_output(self, *args, **kwargs): return self
        def invoke(self, messages):
            core = core_context(messages)
            seen.append(core)
            assert core['long_term']['entries'][0]['content'].startswith('用户喜欢安静')
            return {'choice': 'skip', 'teaching_id': None, 'reason': '', 'evidence_refs': []}
        async def ainvoke(self, messages): return self.invoke(messages)

    policy = {'name': '打招呼', 'definition': {'mode': 'agent', 'instructions': '结合性格决定是否回应'}}
    with use_context(trusted):
        args = (policy, [{'teaching_id': 'wave'}], {'id': 'peer.message'}, space, {})
        decision = (await free_explore.select_response(*args, model=Model()) if role == 'go2' else
                    reactive.select_response(*args, model=Model(), agent=agent))
    assert decision['choice'] == 'skip'
    assert len(seen) == 1
    baseline = core_context(chat)
    assert seen[0]['identity'] == baseline['identity']
    assert seen[0]['long_term'] == baseline['long_term']


async def test_activity_arbitration_receives_durable_preference_without_changing_authority(contexts):
    from cloud.agents.go2.workflows.free_explore import build_motivation_graph

    _, _, _, _, space = contexts
    seen = []

    class Model:
        def with_structured_output(self, *args, **kwargs): return self
        async def ainvoke(self, messages):
            seen.append(core_context(messages))
            return {'action': 'wait', 'reason': '尊重用户安静陪伴的偏好'}

    graph = build_motivation_graph(profile_loader=lambda: deepcopy(PROFILES['go2']),
                                    model=Model(), checkpointer=InMemorySaver())
    trusted = ExecutionContext('activity', 'visitor', False, origin_kind='agent_autonomous')
    with use_context(trusted):
        result = await graph.ainvoke({'connected': True, 'pending_event': {
            'kind': 'activity_started', 'activity_id': 'act-1'},
            'activity_request': {'activity_id': 'act-1', 'content': '自由活动'},
            'space_summary': json.dumps(space)}, {'configurable': {'thread_id': 'activity-core'}})
    assert result['next_action'] == 'wait'
    assert seen[0]['identity'] == PROFILES['go2']
    assert seen[0]['long_term']['entries'][0]['key'] == 'quiet'
    assert trusted.actor == 'visitor' and trusted.persist is False


def test_reactive_lamp_uses_its_same_identity_and_preferences(contexts):
    from cloud.agents.lamp.workflows.reactive import _prompt

    _, lamp, _, agent, _ = contexts
    run = GraphRun('chat-lamp', 'session', '你好', time.time() + 30)
    baseline = core_context(lamp.decision_messages(run, agent=agent, unit_id='esp32_desk_led'))
    agent._belief_history = [{'ts': 100, 'context': '环境变暗', 'actions': ['set_led_steady']}]
    agent._belief_summary = '先前曾因环境变暗调光'
    state = {'sense': {'light_level': 'DARK'}, 'steps': []}
    reactive = core_context(_prompt(agent, state))
    assert reactive['identity'] == baseline['identity']
    assert reactive['long_term'] == baseline['long_term']
    assert reactive['history']['summary'] == agent._belief_summary
    assert reactive['history']['observations'] == agent._belief_history


async def test_social_choice_receives_the_same_persistent_personality_and_preference(contexts):
    from cloud.agents.go2.workflows.social import build_social_graph

    go2, _, _, _, space = contexts
    seen = []

    class Model:
        def with_structured_output(self, *args, **kwargs): return self
        async def ainvoke(self, messages):
            seen.append(core_context(messages))
            return {'decision': 'skip'}

    async def send(*args, **kwargs):
        pytest.fail('A skipped social opportunity must not send a message')

    graph = build_social_graph(Model(), profile_loader=lambda: deepcopy(PROFILES['go2']),
                               can_send=lambda *args: True, send_message=send)
    result = await graph.ainvoke({'run_id': 'social-core', 'activity_id': 'act-1',
        'active': True, 'connected': True, 'peers': [{'unit_id': 'esp32_desk_led'}],
        'opportunity': {'kind': 'idle'}, 'space_summary': json.dumps(space)})
    chat = core_context(go2.build_messages(GraphRun('chat', 'chat', '你好', time.time() + 30)))
    assert result['status'] == 'skipped'
    assert seen[0]['identity'] == chat['identity']
    assert seen[0]['long_term'] == chat['long_term']


@pytest.mark.parametrize('role', ['go2', 'lamp'])
def test_game_stage_keeps_common_identity_and_memory_while_restricting_tools(contexts, role):
    from cloud.peers.games.role_graph import RoleTask
    from cloud.agents.go2.workflows.free_explore import EventDecision

    go2, lamp, _, agent, _ = contexts
    run = GraphRun('game-core', 'peer_game', '判断是否参与', time.time() + 30)
    messages = (go2.build_messages(run) if role == 'go2' else
                lamp.decision_messages(run, agent=agent, unit_id='esp32_desk_led'))
    baseline = core_context(messages)
    task = RoleTask(instructions='这是本次游戏的邀请阶段', task_context=lambda: {
        'invitation': '来玩一局吗？'}, decision_schema=EventDecision)
    result = task.messages(messages, run)
    assert core_context(result)['identity'] == baseline['identity']
    assert core_context(result)['long_term'] == baseline['long_term']
    assert set(task.declarations({'remember_fact': object()})) == {'submit_game_decision'}
