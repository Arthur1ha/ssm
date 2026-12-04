"""Shared raw camera samples, bounded conversion and retired-session evidence."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import io
import threading
import time
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from cloud.go2.connection.frames import FrameSample
from cloud.go2.connection.video import Go2Video, MAX_SNAPSHOT_JOBS


def camera():
    robot = Go2Video()
    robot.is_connected = True
    robot._odom_session_id = 'camera-a'
    return robot


def sample(number=1, *, age=0, converter=None):
    frame = SimpleNamespace(width=64, height=36, pts=number * 3000, time_base=Fraction(1, 90000),
                            to_ndarray=converter or (lambda **_kwargs: np.zeros((36, 64, 3), dtype=np.uint8)))
    return FrameSample(frame, {'frame_id': number, 'odom_session_id': 'camera-a',
                              'captured_at': time.time() - age, 'received_at': time.monotonic() - age,
                              'width': 64, 'height': 36, 'pose_at_capture': {'x': 1}})


def install(robot, value):
    robot._latest_sample = value
    robot._frame_samples[value.metadata['frame_id']] = value
    robot._latest_frame_meta = value.metadata
    robot._get_frame_event().set()


async def wait_started(event):
    async with asyncio.timeout(2):
        while not event.is_set():
            await asyncio.sleep(.001)


def test_shared_readonly_image_and_both_jpeg_profiles_convert_raw_only_once():
    calls = []
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    def convert(**kwargs):
        calls.append(kwargs)
        return image
    value = sample(converter=convert)
    with ThreadPoolExecutor(max_workers=4) as workers:
        outputs = list(workers.map(lambda _: value.jpeg(), range(8)))
    preview = value.jpeg(preview=True)
    assert calls == [{'format': 'bgr24'}]
    assert all(output is outputs[0] for output in outputs)
    assert Image.open(io.BytesIO(outputs[0])).size == (1280, 720)
    assert Image.open(io.BytesIO(preview)).size == (640, 360)
    assert value.image() is image
    with pytest.raises(ValueError):
        value.image()[0, 0, 0] = 3
    metadata = value.metadata
    metadata['pose_at_capture']['x'] = 99
    assert value.metadata['pose_at_capture']['x'] == 1


@pytest.mark.asyncio
async def test_video_forwarding_never_builds_images_and_waiters_wake_on_new_frames():
    robot = camera()
    calls = []
    value = sample(converter=lambda **_kwargs: calls.append(1))
    install(robot, value)
    assert robot.latest_video_snapshot()[0] is value.video_frame
    assert calls == []
    waiting = asyncio.create_task(robot.wait_for_video_frame(after_frame_id=1, session='camera-a'))
    await asyncio.sleep(0)
    assert not waiting.done()
    install(robot, sample(2))
    received = await asyncio.wait_for(waiting, 1)
    assert received[1]['frame_id'] == 2
    assert calls == []
    assert await robot.wait_for_video_frame(after_frame_id=2, timeout=.01) is None
    waiting = asyncio.create_task(robot.wait_for_video_frame(after_frame_id=2))
    await asyncio.sleep(0)
    await robot._stop_video()
    assert await asyncio.wait_for(waiting, 1) is None


@pytest.mark.asyncio
async def test_cancelled_snapshot_waiter_does_not_cancel_shared_single_conversion():
    robot = camera()
    started, release = threading.Event(), threading.Event()
    calls = []
    def convert(**_kwargs):
        calls.append(1)
        started.set()
        assert release.wait(2)
        return np.zeros((36, 64, 3), dtype=np.uint8)
    install(robot, sample(converter=convert))
    first = asyncio.create_task(robot.frame_snapshot())
    second = asyncio.create_task(robot.frame_snapshot())
    try:
        await wait_started(started)
        assert len(robot._snapshot_jobs) == 1
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        result = await asyncio.wait_for(second, 1)
        assert result[1]['frame_id'] == 1 and result[0].startswith(b'\xff\xd8')
        assert calls == [1]
    finally:
        release.set()
        await asyncio.gather(first, second, return_exceptions=True)


@pytest.mark.asyncio
async def test_snapshot_concurrency_stays_bounded_while_new_frames_arrive():
    robot = camera()
    started, release = threading.Event(), threading.Event()
    def convert(**_kwargs):
        started.set()
        assert release.wait(2)
        return np.zeros((36, 64, 3), dtype=np.uint8)
    waiters = []
    try:
        for number in range(MAX_SNAPSHOT_JOBS):
            install(robot, sample(number + 1, converter=convert))
            waiters.append(asyncio.create_task(robot.frame_snapshot()))
            await asyncio.sleep(.002)
        await wait_started(started)
        assert len(robot._snapshot_jobs) == MAX_SNAPSHOT_JOBS
        install(robot, sample(99))
        assert await robot.frame_snapshot() is None
        assert robot.latest_video_snapshot()[1]['frame_id'] == 99
        release.set()
        assert all(result is not None for result in await asyncio.gather(*waiters))
    finally:
        release.set()
        await asyncio.gather(*waiters, return_exceptions=True)


@pytest.mark.asyncio
async def test_retired_or_expired_snapshot_never_becomes_fresh_evidence():
    robot = camera()
    started, release = threading.Event(), threading.Event()
    def convert(**_kwargs):
        started.set()
        assert release.wait(2)
        return np.zeros((36, 64, 3), dtype=np.uint8)
    install(robot, sample(converter=convert))
    converting = asyncio.create_task(robot.frame_snapshot())
    try:
        await wait_started(started)
        robot._odom_session_id = 'camera-b'
        release.set()
        assert await asyncio.wait_for(converting, 1) is None
        assert robot.latest_video_snapshot() is None
        assert robot._latest_frame is None
        robot._odom_session_id = 'camera-a'
        install(robot, sample(2, age=10, converter=lambda **_kwargs: pytest.fail('Stale data must not be converted')))
        assert await robot.frame_snapshot() is None
    finally:
        release.set()
        await asyncio.gather(converting, return_exceptions=True)


@pytest.mark.asyncio
async def test_stop_keeps_inflight_workers_counted_until_they_finish():
    robot = camera()
    started, release = threading.Event(), threading.Event()
    def convert(**_kwargs):
        started.set()
        assert release.wait(2)
        return np.zeros((36, 64, 3), dtype=np.uint8)
    install(robot, sample(converter=convert))
    converting = asyncio.create_task(robot.frame_snapshot())
    try:
        await wait_started(started)
        await robot._stop_video()
        assert len(robot._snapshot_jobs) == 1
        release.set()
        assert await converting is None
        await asyncio.sleep(0)
        assert robot._snapshot_jobs == {}
    finally:
        release.set()
        await asyncio.gather(converting, return_exceptions=True)
