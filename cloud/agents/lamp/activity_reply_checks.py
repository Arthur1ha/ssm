"""New activity decisions use their final text without a second reply model."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from cloud.agents.lamp.workflows.reactive import run_reactive_event


@pytest.fixture
def activity_reply(monkeypatch, tmp_path):
    # Import consumers before replacing the source getter so lazy imports do
    # not retain a function closing over this fixture after teardown.
    from cloud.api import activity as activity_api
    from cloud.peers import social

    for key in ('SSM_TRAINING_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR'):
        monkeypatch.setenv(key, str(tmp_path / key))
    activity_id = 'act_request'
    activity = {'activity_id': activity_id, 'status': 'active', 'devices': {
        'esp32_desk_led': {'status': 'joined', 'owner': activity_id}}}
    state = SimpleNamespace(activity=activity, published=[], calls=0, dispatched=[])
    profile = {'agent_id': 'esp32_desk_led', 'name': '灯', 'prompt': '直接接话。',
               'traits': {'social_initiative': 70, 'adjustment_sensitivity': 50}}
    monkeypatch.setattr('cloud.agents.lamp.personality.profile.get_profile', lambda: profile)
    monkeypatch.setattr('cloud.personality.names.agent_names', lambda: {})
    monkeypatch.setattr('cloud.space.context.get_space_context', lambda *_args, **_kwargs: {
        'peers': [], 'recent_discoveries': [], 'activity': state.activity})
    activity_store = SimpleNamespace(current=lambda: state.activity)
    monkeypatch.setattr('cloud.space.activity.get_activity_store', lambda: activity_store)
    monkeypatch.setattr(activity_api, 'get_activity_store', lambda: activity_store)
    monkeypatch.setattr(social, 'get_activity_store', lambda: activity_store)
    agent = SimpleNamespace(_state=None, _autonomy_epoch=1, _belief_summary='',
        _belief_history=[], _beliefs_since_summary=0, _peer_game_id=None,
        _should_act=lambda: True, _device_online=lambda: True,
        _find_led_unit=lambda: 'esp32_desk_led')
    state.agent = agent

    def run(response, *, after_model=lambda: None, opportunity_kind='activity_request',
            run_id=None, checkpointer=None):
        class Model:
            def bind_tools(self, *_args, **_kwargs):
                return self

            def invoke(self, _messages):
                state.calls += 1
                after_model()
                return response

        return run_reactive_event(agent, {
            'lighting_eligible': False,
            'game_readiness': {'go2': {'ready': False, 'reason': 'lamp_result_unconfirmed'}},
            'social_opportunity': {'kind': opportunity_kind, 'activity_id': activity_id,
                                   'event_ids': ['activity_request:' + activity_id]}},
            model=Model(), checkpointer=checkpointer or InMemorySaver(), run_id=run_id,
            publish=lambda kind, **facts: state.published.append((kind, facts)))

    state.run = run
    return state


def test_busy_lamp_activity_final_text_reaches_existing_space_reply(activity_reply):
    h = activity_reply
    answer = '先等上一条灯光指令确认，再玩。'
    result = h.run(AIMessage(content=answer))
    assert result['reply'] == answer
    assert h.calls == 1
    assert h.published == [('agent_reply', {
        'agent_id': 'esp32_desk_led', 'scope': 'space', 'space_id': 'main',
        'source': 'autonomous', 'status': 'ok', 'run_id': result['run_id'], 'text': answer,
        'emotion': 'neutral'})]


def test_reactive_activity_keeps_game_choices_without_execution_manual_when_dog_is_remote(activity_reply, monkeypatch):
    import json
    from cloud.agents.lamp.workflows.reactive import _prompt

    h = activity_reply
    h.activity['devices']['go2'] = {'status': 'joined'}
    monkeypatch.setattr('cloud.space.context.get_space_context', lambda *_a, **_kw: {
        'activity': h.activity, 'peers': [{'unit_id': 'go2', 'online': True}]})
    monkeypatch.setattr('cloud.peers.games.base.game_invitation_block_reason',
                        lambda *_: 'go2_remote_control')
    messages = _prompt(h.agent, {'sense': {'social_opportunity': {'kind': 'activity_request'}}})
    data = json.loads(next(message.content.split('\n', 1)[1]
                           for message in messages if message.name == 'context'))
    delivery = next(game for game in data['games'] if game['game_id'] == 'push_delivery')
    assert delivery['description'] and delivery['reason'] == 'go2_remote_control'
    assert 'rules' not in delivery and 'strategy' not in delivery
    assert delivery['ready'] is False
    assert 'life_state=explore 本身不表示正在移动' in messages[0].content


def test_same_autonomous_event_replays_saved_reply_without_model_or_publication(activity_reply):
    h = activity_reply
    saver = InMemorySaver()
    first = h.run(AIMessage(content='先等等。'), run_id='same-activity-event', checkpointer=saver)
    second = h.run(AIMessage(content='不得生成第二句。'), run_id='same-activity-event', checkpointer=saver)
    assert first['reply'] == second['reply'] == '先等等。'
    assert second['replayed'] is True
    assert h.calls == len(h.published) == 1


def test_failed_autonomous_generation_does_not_run_again_on_event_replay(activity_reply):
    h = activity_reply
    saver = InMemorySaver()
    def fail():
        raise RuntimeError('model unavailable')
    first = h.run(AIMessage(content=''), after_model=fail,
                  run_id='failed-activity-event', checkpointer=saver)
    second = h.run(AIMessage(content='不得重试生成。'),
                   run_id='failed-activity-event', checkpointer=saver)
    assert first['status'] == second['status'] == 'error'
    assert second['replayed'] is True
    assert h.calls == 1 and h.published == []


@pytest.mark.parametrize('emotion,expected', [('curious', 'curious'), (None, 'neutral'),
                                             ({'name': 'happy'}, 'neutral'), ('invented', 'neutral')])
def test_activity_reply_emotion_uses_same_model_call_and_never_rejects_text(activity_reply, emotion, expected):
    import json

    h = activity_reply
    answer = '我想先观察一下。'
    result = h.run(AIMessage(content=json.dumps({'text': answer, 'emotion': emotion})))
    assert result['reply'] == answer and result['status'] == 'ok'
    assert result['steps'] == [] and h.calls == 1
    assert len(h.published) == 1
    assert h.published[0][1]['emotion'] == expected


def test_explicit_peer_message_does_not_add_another_activity_reply(activity_reply):
    h = activity_reply

    def dispatch(*args, **_kwargs):
        h.dispatched.append(args)
        h.agent._last_reactive_tool_result = {'result': 'accepted', 'message_id': 'sent'}
        return True

    h.agent._dispatch_tool = dispatch
    result = h.run(AIMessage(content='', tool_calls=[{
        'name': 'send_message', 'id': 'send_once',
        'args': {'target': 'go2', 'content': '等我上一条灯光指令确认，再玩。'}}]))
    assert len(h.dispatched) == 1 and result['steps'][0]['tool'] == 'send_message'
    assert h.calls == 1
    assert h.published == []


@pytest.mark.parametrize('change', ['activity', 'epoch', 'mode', 'online'])
def test_old_or_invalidated_activity_decision_cannot_publish(activity_reply, change):
    h = activity_reply

    def changed():
        if change == 'activity':
            h.activity = {**h.activity, 'activity_id': 'act_new'}
        elif change == 'epoch':
            h.agent._autonomy_epoch += 1
        elif change == 'mode':
            h.agent._should_act = lambda: False
        else:
            h.agent._device_online = lambda: False

    h.run(AIMessage(content='先等等。'), after_model=changed)
    assert h.published == []
    assert h.calls == 1


def test_regular_sensor_decision_keeps_its_existing_silence(activity_reply):
    h = activity_reply
    h.run(AIMessage(content='目前不用调灯。'), opportunity_kind='idle')
    assert h.published == []
    assert h.calls == 1


def test_activity_reply_emotion_does_not_start_a_behavior(activity_reply, monkeypatch):
    from cloud.agents.common.training import tools
    h = activity_reply
    async def forbidden(*_args, **_kwargs):
        pytest.fail('reply emotion cannot dispatch a saved behavior')
    monkeypatch.setattr(tools, 'prepare_training_application', forbidden)
    result = h.run(AIMessage(content='{"text":"听你这么说真开心。","emotion":"happy"}'))
    assert result['status'] == 'ok' and result['emotion'] == 'happy'
    assert result.get('steps', []) == [] and h.calls == 1
    assert h.published[0][1]['emotion'] == 'happy'


@pytest.mark.parametrize('change', ['activity', 'epoch', 'mode', 'online'])
def test_activity_reply_is_suppressed_after_context_changes(activity_reply, monkeypatch, change):
    h = activity_reply
    def changed():
        if change == 'activity':
            h.activity = {**h.activity, 'activity_id': 'new_activity'}
        elif change == 'epoch':
            h.agent._autonomy_epoch += 1
        elif change == 'mode':
            h.agent._should_act = lambda: False
        else:
            h.agent._device_online = lambda: False
    h.run(AIMessage(content='{"text":"我很开心。","emotion":"happy"}'), after_model=changed)
    assert not any(kind == 'agent_reply' for kind, _fields in h.published)
