"""Raw-frame fan-out, continuous person detection and demand-driven analysis."""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud.go2.perception import vision
from cloud.go2.observation_scheduler_checks import scheduled
from cloud.go2.training_event_checks import listener


@pytest.fixture
def pipeline(monkeypatch):
    loop = vision.VisionLoop()
    raw, people, detections = [], [], []
    loop.add_camera_callback(raw.append)
    loop.add_callback(people.append)

    def detect(jpeg, frame_id):
        detections.append(frame_id)
        return {'frame_id': frame_id, 'ts': time.time(),
                'persons': {'detected': True, 'count': 1},
                'faces': {'detected': True, 'count': 1, 'boxes': [(0, 0, 100, 100)]}}

    monkeypatch.setattr(vision, 'detect', detect)
    image = np.zeros((120, 160, 3), dtype=np.uint8)
    number = 0

    async def sample(*, changed=False, session='camera', age=.1):
        nonlocal number
        number += 1
        content = image.copy()
        if changed:
            content[30:65, 40:75] = 255
        ok, encoded = cv2.imencode('.jpg', content)
        assert ok
        captured_at = time.time() - age
        await loop._sample((encoded.tobytes(), {'frame_id': number,
            'odom_session_id': session, 'captured_at': captured_at}))
        return captured_at

    return SimpleNamespace(loop=loop, raw=raw, people=people,
                           detections=detections, sample=sample)


async def test_static_camera_updates_person_facts_on_every_new_sample(pipeline):
    f = pipeline
    first_ts = await f.sample()
    latest_ts = await f.sample()
    assert len(f.raw) == len(f.people) == 2
    assert f.people[0]['ts'] == first_ts
    assert f.people[-1]['ts'] == latest_ts
    assert f.people[-1]['source_frame_id'] == f.raw[-1]['source_frame_id'] == 2


async def test_person_detection_does_not_wait_for_image_change_confirmation(pipeline):
    f = pipeline
    await f.sample()
    await f.sample(changed=True)
    assert len(f.people) == 2


async def test_person_detector_failure_cannot_block_raw_object_observers(pipeline, monkeypatch):
    f = pipeline

    def broken(*_args):
        raise RuntimeError('detector failed')

    monkeypatch.setattr(vision, 'detect', broken)
    for _ in range(2):
        with pytest.raises(RuntimeError, match='detector failed'):
            await f.sample()
        assert f.loop.get_frame(f.raw[-1]['frame_id']) is not None
    assert len(f.raw) == 2 and f.people == []


async def test_detection_failures_keep_last_analyzed_image_and_bound_raw_cache(pipeline, monkeypatch):
    f = pipeline
    await f.sample()
    original = f.loop.latest_frame_pair()

    def broken(*_args):
        raise RuntimeError('detector failed')

    monkeypatch.setattr(vision, 'detect', broken)
    for _ in range(8):
        with pytest.raises(RuntimeError):
            await f.sample()
    assert f.loop.latest_frame_pair() == original
    assert len(f.loop._frames) <= 3
    assert f.loop.get_frame(f.raw[-1]['frame_id']) is not None


async def test_raw_only_observer_does_not_run_person_detection(pipeline):
    f = pipeline
    f.loop.remove_callback(f.people.append)
    await f.sample()
    assert len(f.raw) == 1 and f.detections == []


async def test_stale_and_repeated_captures_cannot_become_new_events(pipeline):
    f = pipeline
    await f.sample(age=6)
    assert f.raw == f.people == []
    await f.sample()
    jpeg = f.loop.get_frame(f.raw[-1]['frame_id'])
    duplicate = (jpeg, {'frame_id': 2, 'odom_session_id': 'camera', 'captured_at': time.time()})
    await f.loop._sample(duplicate)
    await f.loop._sample((jpeg, {**duplicate[1], 'frame_id': 1}))
    assert len(f.raw) == len(f.people) == 1


async def test_new_camera_session_runs_first_detection_and_retires_old_image(pipeline):
    f = pipeline
    await f.sample()
    old_id = f.people[0]['frame_id']
    await f.sample(session='replacement')
    assert len(f.people) == 2
    assert f.people[-1]['camera_session_id'] == 'replacement'
    assert f.loop.get_frame(old_id) is None


async def test_stop_during_detection_discards_the_late_result(pipeline, monkeypatch):
    f = pipeline
    entered, finish = asyncio.Event(), asyncio.Event()
    detect = vision.detect

    async def slow(_callback, *args):
        entered.set()
        await finish.wait()
        return detect(*args)

    monkeypatch.setattr(vision, 'image_work', slow)
    task = asyncio.create_task(f.sample())
    await entered.wait()
    f.loop.stop()
    finish.set()
    await task
    assert f.people == [] and f.loop.latest_frame_pair() == (None, None)
    assert f.loop.get_frame(1) is None


async def test_decoded_video_sample_serves_local_detectors_without_jpeg(monkeypatch):
    loop = vision.VisionLoop()
    people, motions = [], []
    loop.add_callback(people.append)
    loop.add_motion_callback(motions.append)
    image = np.zeros((120, 160, 3), dtype=np.uint8)
    image.setflags(write=False)
    seen = []

    class Sample:
        metadata = {'frame_id': 7, 'odom_session_id': 'camera', 'captured_at': time.time()}

        def image(self):
            return image

        def jpeg(self):
            raise AssertionError('Local detection must not encode JPEG')

    def detect(value, frame_id):
        assert value is image
        seen.append(('person', frame_id))
        return {'frame_id': frame_id, 'persons': {'detected': False, 'count': 0},
                'faces': {'detected': False, 'count': 0, 'boxes': []}}

    def motion(value, frame):
        assert value is image
        seen.append(('motion', frame['frame_id']))
        return {**frame, 'observations': {'vision.hand_gesture': None}, 'events': []}

    monkeypatch.setattr(vision, 'detect', detect)
    monkeypatch.setattr(vision.motion_detector, 'analyze_gesture', motion)
    monkeypatch.setattr(vision.motion_detector, 'analyze_posture', motion)
    monkeypatch.setattr(vision, '_goal_revision', lambda: 2)
    await loop._sample(Sample())
    assert sorted(seen) == [('motion', 1), ('motion', 1), ('person', 1)]
    assert people[0]['source_frame_id'] == motions[0]['source_frame_id'] == 7
    assert loop.latest_frame_metadata()['source_frame_id'] == 7


async def test_slow_local_detection_never_blocks_raw_sampling_or_queues_old_frames(monkeypatch):
    loop = vision.VisionLoop()
    raw, people, processed, originals = [], [], [], []
    loop.add_camera_callback(raw.append)
    def observed(frame):
        people.append(frame)
        originals.append(loop.get_frame(frame['frame_id']))
    loop.add_callback(observed)
    entered, release = threading.Event(), threading.Event()

    def detect(_jpeg, frame_id):
        processed.append(frame_id)
        if frame_id == 1:
            entered.set()
            assert release.wait(3)
        return {'frame_id': frame_id, 'persons': {'count': 0}, 'faces': {'count': 0}}

    monkeypatch.setattr(vision, 'detect', detect)
    def source(number, session='camera'):
        return str(number).encode(), {'frame_id': number, 'odom_session_id': session, 'captured_at': time.time()}

    try:
        await loop._sample(source(1), wait_detection=False)
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(.001)
        assert entered.is_set()
        for number in range(2, 21):
            await loop._sample(source(number), wait_detection=False)
        assert len(raw) == 20 and not people
        assert len(loop._frames) <= 3
        assert loop.get_frame(1) == b'1', 'The in-flight frame remains pinned while raw sampling advances'
        release.set()
        await asyncio.wait_for(asyncio.shield(loop._lanes['person'].task), 2)
        assert processed == [1, 20]
        assert [frame['source_frame_id'] for frame in people] == [1, 20]
        assert originals == [b'1', b'20'], 'Each result callback can obtain its exact original JPEG'
        assert loop.latest_frame_pair()[1] == b'20'
        assert len(loop._frames) <= 3
    finally:
        release.set()
        loop.stop()


async def test_restart_reuses_one_native_worker_and_discards_retired_result(monkeypatch):
    loop = vision.VisionLoop()
    people, processed = [], []
    loop.add_callback(people.append)
    entered, release = threading.Event(), threading.Event()
    active = maximum = 0

    def detect(_jpeg, frame_id):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        processed.append(frame_id)
        try:
            if frame_id == 1:
                entered.set()
                assert release.wait(3)
            return {'frame_id': frame_id, 'persons': {'count': 0}, 'faces': {'count': 0}}
        finally:
            active -= 1

    monkeypatch.setattr(vision, 'detect', detect)
    def source(session):
        return b'fixture', {'frame_id': 1, 'odom_session_id': session, 'captured_at': time.time()}

    try:
        await loop._sample(source('retired'), wait_detection=False)
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(.001)
        assert entered.is_set()
        worker = loop._lanes['person'].task
        loop.stop()
        await loop._sample(source('replacement'), wait_detection=False)
        assert loop._lanes['person'].task is worker
        release.set()
        await asyncio.wait_for(asyncio.shield(worker), 2)
        assert maximum == 1 and processed == [1, 2]
        assert len(people) == 1 and people[0]['camera_session_id'] == 'replacement'
    finally:
        release.set()
        loop.stop()


async def test_failed_slow_frame_does_not_strand_latest_pending_capture(monkeypatch):
    loop = vision.VisionLoop()
    raw, people, processed = [], [], []
    loop.add_camera_callback(raw.append)
    loop.add_callback(people.append)
    entered, release = threading.Event(), threading.Event()

    def detect(_jpeg, frame_id):
        processed.append(frame_id)
        if frame_id == 1:
            entered.set()
            assert release.wait(3)
            raise RuntimeError('first capture failed')
        return {'frame_id': frame_id, 'persons': {'count': 0}, 'faces': {'count': 0}}

    monkeypatch.setattr(vision, 'detect', detect)
    def source(number):
        return str(number).encode(), {'frame_id': number, 'odom_session_id': 'camera', 'captured_at': time.time()}

    try:
        await loop._sample(source(1), wait_detection=False)
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(.001)
        assert entered.is_set()
        for number in range(2, 21):
            await loop._sample(source(number), wait_detection=False)
        worker = loop._lanes['person'].task
        release.set()
        with pytest.raises(RuntimeError, match='first capture failed'):
            await asyncio.wait_for(asyncio.shield(worker), 2)
        assert processed == [1, 20]
        assert len(raw) == 20 and len(people) == 1
        assert people[0]['source_frame_id'] == 20
        assert loop.latest_frame_pair()[1] == b'20'
        assert loop._lanes['person'].pending is None and loop._lanes['person'].task is None
    finally:
        release.set()
        loop.stop()


async def test_static_people_refresh_while_object_model_uses_its_own_budget(pipeline, scheduled, monkeypatch):
    f, objects = pipeline, scheduled
    objects.add('书本')
    monkeypatch.setattr(vision, 'vision_loop', f.loop)
    f.loop.add_camera_callback(objects.adapter.on_camera_frame)
    for now in (100, 101, 102, 103, 110, 129):
        objects.clock.now = now
        await f.sample()
        task = objects.adapter._target_sample_task
        if task is not None:
            await task
    assert len(f.people) == 6
    assert [request[0] for request in objects.requests] == [100]
    objects.clock.now = 130
    await f.sample()
    await objects.adapter._target_sample_task
    assert len(f.people) == 7
    assert [request[0] for request in objects.requests] == [100, 130]


async def test_object_model_can_analyze_a_frame_whose_person_detector_fails(pipeline, scheduled, monkeypatch):
    f, objects = pipeline, scheduled
    objects.add('书本')
    monkeypatch.setattr(vision, 'vision_loop', f.loop)
    f.loop.add_camera_callback(objects.adapter.on_camera_frame)

    def broken(*_args):
        raise RuntimeError('person detector failed')

    monkeypatch.setattr(vision, 'detect', broken)
    with pytest.raises(RuntimeError, match='person detector failed'):
        await f.sample()
    await objects.adapter._target_sample_task
    assert f.people == []
    assert len(objects.requests) == 1
    assert objects.requests[0][1] == f.raw[0]['frame_id']


async def test_explicit_observe_analyzes_static_camera_on_each_request(monkeypatch):
    from cloud.go2.tools import tools
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='一个纸盒')))
    captured = (b'original-camera-jpeg', {'frame_id': 7, 'captured_at': time.time()})
    monkeypatch.setattr(tools, 'go2', SimpleNamespace(capture_perception_snapshot=AsyncMock(return_value=captured)))
    monkeypatch.setattr(tools, 'get_vision_llm', lambda: model)
    assert (await tools.go2_observe('有什么？'))['message'] == '一个纸盒'
    assert (await tools.go2_observe('纸盒是什么颜色？'))['message'] == '一个纸盒'
    assert model.ainvoke.await_count == 2
