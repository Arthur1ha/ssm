"""Independent latest-frame perception, using bounded native detector doubles."""

import asyncio
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from cloud.go2.perception import vision


HAND = 'vision.hand_gesture'
POSTURE = 'vision.body_posture'


class Sample:
    def __init__(self, number, session='camera'):
        self.metadata = {'frame_id': number, 'odom_session_id': session,
                         'captured_at': time.time(), 'width': 160, 'height': 120}
        self.array = np.zeros((120, 160, 3), dtype=np.uint8)
        self.array.setflags(write=False)

    def image(self):
        return self.array

    def jpeg(self):
        return str(self.metadata['frame_id']).encode()


def person_result(frame_id):
    return {'frame_id': frame_id, 'persons': {'detected': True, 'count': 1},
            'faces': {'detected': True, 'count': 1, 'boxes': [(10, 10, 90, 90)]}}


def motion_result(key, frame):
    value = {'gesture': 'Thumb_Up'} if key == HAND else {'body': 'standing'}
    return {**frame, 'observations': {key: value}, 'events': [], 'availability': {}, 'timings': {}}


async def eventually(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(.001)


async def drain(loop):
    tasks = [lane.task for lane in loop._lanes.values() if lane.task is not None]
    if tasks:
        await asyncio.wait_for(asyncio.gather(*(asyncio.shield(task) for task in tasks)), 3)


@pytest.fixture
def lanes(monkeypatch):
    loop = vision.VisionLoop()
    people, motions = [], []
    loop.add_callback(people.append)
    loop.add_motion_callback(motions.append)
    detector = SimpleNamespace(
        analyze_gesture=lambda _image, frame: motion_result(HAND, frame),
        analyze_posture=lambda _image, frame: motion_result(POSTURE, frame),
        availability=lambda: {}, reset=lambda: None,
    )
    monkeypatch.setattr(vision, 'motion_detector', detector)
    monkeypatch.setattr(vision, 'detect', lambda _image, frame_id: person_result(frame_id))
    monkeypatch.setattr(vision, '_goal_revision', lambda: 7)
    return SimpleNamespace(loop=loop, people=people, motions=motions, detector=detector)


async def test_slow_person_detection_does_not_delay_hand_or_posture(lanes, monkeypatch):
    f = lanes
    entered, release = threading.Event(), threading.Event()

    def slow_person(_image, frame_id):
        entered.set()
        assert release.wait(5)
        return person_result(frame_id)

    monkeypatch.setattr(vision, 'detect', slow_person)
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(entered.is_set)
        await eventually(lambda: {key for item in f.motions for key in item['observations']} == {HAND, POSTURE})
        assert not f.people
        assert all(item['source_frame_id'] == 1 and item['goal_revision'] == 7 for item in f.motions)
        assert all(len(item['observations']) == 1 for item in f.motions)
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


@pytest.mark.parametrize('branch', ['person', 'gesture', 'posture'])
async def test_each_busy_branch_keeps_only_its_latest_pending_frame(lanes, monkeypatch, branch):
    f = lanes
    entered, release = threading.Event(), threading.Event()
    processed = []

    def block_first(frame_id):
        processed.append(frame_id)
        if frame_id == 1:
            entered.set()
            assert release.wait(5)

    def person(_image, frame_id):
        block_first(frame_id)
        return person_result(frame_id)

    def motion(_image, frame):
        block_first(frame['source_frame_id'])
        return motion_result(HAND if branch == 'gesture' else POSTURE, frame)

    if branch == 'person':
        monkeypatch.setattr(vision, 'detect', person)
    else:
        setattr(f.detector, 'analyze_' + branch, motion)
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(entered.is_set)
        for number in range(2, 10):
            await f.loop._sample(Sample(number), wait_detection=False)
        assert processed == [1]
        release.set()
        await drain(f.loop)
        assert processed == [1, 9]
        assert all(lane.pending is None for lane in f.loop._lanes.values())
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_late_sibling_result_preserves_its_original_frame_metadata(lanes):
    f = lanes
    entered, release = threading.Event(), threading.Event()
    projections = []

    def capture_projection(item):
        if POSTURE in item['observations'] and item['source_frame_id'] == 1:
            projections.append({key: dict(value) for key, value in
                                f.loop.latest_motion['observation_frames'].items()})

    f.loop.add_motion_callback(capture_projection)

    def slow_posture(_image, frame):
        if frame['source_frame_id'] == 1:
            entered.set()
            assert release.wait(5)
        return motion_result(POSTURE, frame)

    f.detector.analyze_posture = slow_posture
    first, second = Sample(1), Sample(2)
    try:
        await f.loop._sample(first, wait_detection=False)
        await eventually(entered.is_set)
        await eventually(lambda: any(HAND in item['observations'] for item in f.motions))
        await f.loop._sample(second, wait_detection=False)
        await eventually(lambda: any(HAND in item['observations'] and item['source_frame_id'] == 2
                                     for item in f.motions))
        release.set()
        await drain(f.loop)
        late = next(item for item in f.motions
                    if POSTURE in item['observations'] and item['source_frame_id'] == 1)
        assert late['ts'] == first.metadata['captured_at']
        assert late['camera_session_id'] == 'camera'
        assert HAND not in late['observations']
        assert any(item['ts'] == second.metadata['captured_at'] and HAND in item['observations']
                   for item in f.motions)
        assert set(f.loop.latest_motion['observations']) == {HAND, POSTURE}
        assert projections[0][HAND]['source_frame_id'] == 2
        assert projections[0][HAND]['ts'] == second.metadata['captured_at']
        assert projections[0][POSTURE]['source_frame_id'] == 1
        assert projections[0][POSTURE]['ts'] == first.metadata['captured_at']
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_failed_hand_branch_does_not_clear_posture_observation(lanes):
    f = lanes

    def broken(_image, _frame):
        raise RuntimeError('gesture model failed')

    try:
        await f.loop._sample(Sample(1))
        f.detector.analyze_gesture = broken
        await f.loop._sample(Sample(2))
        assert len(f.people) == 2
        assert f.loop.latest_motion['observations'][POSTURE] == {'body': 'standing'}
        assert f.loop.latest_motion['observations'][HAND] is None
        unknown = next(item for item in f.motions
                       if item['source_frame_id'] == 2 and HAND in item['observations'])
        assert unknown['observations'] == {HAND: None} and unknown['events'] == []
        assert f.loop.latest_motion['observation_frames'][POSTURE]['source_frame_id'] == 2
    finally:
        await drain(f.loop)
        f.loop.stop()


async def test_reconnect_retires_inflight_facts_without_overlapping_same_model(lanes):
    f = lanes
    entered, release = threading.Event(), threading.Event()
    active = maximum = 0

    def gesture(_image, frame):
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        try:
            if frame['camera_session_id'] == 'camera':
                entered.set()
                assert release.wait(5)
            return motion_result(HAND, frame)
        finally:
            active -= 1

    f.detector.analyze_gesture = gesture
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(entered.is_set)
        f.loop.stop()
        f.motions.clear()
        await f.loop._sample(Sample(1, 'replacement'), wait_detection=False)
        release.set()
        await drain(f.loop)
        assert maximum == 1
        assert f.motions and all(item['camera_session_id'] == 'replacement' for item in f.motions)
        assert any(HAND in item['observations'] for item in f.motions)
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_native_perception_concurrency_is_bounded_to_two(lanes, monkeypatch):
    f = lanes
    release, guard = threading.Event(), threading.Lock()
    active = maximum = entered = 0

    def native():
        nonlocal active, maximum, entered
        with guard:
            active += 1
            entered += 1
            maximum = max(active, maximum)
        try:
            assert release.wait(5)
        finally:
            with guard:
                active -= 1

    def person(_image, frame_id):
        native()
        return person_result(frame_id)

    def motion(key):
        def analyze(_image, frame):
            native()
            return motion_result(key, frame)
        return analyze

    monkeypatch.setattr(vision, 'detect', person)
    f.detector.analyze_gesture = motion(HAND)
    f.detector.analyze_posture = motion(POSTURE)
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(lambda: entered >= 2)
        for _ in range(20):
            await asyncio.sleep(0)
        assert entered == 2 and maximum == 2
        release.set()
        await drain(f.loop)
        assert entered == 3 and maximum == 2
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_diagnostics_keeps_expired_hand_stale_when_posture_is_fresh(monkeypatch):
    from cloud.go2 import router, training_events
    from cloud.go2.perception import mediapipe_motion

    now = time.time()
    motion = {'ts': now, 'observations': {HAND: {'gesture': 'Thumb_Up'},
                                        POSTURE: {'body': 'standing'}},
              'observation_frames': {HAND: {'ts': now - 10}, POSTURE: {'ts': now}}}
    monkeypatch.setattr(router, 'vision_loop', SimpleNamespace(latest_motion=motion))
    monkeypatch.setattr(router, 'go2', SimpleNamespace(
        is_connected=True, perception_image_diagnostics=lambda: {}))
    monkeypatch.setattr(mediapipe_motion, 'motion_detector', SimpleNamespace(availability=lambda: {}))
    monkeypatch.setattr(training_events, 'person_teachings', SimpleNamespace(_motion_listeners=[]))
    result = await router.go2_perception_diagnostics()
    assert result['fresh_by_observation'] == {HAND: False, POSTURE: True}
    assert result['fresh'] is False
    assert result['motion']['observation_frames'][HAND]['ts'] == now - 10


def test_branch_diagnostics_keep_their_original_observation_evidence():
    loop = vision.VisionLoop()
    hand = {**motion_result(HAND, {'ts': 10., 'camera_session_id': 'a', 'goal_revision': 7}),
            'diagnostics': {HAND: {'status': 'gesture_below_threshold', 'score': .4}}}
    body = {**motion_result(POSTURE, {'ts': 12., 'camera_session_id': 'a', 'goal_revision': 7}),
            'diagnostics': {POSTURE: {'status': 'no_pose_detected'}}}
    loop._merge_motion(hand)
    loop._merge_motion(body)
    assert loop.latest_motion['diagnostics'] == {**hand['diagnostics'], **body['diagnostics']}
    assert loop.latest_motion['observation_frames'][HAND]['ts'] == 10.
    # Missing diagnostics on a newer result must not retain an older reason.
    loop._merge_motion({**hand, 'ts': 13., 'diagnostics': {}})
    assert HAND not in loop.latest_motion['diagnostics']
    loop._merge_motion({**body, 'camera_session_id': 'b'})
    assert HAND not in loop.latest_motion['diagnostics']


async def test_person_observation_cannot_migrate_to_a_new_user_goal(lanes, monkeypatch):
    f = lanes
    f.loop.remove_motion_callback(f.motions.append)
    revision = {'value': 7}
    entered, release = threading.Event(), threading.Event()

    def slow_person(_image, frame_id):
        if frame_id == 1:
            entered.set()
            assert release.wait(5)
        return person_result(frame_id)

    monkeypatch.setattr(vision, 'detect', slow_person)
    monkeypatch.setattr(vision, '_goal_revision', lambda: revision['value'])
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(entered.is_set)
        revision['value'] = 8
        release.set()
        await drain(f.loop)
        assert not f.people and f.loop.latest is None
        await f.loop._sample(Sample(2))
        assert len(f.people) == 1 and f.people[0]['goal_revision'] == 8
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_cancelled_waiter_keeps_compute_slot_until_native_call_finishes():
    entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
    slot = asyncio.Semaphore(1)

    def first_native():
        entered.set()
        assert release.wait(5)

    async def invoke(callback):
        async with slot:
            await vision.image_work(callback)

    first = asyncio.create_task(invoke(first_native))
    second = None
    try:
        await eventually(entered.is_set)
        first.cancel()
        second = asyncio.create_task(invoke(second_entered.set))
        # Let cancellation reach the worker adapter while its native call is
        # still held. Another logical job cannot take that compute slot.
        for _ in range(10):
            await asyncio.sleep(.001)
        assert not first.done() and not second_entered.is_set()
        first.cancel()
        for _ in range(10):
            await asyncio.sleep(.001)
        assert not first.done() and not second_entered.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, 3)
        await asyncio.wait_for(second, 3)
        assert second_entered.is_set()
    finally:
        release.set()
        await asyncio.gather(first, *([second] if second is not None else []), return_exceptions=True)


async def test_slow_independent_lanes_pin_their_exact_original_frames(lanes, monkeypatch):
    f = lanes
    person_entered, gesture_entered, release = threading.Event(), threading.Event(), threading.Event()

    def person(_image, frame_id):
        if frame_id == 1:
            person_entered.set()
            assert release.wait(5)
        return person_result(frame_id)

    def gesture(_image, frame):
        if frame['source_frame_id'] == 2:
            gesture_entered.set()
            assert release.wait(5)
        return motion_result(HAND, frame)

    monkeypatch.setattr(vision, 'detect', person)
    f.detector.analyze_gesture = gesture
    try:
        await f.loop._sample(Sample(1), wait_detection=False)
        await eventually(person_entered.is_set)
        await eventually(lambda: any(HAND in item['observations'] for item in f.motions))
        await f.loop._sample(Sample(2), wait_detection=False)
        await eventually(gesture_entered.is_set)
        for number in range(3, 20):
            await f.loop._sample(Sample(number), wait_detection=False)
        assert f.loop.get_frame(1) == b'1'
        assert f.loop.get_frame(2) == b'2'
        assert f.loop.get_frame(19) == b'19'
        assert len(f.loop._frames) <= 6
        release.set()
        await drain(f.loop)
        assert f.loop.latest_frame_pair()[1] == b'19'
    finally:
        release.set()
        await drain(f.loop)
        f.loop.stop()


async def test_person_only_sampler_discards_capture_started_under_old_goal(lanes, monkeypatch):
    f = lanes
    f.loop.remove_motion_callback(f.motions.append)
    revision = {'value': 7}
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def capture():
        nonlocal calls
        calls += 1
        if calls == 1:
            sample = Sample(1)
            entered.set()
            await release.wait()
            return sample
        return None

    monkeypatch.setattr(vision, '_goal_revision', lambda: revision['value'])
    f.loop.start(capture)
    sampler = f.loop._task
    try:
        await asyncio.wait_for(entered.wait(), 3)
        revision['value'] = 8
        release.set()
        await eventually(lambda: calls >= 2)
        await drain(f.loop)
        assert f.people == [] and f.loop._last_source is None
    finally:
        release.set()
        f.loop.stop()
        await asyncio.gather(sampler, return_exceptions=True)
        await drain(f.loop)
