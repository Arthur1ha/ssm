"""Visual choices consume real observation-tool receipts and reject stale runs."""
import asyncio
from copy import deepcopy
import json
import time
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage
import pytest

from cloud.agents.go2.workflows.free_explore import select_response
from cloud.agents.go2.workflows import response_observation as observation
from cloud.space.execution import ExecutionContext, use_context


@pytest.fixture
def visual(monkeypatch, tmp_path):
    from cloud.go2 import connection
    from cloud.go2.tools import executor
    monkeypatch.setenv('SSM_USER_GOALS_DIR', str(tmp_path / 'goals'))
    monkeypatch.setattr('cloud.observability.emit_agent_event', lambda *a, **k: None)
    now = time.time()
    state = {'epoch': 'camera-epoch', 'body_state': 'standing', 'body_telemetry_fresh': True}
    robot = SimpleNamespace(is_connected=True, _conn=object(), _odom_session_id='camera-session',
                            state_snapshot=lambda: state)
    worker = SimpleNamespace(_enabled=True, _presence=True, _device_epoch='camera-epoch',
                             _generation=7, _observation_generation=0, _frame_ts=now)
    monkeypatch.setattr(connection, 'go2', robot)
    monkeypatch.setattr(observation, '_worker', lambda event: worker)
    goals = SimpleNamespace(is_current=lambda revision: revision == 1,
                            check=lambda revision: None if revision == 1 else
                            (_ for _ in ()).throw(ValueError('newer_user_goal')))
    monkeypatch.setattr(observation, 'get_goal_registry', lambda: goals)
    monkeypatch.setattr('cloud.space.user_goals.get_goal_registry', lambda: goals)
    context = ExecutionContext('observer-session', 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(now + 60), goal_revision=1,
        trigger_mode_epoch=7, training_graph_run_id='original-graph',
        training_ref='greeting', training_revision=3)
    event = {'id': 'vision.person_presence', 'event_id': 'person-event', 'ts': now,
             'values': {'detected': True}, 'deadline': now + 30, 'goal_revision': 1}
    policy = {'name': '问候', 'definition': {'mode': 'agent',
              'instructions': '根据人的忙闲和互动线索决定是否打招呼'}}
    candidates = [{'teaching_id': 'wave', 'name': '挥手', 'situation': '适合互动时回应'}]
    env = SimpleNamespace(robot=robot, worker=worker, context=context, event=event, policy=policy,
        candidates=candidates, state=state, calls=[], description='一个人面向机器狗抬起手掌。',
        result='ok', after_observe=None)

    async def execute(name, params, *, context, request_id):
        env.calls.append((name, params, context, request_id))
        assert name == 'go2_observe' and context is env.context
        result = {'result': env.result, 'message': env.description,
                  'observation': {'frame_id': 42, 'source_frame_id': 40, 'captured_at': now,
                                  'camera_session_id': 'camera-session', 'device_epoch': 'camera-epoch'}}
        if env.after_observe:
            env.after_observe(result)
        return result

    monkeypatch.setattr(executor, 'execute_tool', execute)
    return env


class Model:
    def __init__(self, *, after=None, answer=None):
        self.inputs = []
        self.after = after
        self.answer = answer

    def with_structured_output(self, schema, *, method):
        assert schema.__name__ == 'ResponseDecision' and method == 'function_calling'
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        if self.after:
            self.after()
        if self.answer is not None:
            return self.answer
        assert isinstance(messages[-2], AIMessage)
        receipt = json.loads(messages[-1].content)
        return ({'choice': 'skip', 'reason': '面向电脑，暂不打扰'} if '电脑' in receipt['message'] else
                {'choice': 'select', 'teaching_id': 'wave', 'reason': '看到抬手信号'})


async def choose(env, model):
    with use_context(env.context):
        return await select_response(env.policy, env.candidates, env.event, {}, env.state, model=model)


@pytest.mark.parametrize('description,expected', [
    ('人坐在电脑前，头朝向屏幕，双手在键盘附近。', 'skip'),
    ('一个人面向机器狗抬起手掌。', 'select'),
])
async def test_real_tool_observation_enters_choice_and_drives_select_or_skip(visual, description, expected):
    env = visual
    env.description = description
    model = Model()
    result = await choose(env, model)
    assert result['choice'] == expected
    assert len(env.calls) == len(model.inputs) == 1
    name, params, context, _ = env.calls[0]
    assert name == 'go2_observe' and context.persist is False
    assert '头部和身体朝向' in params['question'] and '单张画面不能证明' in params['question']
    assert '互动线索' in params['question']
    message = model.inputs[0][-1]
    assert isinstance(message, ToolMessage) and message.name == 'go2_observe'
    assert json.loads(message.content)['message'] == description
    receipt = result['observation_receipt']
    assert receipt['frame_id'] == 42 and receipt['event_id'] == env.event['event_id']
    assert receipt['goal_revision'] == 1 and receipt['training_graph_run_id'] == 'original-graph'
    assert receipt['training_ref'] == 'greeting' and receipt['training_revision'] == 3
    assert observation.response_observation_current(receipt, env.event, env.state)


@pytest.mark.parametrize('status', ['timeout', 'error', 'blocked'])
async def test_failed_observation_does_not_reach_choice_model(visual, status):
    visual.result = status
    model = Model()
    result = await choose(visual, model)
    assert result['choice'] == 'insufficient_information'
    assert not model.inputs and 'observation_receipt' not in result


@pytest.mark.parametrize('when', ['observation', 'choice'])
@pytest.mark.parametrize('change', ['connection', 'epoch', 'session', 'goal', 'appearance'])
async def test_changed_context_never_becomes_an_action_selection(visual, when, change):
    env = visual
    def alter(*_):
        if change == 'connection':
            env.robot._conn = object()
        elif change == 'epoch':
            env.state['epoch'] = 'replacement-epoch'
        elif change == 'session':
            env.robot._odom_session_id = 'replacement-camera'
        elif change == 'goal':
            env.event['goal_revision'] = 2
        else:
            env.worker._observation_generation += 1
    if when == 'observation':
        env.after_observe = alter
    model = Model(after=alter if when == 'choice' else None)
    result = await choose(env, model)
    assert result['choice'] == 'insufficient_information'
    assert 'observation_receipt' not in result
    assert len(model.inputs) == (1 if when == 'choice' else 0)


async def test_observation_timeout_uses_original_event_budget(visual, monkeypatch):
    from cloud.go2.tools import executor
    env = visual
    env.event['deadline'] = time.time() + .01
    async def slow(*a, **k):
        await asyncio.sleep(1)
        pytest.fail('timed-out observation was allowed to complete')
    monkeypatch.setattr(executor, 'execute_tool', slow)
    model = Model()
    result = await choose(env, model)
    assert result['choice'] == 'insufficient_information' and not model.inputs
    assert result['reason'] == 'response_observation_timeout'


async def test_model_cannot_supply_its_own_observation_receipt(visual):
    model = Model(answer={'choice': 'select', 'teaching_id': 'wave',
                          'observation_receipt': {'frame_id': 999, 'goal_revision': 2}})
    result = await choose(visual, model)
    assert result['choice'] == 'insufficient_information' and 'observation_receipt' not in result


@pytest.mark.parametrize('mode,event_id', [('fixed', 'vision.person_presence'), ('agent', 'device.state_changed')])
async def test_fixed_or_nonvisual_choices_do_not_capture_images(visual, mode, event_id):
    env = visual
    env.policy['definition']['mode'] = mode
    env.event['id'] = event_id
    model = Model(answer={'choice': 'skip'})
    result = await choose(env, model)
    assert result['choice'] == ('select' if mode == 'fixed' else 'skip')
    assert not env.calls and len(model.inputs) == (0 if mode == 'fixed' else 1)


async def test_unbound_system_context_cannot_observe_with_implicit_admin_authority(visual):
    model = Model()
    result = await select_response(visual.policy, visual.candidates, visual.event,
                                   {}, visual.state, model=model)
    assert result['choice'] == 'insufficient_information' and not visual.calls and not model.inputs


@pytest.mark.parametrize('invalid', ['stale_capture', 'missing_frame', 'future_capture'])
async def test_invalid_original_image_metadata_never_reaches_choice(visual, invalid):
    def alter(result):
        meta = result['observation']
        if invalid == 'stale_capture':
            meta['captured_at'] -= 6
        elif invalid == 'future_capture':
            meta['captured_at'] += 30
        else:
            meta.pop('frame_id')
    visual.after_observe = alter
    model = Model()
    result = await choose(visual, model)
    assert result['choice'] == 'insufficient_information' and not model.inputs


@pytest.mark.parametrize('invalid', ['absent', 'stale', 'disabled'])
async def test_invalid_current_predicate_prevents_observation(visual, invalid):
    if invalid == 'absent':
        visual.worker._presence = False
    elif invalid == 'stale':
        visual.worker._frame_ts -= 6
    else:
        visual.worker._enabled = False
    model = Model()
    result = await choose(visual, model)
    assert result['choice'] == 'insufficient_information'
    assert not visual.calls and not model.inputs


async def test_expired_execution_context_after_model_cannot_select(visual, monkeypatch):
    model = Model(after=lambda: monkeypatch.setattr(
        time, 'time', lambda: visual.context.expires_at + 1))
    result = await choose(visual, model)
    assert result['choice'] == 'insufficient_information' and 'observation_receipt' not in result


async def test_public_visual_evidence_is_attached_from_real_receipt(visual):
    result = await choose(visual, Model())
    basis = result['decision_basis']
    assert basis['reason'] == '看到抬手信号'
    assert basis['evidence'][-1]['summary'] == visual.description
    assert basis['evidence'][-1]['as_of'] == result['observation_receipt']['captured_at']
