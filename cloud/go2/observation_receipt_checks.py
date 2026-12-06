"""A lamp's confirmed color must be observed on a later camera frame."""
import base64
from unittest.mock import AsyncMock
import time
from types import SimpleNamespace

import pytest

from cloud.go2.perception import visual_target
from cloud.go2.tools import executor, tools
from cloud.space.execution import ExecutionContext


@pytest.fixture
def observer(monkeypatch):
    boundary = time.monotonic()
    frames = iter([
        (b"old-color", {"frame_id": 1, "received_at": boundary - .1,
                        "captured_at": time.time(), "odom_session_id": "session"}),
        (b"new-color", {"frame_id": 2, "received_at": boundary + .001,
                        "captured_at": time.time(), "odom_session_id": "session"}),
    ])
    robot = SimpleNamespace(is_connected=True, _odom_session_id="session",
                            capture_perception_snapshot=AsyncMock(side_effect=lambda: next(frames)))
    monkeypatch.setattr(executor, "go2", robot)
    monkeypatch.setattr(executor, "runtime_for", lambda _robot: None)
    monkeypatch.setattr(executor, "_audit", lambda _name, _context, result, *_args: result)
    monkeypatch.setattr(tools, "go2", robot)
    monkeypatch.setattr(visual_target, "go2", robot)
    monkeypatch.setattr(visual_target, "image_quality", lambda _jpeg: 1.0)
    images = []

    class Model:
        async def ainvoke(self, messages):
            images.append(messages[1].content[1]["image_url"]["url"])
            return SimpleNamespace(content="桌上有一盏亮蓝色的圆球灯。")

    monkeypatch.setattr(tools, "get_vision_llm", Model)
    context = ExecutionContext("game", "visitor", False, origin_kind="agent_autonomous",
                               expires_at=int(time.time()) + 60)
    return boundary, context, images


async def test_game_observation_skips_frames_from_before_color_receipt(observer):
    boundary, context, images = observer
    result = await executor.execute_tool("go2_observe", {"question": "找蓝色圆球灯"},
        context=context, observation_after=boundary)
    assert result["result"] == "ok" and "圆球灯" in result["message"]
    assert images == ["data:image/jpeg;base64," + base64.b64encode(b"new-color").decode("ascii")]


async def test_model_cannot_supply_internal_observation_boundary(observer):
    boundary, context, images = observer
    result = await executor.execute_tool("go2_observe", {
        "question": "找灯", "after_received_at": boundary}, context=context)
    assert result["result"] == "rejected" and result["error"] == "invalid_params"
    assert not images


async def test_observation_errors_and_capture_identity_are_structured_without_inference_ttl(observer, monkeypatch):
    from cloud.go2.perception import vision
    _boundary, context, _images = observer
    robot = tools.go2
    robot._conn = object()
    robot.state_snapshot = lambda: {'epoch': 'capture-epoch'}
    clock = [time.time()]
    monkeypatch.setattr(vision, 'time', SimpleNamespace(time=lambda: clock[0]))
    metadata = {'frame_id': 7, 'captured_at': clock[0] - 6,
                'odom_session_id': 'session', 'image_source': 'videohub'}
    robot.capture_perception_snapshot = AsyncMock(return_value=(b'original-jpeg', metadata))
    failed = await executor.execute_tool('go2_observe', {}, context=context)
    assert failed['result'] == 'error' and failed['error'] == 'camera_frame_expired'
    assert failed['observation']['frame_id'] == 7
    metadata['captured_at'] = clock[0]
    captured_at = clock[0]
    reconnect = [False]
    class Model:
        async def ainvoke(self, _messages):
            clock[0] += 20
            if reconnect[0]:
                robot._odom_session_id = 'replacement-session'
            return SimpleNamespace(content='原画面中的盒子。')
    monkeypatch.setattr(tools, 'get_vision_llm', Model)
    receipt = await executor.execute_tool('go2_observe', {}, context=context)
    assert receipt['result'] == 'ok' and receipt['observation']['captured_at'] == captured_at
    assert receipt['observation']['camera_session_id'] == 'session'
    assert receipt['observation']['device_epoch'] == 'capture-epoch'
    metadata['captured_at'] = clock[0]
    reconnect[0] = True
    retired = await executor.execute_tool('go2_observe', {}, context=context)
    assert retired['result'] == 'blocked' and retired['error'] == 'observation_context_changed'
    assert retired['observation']['camera_session_id'] == 'session'


async def test_observation_failure_keeps_provider_details_in_public_receipt(observer, monkeypatch):
    import httpx
    from openai import NotFoundError
    from cloud.agents.common.progress_facts import step_progress_facts

    boundary, context, _images = observer

    class UnavailableModel:
        async def ainvoke(self, _messages):
            raise NotFoundError('SDK wrapper', response=httpx.Response(404,
                request=httpx.Request('POST', 'https://example.invalid')), body={
                    'error': {'code': 'model_not_found', 'message': 'Vision model unavailable.'},
                    'request_id': 'provider-hidden'})

    monkeypatch.setattr(tools, 'get_vision_llm', UnavailableModel)
    result = await executor.execute_tool('go2_observe', {'question': '前面是什么'},
        context=context, observation_after=boundary)
    assert result['result'] == 'error'
    assert result['error'] == result['error_type'] == 'NotFoundError'
    projected = step_progress_facts({'tool': 'go2_observe', 'effectful': False, 'result': result})
    assert projected['public_result']['status_code'] == 404
    assert projected['public_result']['error_code'] == 'model_not_found'
    assert projected['public_result']['message'] == 'Vision model unavailable.'
    assert 'provider-hidden' not in str(projected)
