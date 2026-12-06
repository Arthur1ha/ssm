import asyncio
import math
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from cloud.go2.perception.visual_target import (
    TargetUnlocalized, detect_ground_target, detect_visible_target,
    load_calibration, project_ground_contact,
    select_standoff,
)


class Map:
    frame_id = 'odom'
    resolution = 0.1

    def __init__(self):
        self.grid = np.zeros((60, 60), dtype=bool)
        self.measured_floor = np.ones((60, 60), dtype=bool)

    def odom_to_grid(self, x, y):
        gx, gy = round((x + 3) * 10), round((y + 3) * 10)
        if not (0 <= gx < 60 and 0 <= gy < 60):
            raise ValueError('outside map')
        return gx, gy

    def grid_to_odom(self, x, y):
        return x / 10 - 3, y / 10 - 3

    def is_free(self, x, y):
        return 0 <= x < 60 and 0 <= y < 60 and not self.grid[y, x]

    def is_body_clear(self, x, y, heading):
        return self.is_free(*self.odom_to_grid(x, y))


def target():
    frame = {'width': 640, 'height': 480, 'frame_id': 4, 'captured_at': time.time()}
    pose = {'x': 0., 'y': 0., 'heading': 0., 'session_id': 'session'}
    calibration = {'cx': 320, 'cy': 240, 'fx': 400, 'fy': 400,
                   'rotation_body_from_camera': [[0, 0, 1], [-1, 0, 0], [0, -1, 0]],
                   'translation_body_from_camera_m': [0, 0, 0],
                   'camera_height_above_floor_m': .3,
                   'position_error_m': .05, 'reprojection_error_px': 1}
    observation = {'count': 1, 'confidence': .9, 'static': True,
                   'ground_contact_visible': True, 'contact_pixel': [320, 360]}
    return project_ground_contact(observation, frame, pose, 0., calibration), pose


def test_live_pose_has_no_image_age_ttl_but_still_requires_current_session(monkeypatch):
    from cloud.go2.perception import visual_target

    pose = {'x': 1., 'y': 2., 'heading': .3, 'session_id': 'current'}
    robot = SimpleNamespace(is_connected=True, _odom_session_id='current',
                            odom=pose, odom_received_at=time.monotonic() - 30)
    monkeypatch.setattr(visual_target, 'go2', robot)
    assert visual_target._live_pose('current') is pose
    with pytest.raises(TargetUnlocalized, match='odom_session_mismatch'):
        visual_target._live_pose('retired')
    robot.odom_received_at = None
    with pytest.raises(TargetUnlocalized, match='localization_unavailable'):
        visual_target._live_pose('current')


@pytest.mark.asyncio
@pytest.mark.parametrize('streaming', [True, False])
async def test_still_capture_uses_new_packets_even_when_odom_ages_above_point_eight(monkeypatch, streaming):
    from cloud.go2.perception import visual_target

    tick, updates = [100.], [0]
    pose = {'x': 1., 'y': 2., 'heading': .3, 'session_id': 'current'}
    robot = SimpleNamespace(is_connected=True, _odom_session_id='current',
                            odom=pose, odom_received_at=98.)
    def capture():
        return b'jpeg', {'frame_id': updates[0], 'received_at': tick[0],
            'pose_received_at': robot.odom_received_at, 'pose_at_capture': pose,
            'odom_session_id': 'current'}
    robot.latest_frame_snapshot = capture
    robot.odom_frame_id = 'odom'
    async def advance(_):
        tick[0] += .1
        updates[0] += 1
        if streaming:
            robot.odom_received_at = tick[0] - 1.1
    monkeypatch.setattr(visual_target, 'go2', robot)
    monkeypatch.setattr(visual_target, 'time', SimpleNamespace(monotonic=lambda: tick[0], time=time.time))
    monkeypatch.setattr(visual_target, 'asyncio', SimpleNamespace(sleep=advance))
    monkeypatch.setattr(visual_target, 'image_quality', lambda _: 1.)
    if streaming:
        jpeg, frame, _ = await visual_target._capture_still()
        assert jpeg == b'jpeg'
        assert tick[0] - frame['pose_received_at'] > .8
        assert updates[0] >= 3
    else:
        with pytest.raises(TargetUnlocalized, match='fresh_still_frame_unavailable'):
            await visual_target._capture_still()


def test_projection_and_standoff_distance():
    location, pose = target()
    assert math.isclose(location['x'], 1.)
    grid = Map()
    stop = select_standoff(grid, pose, location)
    assert 1.4 <= math.hypot(stop['x'] - location['x'], stop['y'] - location['y']) <= 1.7


def test_navigator_route_avoids_target_keepout():
    from cloud.go2.navigation.navigator import Navigator
    location, pose = target()
    grid = Map()
    goal = {'x': 2., 'y': 0., 'keepout': (location['x'], location['y'], 0.9)}
    planned = Navigator()._plan_path(goal, grid, pose)
    assert planned is not None
    path, _, _ = planned
    assert all(math.hypot(grid.grid_to_odom(x, y)[0] - location['x'],
                          grid.grid_to_odom(x, y)[1] - location['y']) >= 0.9
               for x, y in path)


def test_missing_calibration_blocks_precise_navigation(tmp_path):
    with pytest.raises(TargetUnlocalized, match='calibration_unavailable'):
        load_calibration(tmp_path / 'camera_calibration.json')


@pytest.mark.asyncio
async def test_detection_requests_pixel_bbox_as_json(monkeypatch):
    from cloud.go2 import models
    from cloud.go2.perception import visual_target
    events = []

    class VisionModel:
        def bind(self, **kwargs):
            assert kwargs == {'response_format': {'type': 'json_object'}}
            return self

        async def ainvoke(self, messages):
            assert '640x480' in messages[0].content
            assert '绝对像素坐标' in messages[0].content
            return SimpleNamespace(content=json.dumps({
                'count': 1, 'confidence': 0.95, 'static': True,
                'bbox': [200, 100, 400, 300],
            }))

    monkeypatch.setattr(models, 'get_vision_llm', lambda: VisionModel())
    monkeypatch.setattr(visual_target, 'emit_agent_event',
                        lambda event, **fields: events.append((event, fields)))
    result = await detect_ground_target(b'jpeg', '白色毛绒玩具', {'width': 640, 'height': 480})
    assert result['bbox'] == [200, 100, 400, 300]
    assert any(event == 'vision.model' and fields.get('phase') == 'response'
               and '"confidence": 0.95' in fields['output']
               and fields['duration_ms'] >= 0 for event, fields in events)
    assert any(event == 'vision.model' and fields.get('phase') == 'parsed'
               and fields['observation']['bbox'] == [200, 100, 400, 300]
               for event, fields in events)


@pytest.mark.asyncio
async def test_vision_total_deadline_cancels_slow_inference_without_retry(monkeypatch):
    from cloud.go2 import models
    from cloud.go2.perception import visual_target
    calls, cancelled, events = [], [], []

    class SlowVision:
        def bind(self, **kwargs):
            return self

        async def ainvoke(self, messages):
            calls.append(messages)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

    monkeypatch.setattr(models, 'get_vision_llm', SlowVision)
    monkeypatch.setattr(visual_target, 'VISION_REQUEST_TIMEOUT_S', .01)
    monkeypatch.setattr(visual_target, 'emit_agent_event',
                        lambda event, **fields: events.append((event, fields)))
    with pytest.raises(TargetUnlocalized, match='vision_timeout'):
        await visual_target._ask_vision(b'jpeg', '盒子',
            {'width': 640, 'height': 360, 'frame_id': 688}, '定位货物', 'cargo_delivery_geometry')
    assert len(calls) == 1 and cancelled == [True]
    assert any(fields.get('phase') == 'error' and fields.get('frame_id') == 688
               for _, fields in events)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['cargo_geometry', 'cargo_delivery_geometry'])
@pytest.mark.parametrize('wrapped', [False, True])
async def test_cargo_geometry_logs_actual_fields_instead_of_empty_ground_target_fields(monkeypatch, mode, wrapped):
    from cloud.go2 import models
    from cloud.go2.perception import visual_target
    events = []
    observation = {'cargo_count': 1, 'cargo_ground_contact_visible': True,
                   'cargo_bbox_1000': [562, 709, 738, 835]}
    if mode == 'cargo_delivery_geometry':
        observation.update(destination_count=1, destination_ground_contact_visible=True,
                           destination_kind='marker', destination_bbox_1000=[605, 612, 625, 645])
    class VisionModel:
        def bind(self, **kwargs):
            return self

        async def ainvoke(self, messages):
            return SimpleNamespace(content=json.dumps([observation] if wrapped else observation))

    monkeypatch.setattr(models, 'get_vision_llm', lambda: VisionModel())
    monkeypatch.setattr(visual_target, 'emit_agent_event',
                        lambda event, **fields: events.append((event, fields)))
    assert await visual_target._ask_vision(b'jpeg', '盒子',
        {'width': 640, 'height': 360, 'frame_id': 1165}, '定位货物', mode) == observation
    parsed = next(fields['observation'] for event, fields in events
                  if event == 'vision.model' and fields.get('phase') == 'parsed')
    assert {key: parsed[key] for key in observation} == observation
    assert 'contact_pixel' not in parsed


@pytest.mark.asyncio
@pytest.mark.parametrize('records', [[], [{}, {}], ['not an observation']])
async def test_cargo_geometry_does_not_select_from_ambiguous_or_invalid_records(monkeypatch, records):
    from unittest.mock import AsyncMock
    from cloud.go2 import models
    from cloud.go2.perception import visual_target
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(records))))
    model.bind = lambda **_: model
    monkeypatch.setattr(models, 'get_vision_llm', lambda: model)
    with pytest.raises(TargetUnlocalized, match='vision_result_invalid'):
        await visual_target._ask_vision(b'jpeg', '盒子',
            {'width': 640, 'height': 360}, '定位货物', 'cargo_geometry')


@pytest.mark.asyncio
async def test_invalid_vision_json_logs_preview_and_blocks(monkeypatch):
    from cloud.go2 import models
    from cloud.go2.perception import visual_target
    events = []

    class VisionModel:
        def bind(self, **kwargs):
            return self

        async def ainvoke(self, messages):
            return SimpleNamespace(content='```json\n{"bbox":[1,2,3,4]}\n```')

    monkeypatch.setattr(models, 'get_vision_llm', lambda: VisionModel())
    monkeypatch.setattr(visual_target, 'emit_agent_event',
                        lambda event, **fields: events.append((event, fields)))
    with pytest.raises(TargetUnlocalized, match='vision_result_invalid'):
        await detect_ground_target(b'jpeg', '玩具', {'width': 640, 'height': 480})
    assert any(event == 'vision.model' and fields.get('phase') == 'response'
               and '```json' in fields['output'] for event, fields in events)
    assert any(event == 'vision.gate' and fields.get('gate') == 'json_response'
               and fields['passed'] is False for event, fields in events)


@pytest.mark.asyncio
@pytest.mark.parametrize('feedback', ['standing', 'still_moving', 'stale_standing', 'motor_fault',
                                    'pending_action', 'disconnected', 'new_session', 'expired'])
async def test_posture_wait_uses_confirmed_body_contract_without_assigning_a_pose(monkeypatch, feedback):
    from cloud.go2.perception import visual_target
    clock = [100.]
    robot = SimpleNamespace(body_state='moving', is_connected=True,
                            _sport_state_observed_at=100., _odom_session_id='map')
    robot.body_ready_reason = lambda: 'body_telemetry_unavailable' if feedback == 'motor_fault' else None
    context = SimpleNamespace(expires_at=None)
    monkeypatch.setattr(visual_target, 'go2', robot)
    monkeypatch.setattr(visual_target, 'current_context', lambda: context)
    monkeypatch.setattr(visual_target.time, 'monotonic', lambda: clock[0])
    async def feedback_tick(_delay):
        clock[0] += 1.
        if feedback == 'standing':
            robot.body_state, robot._sport_state_observed_at = 'standing', clock[0]
        elif feedback == 'stale_standing':
            robot.body_state, robot._sport_state_observed_at = 'standing', 90.
        elif feedback in {'motor_fault', 'pending_action'}:
            robot.body_state = 'standing'
            if feedback == 'pending_action':
                robot.pending_action = {'command': 'Hello'}
        elif feedback == 'disconnected':
            robot.is_connected = False
        elif feedback == 'new_session':
            robot._odom_session_id = 'other'
        elif feedback == 'expired':
            context.expires_at = time.time() - 1
    monkeypatch.setattr(visual_target.asyncio, 'sleep', feedback_tick)
    if feedback in {'standing', 'stale_standing'}:
        await visual_target.wait_for_standing()
    else:
        reason = {'disconnected': 'disconnected', 'new_session': 'odom_session_mismatch',
                  'expired': 'authorization_expired'}.get(feedback, 'posture_not_confirmed')
        with pytest.raises(TargetUnlocalized, match=reason):
            await visual_target.wait_for_standing()
    if feedback == 'still_moving':
        assert robot.body_state == 'moving'


@pytest.mark.asyncio
async def test_standing_gate_uses_real_body_contract_after_sport_timestamp_ages(monkeypatch):
    from unittest.mock import AsyncMock
    from cloud.go2.perception import visual_target
    from cloud.go2.state_life_checks import robot_at

    robot = robot_at('standing')
    robot._sport_state_observed_at = time.monotonic() - 60
    monkeypatch.setattr(visual_target, 'go2', robot)
    monkeypatch.setattr(visual_target, 'current_context', lambda: SimpleNamespace(expires_at=None))
    sleep = AsyncMock()
    monkeypatch.setattr(visual_target.asyncio, 'sleep', sleep)
    before = robot.state_snapshot()
    await visual_target.wait_for_standing()
    sleep.assert_not_awaited()
    assert robot.state_snapshot() == before


@pytest.mark.asyncio
async def test_missing_calibration_uses_lidar_without_claiming_a_target(monkeypatch):
    from unittest.mock import AsyncMock
    from cloud.go2.tools import tools
    from cloud.go2.perception import visual_target
    from cloud.go2.navigation import target_approach

    monkeypatch.setattr(tools.go2, 'is_connected', True)
    monkeypatch.setattr(tools.go2, 'body_state', 'standing')
    monkeypatch.setattr(tools.go2, '_connected_serial', 'robot-serial', raising=False)

    def missing_calibration(*, serial):
        raise TargetUnlocalized('calibration_unavailable')

    monkeypatch.setattr(visual_target, 'load_calibration', missing_calibration)
    locate = AsyncMock(side_effect=TargetUnlocalized('object_returns_unavailable'))
    monkeypatch.setattr(visual_target, 'locate_lidar_target', locate)
    result = await target_approach.navigate_to_visible_target('白色猫头鹰', allow_reobservation=False)
    assert result['result'] == 'blocked'
    assert result['reason'] == 'object_returns_unavailable'
    locate.assert_awaited_once()
    assert result['last_trusted_pose'] is None


def test_calibration_for_another_robot_is_rejected(tmp_path):
    path = tmp_path / 'camera_calibration.json'
    path.write_text(json.dumps({
        'robot_serial': 'other-robot', 'measured_on_robot': True,
        'replay_verified': True, 'camera_id': 'front',
        'odom_session_independent': True, 'posture': 'standing',
        'cx': 320, 'cy': 240, 'fx': 400, 'fy': 400,
        'reprojection_error_px': 1, 'position_error_m': .05,
        'camera_height_above_floor_m': .3,
        'rotation_body_from_camera': [[0, 0, 1], [-1, 0, 0], [0, -1, 0]],
        'translation_body_from_camera_m': [0, 0, 0],
    }))
    with pytest.raises(TargetUnlocalized, match='calibration_unavailable'):
        load_calibration(path, serial='current-robot')


@pytest.mark.asyncio
async def test_avoidance_diagnostic_only_queries_switch():
    from cloud.go2.connection.webrtc import Go2Connection
    from unitree_webrtc_connect.constants import OBSTACLES_AVOID_API, RTC_TOPIC

    calls = []

    async def request(topic, options):
        calls.append((topic, options))
        return {'data': {'header': {'status': {'code': 0}},
                         'data': '{"enable":true}'}}

    connection = Go2Connection()
    connection.is_connected = True
    connection._conn = SimpleNamespace(
        datachannel=SimpleNamespace(pub_sub=SimpleNamespace(publish_request_new=request)))
    result = await connection.read_avoidance_switch()
    assert calls == [(RTC_TOPIC['OBSTACLES_AVOID'],
                      {'api_id': OBSTACLES_AVOID_API['SWITCH_GET']})]
    assert result['enabled'] is True


def test_unknown_contact_and_out_of_map_fail_closed():
    location, pose = target()
    grid = Map()
    gx, gy = grid.odom_to_grid(location['x'], location['y'])
    for y in range(gy - 2, gy + 3):
        for x in range(gx - 2, gx + 3):
            grid.grid[y, x] = True
            grid.measured_floor[y, x] = False
    with pytest.raises(TargetUnlocalized, match='target_ground_unverified'):
        select_standoff(grid, pose, location)
    with pytest.raises(TargetUnlocalized, match='target_outside_local_map'):
        select_standoff(Map(), pose, {**location, 'x': 9})


def test_ambiguous_or_bad_pixel_never_localizes():
    location, pose = target()
    frame = {'width': 640, 'height': 480, 'frame_id': 4, 'captured_at': time.time()}
    calibration = {'cx': 320, 'cy': 240, 'fx': 400, 'fy': 400,
                   'rotation_body_from_camera': [[0, 0, 1], [-1, 0, 0], [0, -1, 0]],
                   'translation_body_from_camera_m': [0, 0, 0],
                   'camera_height_above_floor_m': .3,
                   'position_error_m': .05, 'reprojection_error_px': 1}
    for observation in ({'count': 2, 'confidence': .9, 'static': True,
                         'ground_contact_visible': True, 'contact_pixel': [320, 360]},
                        {'count': 1, 'confidence': .9, 'static': True,
                         'ground_contact_visible': True, 'contact_pixel': None}):
        with pytest.raises(TargetUnlocalized):
            project_ground_contact(observation, frame, pose, 0., calibration)


@pytest.mark.asyncio
async def test_blocked_visual_tool_ends_graph_before_fallback_move(tmp_path):
    from cloud.agents.common.runner import GraphRun, run_role_graph
    from cloud.agents.common.checkpoint import FileCheckpointSaver
    from cloud.agents.common.effects import FileEffectLedger

    calls = []

    class Model:
        def bind_tools(self, schemas, parallel_tool_calls=False):
            return self

        async def ainvoke(self, messages):
            raise AssertionError('model must not plan a fallback after visual block')

    async def execute(name, args, step_id):
        calls.append(name)
        return {'result': 'blocked', 'reason': 'calibration_unavailable'}

    run = GraphRun('visual-run', 'visual-session', '走到画面中的猫头鹰旁边', time.time() + 5)
    run.agent_id = 'go2'
    await run_role_graph(
        run, model=Model(),
        tool_schemas={'go2_navigate': {'name': 'go2_navigate',
                      'description': 'visual', 'parameters': {'type': 'object', 'properties': {}}}},
        build_messages=lambda current: [], execute=execute,
        initial_tool=('go2_navigate', {'target_type': 'visual', 'target': '猫头鹰'}),
        terminal_tools=frozenset({'go2_navigate'}),
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoint'),
        effect_ledger=FileEffectLedger(tmp_path / 'effects'),
    )
    assert calls == ['go2_navigate']
    assert run.status == 'blocked'


@pytest.mark.asyncio
@pytest.mark.parametrize('tool_result', [
    {'result': 'blocked', 'reason': 'no_known_free_forward_path',
     'message': '目标方向没有已知可通行区域；本次未确认前进。'},
    {'result': 'ok', 'approached_m': 0.4,
     'message': '已朝白色猫头鹰方向前进约 0.4 米；尚未确认到达目标。'},
])
async def test_visual_result_preserves_arrival_boundary_in_user_reply(tmp_path, monkeypatch, tool_result):
    from cloud.agents.go2 import graph
    from cloud.agents.go2.run_view import Go2RunView
    from cloud.agents.common.checkpoint import FileCheckpointSaver
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.space.execution import ExecutionContext

    class ResultModel:
        calls = 0

        def bind_tools(self, schemas, parallel_tool_calls=False):
            return self

        async def ainvoke(self, messages):
            from langchain_core.messages import AIMessage
            self.calls += 1
            # One original decision/closing response may describe the receipt;
            # no additional tool is needed to preserve its arrival boundary.
            return AIMessage(content=json.dumps({'kind': 'final', 'text': tool_result['message']}))

    async def execute_visual(name, params, *, context):
        assert name == 'go2_navigate'
        return tool_result

    monkeypatch.setenv('SSM_EFFECT_LEDGER_DIR', str(tmp_path / 'effects'))
    monkeypatch.setattr(graph, 'get_store', lambda: Go2RunView(
        checkpointer=FileCheckpointSaver(tmp_path / 'checkpoints'),
        index=FileRunIndex(tmp_path / 'index')))
    model = ResultModel()
    monkeypatch.setattr(graph, 'get_text_llm', lambda: model)
    monkeypatch.setattr(graph, 'execute_tool', execute_visual)
    monkeypatch.setattr(graph.go2, 'is_connected', True)
    monkeypatch.setattr('cloud.api.intents.publish_agent_event', lambda *_a, **_k: {})
    context = ExecutionContext('visual-reply-session', 'admin', True,
                               expires_at=int(time.time() + 60))
    result = await graph.run_go2_loop(
        'visual-reply-session', '走到白色猫头鹰旁边', context=context,
        skill_id='go2_navigate', params={'target_type': 'visual', 'target': '白色猫头鹰'},
        run_id='visual-reply-run')
    assert result['result'] == tool_result['result']
    assert result['response'] == tool_result['message']
    assert model.calls == 1
    if tool_result['result'] == 'ok':
        assert '尚未确认到达' in result['response']
    assert result['actions_taken'] == (['go2_navigate']
                                       if tool_result['result'] == 'ok' else [])


@pytest.mark.asyncio
@pytest.mark.parametrize('persist', [True, False])
async def test_observation_keeps_authorized_frame_before_pose_rejection(monkeypatch, persist):
    from unittest.mock import AsyncMock
    from cloud.go2.perception import visual_target
    calls = []
    frame = {'frame_id': 849, 'odom_session_id': 'map',
             'pose_at_capture': {'x': 0., 'y': 0., 'heading': 0.}}
    monkeypatch.setattr(visual_target, '_capture_still', AsyncMock(return_value=(b'jpeg', frame, 1.)))
    monkeypatch.setattr(visual_target, 'current_context', lambda: SimpleNamespace(persist=persist))
    monkeypatch.setattr(visual_target, 'save_diagnostic_frame', lambda *args: calls.append('save'))
    async def detect(*args):
        calls.append('model')
        return {'found': False}
    monkeypatch.setattr(visual_target, 'detect_visible_target', detect)
    monkeypatch.setattr(visual_target, '_live_pose', lambda _: {'x': 1., 'y': 0., 'heading': 0.})
    with pytest.raises(TargetUnlocalized, match='pose_changed_during_detection'):
        await visual_target.observe_target('owl')
    assert calls == (['save', 'model'] if persist else ['model'])


@pytest.fixture
def lidar_localizer(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from cloud.go2.perception import visual_target, rgb_lidar
    from cloud.go2.navigation import occupancy_grid
    now = time.monotonic()
    pose = {'x': 0., 'y': 0., 'z': .4, 'heading': 0.,
            'orientation': [0, 0, 0, 1], 'session_id': 's'}
    frame = {'width': 640, 'height': 360, 'frame_id': 3, 'received_at': now,
             'pose_received_at': now, 'odom_session_id': 's', 'pose_at_capture': pose}
    voxel = {'data': {'resolution': .05, 'data': {'points': [[2., 0., .2]]}}}
    robot = SimpleNamespace(body_state='standing', _sport_state_observed_at=now,
                            body_ready_reason=lambda: None,
                            voxel_raw=voxel, voxel_received_at=now,
                            odom_frame_id='odom', voxel_frame_id='odom')
    calls = []
    monkeypatch.setattr(visual_target, 'go2', robot)
    monkeypatch.setattr(visual_target, '_capture_still', AsyncMock(return_value=(b'jpeg', frame, 1.)))
    monkeypatch.setattr(visual_target, '_live_pose', lambda _: pose)
    monkeypatch.setattr(visual_target, 'current_context', lambda: SimpleNamespace(persist=True, expires_at=None))
    def save(*args):
        calls.append('image')
        return tmp_path / 'frame.jpg'
    monkeypatch.setattr(visual_target, 'save_diagnostic_frame', save)
    monkeypatch.setattr(rgb_lidar, 'save_paired_sample', lambda *a: calls.append('pair'))
    monkeypatch.setattr(occupancy_grid, 'OccupancyGrid', lambda *a, **k: SimpleNamespace(measured_floor_z=0.))
    async def detect(*args):
        calls.append('model')
        robot.voxel_raw = {'replacement': True}
        robot.voxel_received_at = now + 10
        return {'found': True, 'bbox_1000': [450, 450, 550, 850]}
    monkeypatch.setattr(visual_target, 'detect_visible_target', detect)
    def associate(paired, *args, **kwargs):
        assert paired is voxel
        calls.append('cluster')
        return {'x': 2., 'y': 0., 'uncertainty_m': .25, 'lidar_points': 4}
    monkeypatch.setattr(rgb_lidar, 'associate_lidar_target', associate)
    return visual_target, robot, pose, frame, calls


@pytest.mark.asyncio
async def test_lidar_localization_preserves_pre_model_pair_and_source(lidar_localizer):
    module, robot, pose, frame, calls = lidar_localizer
    location, current, grid = await module.locate_lidar_target('owl')
    assert calls == ['image', 'pair', 'model', 'cluster']
    assert location['source'] == 'lidar_foreground_cluster'
    assert location['source_frame_id'] == frame['frame_id']
    assert location['source_received_at'] == frame['received_at']
    assert location['odom_session_id'] == 's'
    assert location['lidar_points'] == 4
    assert location['camera_width'] == 640
    assert 'image_bearing_rad' in location
    assert location['camera_measurement_status'] == 'upstream_model_not_per_robot_calibration'


@pytest.mark.asyncio
async def test_lidar_accepts_receipt_skew_before_model(lidar_localizer):
    module, robot, pose, frame, calls = lidar_localizer
    robot.voxel_received_at -= .6
    frame['pose_received_at'] -= .4
    location, _, _ = await module.locate_lidar_target('owl')
    assert location['source'] == 'lidar_foreground_cluster'
    assert calls == ['image', 'pair', 'model', 'cluster']


@pytest.mark.asyncio
async def test_lidar_rejects_missing_sample_before_model(lidar_localizer):
    module, robot, pose, frame, calls = lidar_localizer
    robot.voxel_received_at = None
    with pytest.raises(TargetUnlocalized, match='sensor_sample_unavailable'):
        await module.locate_lidar_target('owl')
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['translation', 'pitch', 'session'])
async def test_lidar_rejects_pose_changed_during_model(lidar_localizer, monkeypatch, change):
    module, robot, pose, frame, calls = lidar_localizer
    changed = dict(pose)
    if change == 'translation':
        changed['x'] = .1
    elif change == 'pitch':
        changed['orientation'] = [0, math.sin(.1), 0, math.cos(.1)]
    else:
        # Real _live_pose performs the session gate independently of position.
        def mismatch(_):
            raise TargetUnlocalized('odom_session_mismatch')
        monkeypatch.setattr(module, '_live_pose', mismatch)
    if change != 'session':
        monkeypatch.setattr(module, '_live_pose', lambda _: changed)
    with pytest.raises(TargetUnlocalized, match='pose_changed|session_mismatch'):
        await module.locate_lidar_target('owl')
    assert calls == ['image', 'pair', 'model']


@pytest.mark.asyncio
async def test_no_lidar_cluster_never_returns_nominal_ray_location(lidar_localizer, monkeypatch):
    from cloud.go2.perception import rgb_lidar
    module, robot, pose, frame, calls = lidar_localizer
    monkeypatch.setattr(rgb_lidar, 'associate_lidar_target', lambda *a, **k: None)
    with pytest.raises(TargetUnlocalized, match='object_returns_unavailable'):
        await module.locate_lidar_target('owl')


def test_real_lidar_target_has_floor_evidence_inside_inflated_keepout():
    from cloud.go2.navigation.occupancy_grid import OccupancyGrid
    floor = [[float(x), float(y), 0.] for x in np.arange(-1., 4.01, .05)
             for y in np.arange(-2., 2.01, .05)]
    toy = [[2. + dx, dy, .25] for dx in (-.05, 0., .05) for dy in (-.05, 0., .05)]
    pose = {'x': 0., 'y': 0., 'heading': 0., 'session_id': 's'}
    grid = OccupancyGrid({'data': {'frame_id': 'odom', 'resolution': .05,
        'origin': [-1., -2., -.5], 'width': [105, 85, 30],
        'data': {'points': floor + toy}}}, robot_pose=pose)
    location = {'frame_id': 'odom', 'x': 2., 'y': 0., 'uncertainty_m': .15, 'odom_session_id': 's'}
    assert not grid.is_free(*grid.odom_to_grid(2., 0.))
    stop = select_standoff(grid, pose, location)
    assert grid.is_body_clear(stop['x'], stop['y'], stop['heading'])
    assert stop['distance_to_target_m'] >= 1.4
    grid.measured_floor[:] = False
    with pytest.raises(TargetUnlocalized, match='target_ground_unverified'):
        select_standoff(grid, pose, location)
