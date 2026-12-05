"""Task lifecycle and failure isolation use native task doubles only."""

import sys
from concurrent.futures import ThreadPoolExecutor
import threading
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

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
    assert result['diagnostics']['vision.hand_gesture'] == {
        'status': 'gesture_below_threshold', 'hand_count': 1, 'category': 'Thumb_Up', 'score': .4}
    value._gesture.recognize = lambda _: SimpleNamespace(gestures=[])
    missing = value.analyze(np.zeros((50, 80, 3), dtype=np.uint8), frame(2))
    assert missing['events'] == []
    assert missing['diagnostics']['vision.hand_gesture']['status'] == 'no_hand_detected'


def test_diagnostics_distinguish_model_output_from_temporal_confirmation():
    value = detector()
    value._gesture = SimpleNamespace(recognize=lambda _: SimpleNamespace(
        gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.95)]]))
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    first = value.analyze_gesture(image, frame(1))
    assert first['diagnostics']['vision.hand_gesture']['status'] == 'awaiting_confirmation'
    assert first['observations']['vision.hand_gesture'] is None
    second = value.analyze_gesture(image, frame(2))
    assert second['diagnostics']['vision.hand_gesture']['status'] == 'confirmed'


@pytest.mark.parametrize('score,accepted', [(.49, False), (.5, True), (.55, True), (.61, True)])
def test_gesture_score_boundary_still_requires_distinct_consecutive_captures(score, accepted):
    value = detector()
    value._gesture = SimpleNamespace(recognize=lambda _: SimpleNamespace(
        gestures=[[SimpleNamespace(category_name='Thumb_Up', score=score)]]))
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    assert value.analyze_gesture(image, frame(1))['events'] == []
    assert value.analyze_gesture(image, frame(1))['events'] == []
    second = value.analyze_gesture(image, frame(2))
    assert second['events'] == ([{'event_id': 'vision.hand_gesture',
                                 'values': {'gesture': 'Thumb_Up'}}] if accepted else [])
    assert (second['observations']['vision.hand_gesture'] is not None) == accepted
    assert value.analyze_gesture(image, frame(3))['events'] == []


def test_posture_diagnostics_explain_cropped_legs_without_publishing_landmarks():
    from cloud.go2.tests.test_human_motion import landmarks
    points = landmarks()
    points[27]['visibility'] = .1
    value = detector()
    value._pose = SimpleNamespace(detect=lambda _: SimpleNamespace(pose_landmarks=[points]))
    result = value.analyze_posture(np.zeros((50, 80, 3), dtype=np.uint8), frame(1))
    quality = result['diagnostics']['vision.body_posture']
    assert quality['pose_count'] == 1
    assert quality['body_reason'] == 'leg_joints_unobservable'
    assert quality['unusable_image_joints'] == [27]
    assert result['observations']['vision.body_posture']['body'] is None
    assert 'landmarks' not in quality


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
    assert loaded[0].values['min_hand_detection_confidence'] == .5
    assert loaded[0].values['min_hand_presence_confidence'] == .5
    assert loaded[1].values['min_pose_detection_confidence'] == .5
    assert loaded[1].values['min_pose_presence_confidence'] == .5
    value.close()


def test_slow_posture_does_not_delay_hand_confirmation():
    value = detector()
    entered, release = threading.Event(), threading.Event()

    def posture(_image):
        entered.set()
        assert release.wait(3)
        return SimpleNamespace(pose_landmarks=[])

    value._pose = SimpleNamespace(detect=posture)
    value._gesture = SimpleNamespace(recognize=lambda _: SimpleNamespace(
        gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.95)]]))
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    with ThreadPoolExecutor(max_workers=2) as workers:
        body = workers.submit(value.analyze_posture, image, frame(1))
        try:
            assert entered.wait(3)
            first = workers.submit(value.analyze_gesture, image, frame(1)).result(3)
            second = workers.submit(value.analyze_gesture, image, frame(2)).result(3)
            assert first['events'] == []
            assert second['events'] == [{'event_id': 'vision.hand_gesture',
                                         'values': {'gesture': 'Thumb_Up'}}]
            assert set(second['observations']) == {'vision.hand_gesture'}
            assert not body.done()
        finally:
            release.set()
        assert set(body.result(3)['observations']) == {'vision.body_posture'}


def test_branch_samples_do_not_advance_or_clear_sibling_confirmation():
    value = detector()
    value._gesture = SimpleNamespace(recognize=lambda _: SimpleNamespace(
        gestures=[[SimpleNamespace(category_name='Closed_Fist', score=.95)]]))
    value._pose = SimpleNamespace(detect=lambda _: SimpleNamespace(pose_landmarks=[]))
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    assert value.analyze_gesture(image, frame(1))['events'] == []
    # The slower hand branch may finish an older source than posture. Its
    # continuity must use its own samples, not the last sibling observation.
    value.analyze_posture(image, frame(3))
    result = value.analyze_gesture(image, frame(2))
    assert result['events'] == [{'event_id': 'vision.hand_gesture',
                                 'values': {'gesture': 'Closed_Fist'}}]
    assert value.analyze_gesture(image, frame(3))['events'] == []


def test_close_waits_for_native_inference_and_retires_its_result(monkeypatch):
    value = detector()
    entered, release, closing = threading.Event(), threading.Event(), threading.Event()
    closed = []

    def recognize(_image):
        entered.set()
        assert release.wait(3)
        assert closed == []
        return SimpleNamespace(gestures=[[SimpleNamespace(category_name='Thumb_Up', score=.95)]])

    value._gesture = SimpleNamespace(recognize=recognize, close=lambda: closed.append('hand'))
    original_reset = value.reset

    def reset():
        original_reset()
        closing.set()

    monkeypatch.setattr(value, 'reset', reset)
    image = np.zeros((50, 80, 3), dtype=np.uint8)
    with ThreadPoolExecutor(max_workers=2) as workers:
        hand = workers.submit(value.analyze_gesture, image, frame(1))
        try:
            assert entered.wait(3)
            close = workers.submit(value.close)
            assert closing.wait(3)
            assert closed == [] and not close.done()
        finally:
            release.set()
        assert hand.result(3)['observations'] == {}
        close.result(3)
    assert closed == ['hand']
