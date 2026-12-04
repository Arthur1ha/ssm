"""Task lifecycle and failure isolation use native task doubles only."""

import sys
from types import ModuleType, SimpleNamespace

import numpy as np

from cloud.go2.perception.mediapipe_motion import MediaPipeMotion


def frame(i):
    return {'frame_id': i, 'source_frame_id': i, 'camera_session_id': 'camera', 'ts': float(i), 'goal_revision': 3}


def detector():
    value = MediaPipeMotion()
    value._attempted = True
    value._mp = SimpleNamespace(Image=lambda **kwargs: kwargs, ImageFormat=SimpleNamespace(SRGB='rgb'))
    return value


def test_reuses_model_and_emits_bounded_semantic_results():
    value = detector()
    calls = []
    def recognize(image):
        calls.append(image)
        return SimpleNamespace(gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.95)]])
    value._gesture = SimpleNamespace(recognize=recognize)
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    first = value.analyze(image, frame(1))
    second = value.analyze(image, frame(2))
    assert first['events'] == []
    assert second['events'] == [{'event_id': 'vision.hand_gesture', 'values': {'gesture': 'Thumb_Up'}}]
    assert second['ts'] == 2 and second['goal_revision'] == 3
    assert len(calls) == 2 and 'landmarks' not in second
    assert second['timings']['gesture_ms'] >= 0


def test_native_failure_is_unknown_and_does_not_prevent_other_task():
    value = detector()
    called = []
    def broken(image):
        raise RuntimeError('native failure')
    def pose(image):
        called.append(True)
        return SimpleNamespace(pose_landmarks=[])
    value._gesture = SimpleNamespace(recognize=broken)
    value._pose = SimpleNamespace(detect=pose)
    result = value.analyze(np.zeros((50, 80, 3), dtype=np.uint8), frame(1))
    assert called == [True]
    assert result['events'] == []
    assert result['observations']['vision.hand_gesture'] is None


def test_native_world_landmarks_reach_frontal_crouch_classification():
    from copy import deepcopy
    from cloud.go2.tests.test_human_motion import landmarks
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    for index in (25, 26):
        world[index]['z'] = -.3
    value = detector()
    value._pose = SimpleNamespace(detect=lambda _: SimpleNamespace(
        pose_landmarks=[points], pose_world_landmarks=[world]))
    image = np.zeros((80, 80, 3), dtype=np.uint8)
    assert value.analyze(image, frame(1))['events'] == []
    result = value.analyze(image, frame(2))
    assert {'event_id': 'vision.body_posture', 'values': {'posture': 'crouching'}} in result['events']
    assert 'pose_world_landmarks' not in result


def test_inflight_reset_retires_result_and_next_sample_starts_unconfirmed():
    value = detector()
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    normal = lambda _: SimpleNamespace(gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.95)]])
    value._gesture = SimpleNamespace(recognize=normal)
    value.analyze(image, frame(1))
    def stale(image):
        value.reset()
        return normal(image)
    value._gesture.recognize = stale
    assert value.analyze(image, frame(2))['events'] == []
    value._gesture.recognize = normal
    assert value.analyze(image, frame(3))['events'] == []
    assert value.analyze(image, frame(4))['events']


def test_low_confidence_and_missing_hand_are_unknown():
    value = detector()
    value._gesture = SimpleNamespace(recognize=lambda _: SimpleNamespace(
        gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.4)]]))
    result = value.analyze(np.zeros((50, 80, 3), dtype=np.uint8), frame(1))
    assert result['observations']['vision.hand_gesture'] is None
    value._gesture.recognize = lambda _: SimpleNamespace(gestures=[])
    assert value.analyze(np.zeros((50, 80, 3), dtype=np.uint8), frame(2))['events'] == []


def test_disabled_configuration_is_unavailable_and_closes_models(monkeypatch):
    value = detector()
    closed = []
    value._gesture = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setenv('GO2_MEDIAPIPE_ENABLED', 'false')
    status = value.prepare()
    assert closed == [True]
    assert all(not item['available'] for item in status.values())
    assert all('关闭' in item['unavailable_reason'] for item in status.values())


def test_close_releases_each_model_once():
    value = detector()
    closed = []
    value._gesture = SimpleNamespace(close=lambda: closed.append('gesture'))
    value._pose = SimpleNamespace(close=lambda: closed.append('pose'))
    value.close()
    value.close()
    assert closed == ['gesture', 'pose']
    assert not value._attempted
    assert all(not item['available'] for item in value.availability().values())


def test_prepare_retries_missing_assets_and_reuses_loaded_tasks(tmp_path, monkeypatch):
    mp, tasks, python = (ModuleType(name) for name in ('mediapipe', 'mediapipe.tasks', 'mediapipe.tasks.python'))
    class Options:
        Delegate = SimpleNamespace(CPU='cpu')
        def __init__(self, **kwargs):
            self.values = kwargs
    loaded = []
    def create(options):
        loaded.append(options)
        return SimpleNamespace(close=lambda: None)
    python.BaseOptions = Options
    python.vision = SimpleNamespace(GestureRecognizerOptions=Options, PoseLandmarkerOptions=Options,
        GestureRecognizer=SimpleNamespace(create_from_options=create),
        PoseLandmarker=SimpleNamespace(create_from_options=create), RunningMode=SimpleNamespace(IMAGE='image'))
    tasks.python, mp.tasks = python, tasks
    for module in (mp, tasks, python):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv('GO2_MEDIAPIPE_ENABLED', 'true')
    gesture_path, pose_path = tmp_path / 'gesture.task', tmp_path / 'pose.task'
    monkeypatch.setenv('GO2_GESTURE_MODEL_PATH', str(gesture_path))
    monkeypatch.setenv('GO2_POSE_MODEL_PATH', str(pose_path))
    value = MediaPipeMotion()
    assert not any(item['available'] for item in value.prepare().values())
    gesture_path.write_bytes(b'fixture model')
    status = value.prepare()
    assert status['vision.hand_gesture']['available']
    assert not status['vision.body_posture']['available']
    pose_path.write_bytes(b'fixture model')
    assert all(item['available'] for item in value.prepare().values())
    value.prepare()
    assert len(loaded) == 2
    value.close()
