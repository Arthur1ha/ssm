"""HD stills are shared perception evidence, independent of low-res playback."""
import asyncio
import io
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image
import pytest

from cloud.go2.connection import video, video_probe
from cloud.go2.connection.frames import FrameSample
from cloud.go2.perception import vision


def still(color='green', *, age=0):
    data = io.BytesIO()
    Image.new('RGB', (1920, 1080), color).save(data, format='JPEG')
    return video_probe.CameraImage(data.getvalue(), 1920, 1080, 'JPEG',
        time.monotonic() - age, time.time() - age, time.monotonic())


@pytest.fixture
def camera(monkeypatch):
    monkeypatch.delenv('GO2_PERCEPTION_IMAGE_SOURCE', raising=False)
    monkeypatch.setattr(video, 'PERCEPTION_SAMPLE_INTERVAL_S', 0)
    robot = video.Go2Video()
    robot.is_connected = True
    robot._conn = object()
    robot._odom_session_id = 'camera'
    robot._latest_sample = FrameSample(SimpleNamespace(width=640, height=360),
        {'width': 640, 'height': 360, 'frame_id': 100, 'odom_session_id': 'camera',
         'captured_at': time.time(), 'received_at': time.monotonic()})
    return robot


async def test_default_hd_source_and_scene_snapshot_preserve_original_jpeg(camera, monkeypatch):
    image = still()
    read = AsyncMock(return_value=image)
    monkeypatch.setattr(video_probe, 'read_camera_image', read)
    sample = await camera.capture_perception_sample()
    assert sample.jpeg() is image.jpeg
    assert sample.image().shape == (1080, 1920, 3)
    assert sample.metadata['image_source'] == 'videohub'
    assert sample.metadata['timestamp_source'] == 'request_start'
    assert sample.metadata['received_at'] == image.request_started_at
    jpeg, meta = await camera.capture_perception_snapshot()
    assert jpeg is image.jpeg and meta['frame_id'] == sample.metadata['frame_id']
    assert camera.latest_frame_sample().metadata['width'] == 640


async def test_multiple_recognizers_share_one_request_and_cancellation_is_isolated(camera, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()
    async def capture(_robot):
        entered.set()
        await finish.wait()
        return still()
    read = AsyncMock(side_effect=capture)
    monkeypatch.setattr(video_probe, 'read_camera_image', read)
    first = asyncio.create_task(camera.capture_perception_sample())
    await entered.wait()
    second = asyncio.create_task(camera.capture_perception_sample())
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    finish.set()
    assert (await second).metadata['width'] == 1920
    assert read.await_count == 1 and camera._perception_task is None


async def test_repeated_image_never_renews_capture_identity_or_timestamp(camera, monkeypatch):
    image, other = still(), still('blue')
    read = AsyncMock(side_effect=[image, image, other])
    monkeypatch.setattr(video_probe, 'read_camera_image', read)
    first = await camera.capture_perception_sample()
    duplicate = await camera.capture_perception_sample()
    assert duplicate is first and duplicate.metadata == first.metadata
    newer = await camera.capture_perception_sample()
    assert newer.metadata['frame_id'] == first.metadata['frame_id'] + 1
    # An expired copy cannot become fresh just because another RPC returns it.
    camera._perception_sample = FrameSample(None,
        {**newer.metadata, 'received_at': time.monotonic()-10}, jpeg=other.jpeg)
    read.side_effect = None
    read.return_value = other
    assert await camera.capture_perception_sample() is None


@pytest.mark.parametrize('failure', ['timeout', 'stale'])
async def test_unavailable_hd_never_silently_falls_back_to_640(camera, monkeypatch, failure):
    read = AsyncMock(return_value=still(age=10)) if failure == 'stale' else AsyncMock(
        side_effect=video_probe.CameraImageUnavailable('timeout'))
    monkeypatch.setattr(video_probe, 'read_camera_image', read)
    assert await camera.capture_perception_snapshot() is None
    assert camera.latest_frame_sample() is not None
    assert camera.perception_image_diagnostics()['status'] == failure


async def test_retired_connection_cannot_publish_late_hd_sample(camera, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()
    async def capture(_robot):
        entered.set()
        await finish.wait()
        return still()
    monkeypatch.setattr(video_probe, 'read_camera_image', capture)
    pending = asyncio.create_task(camera.capture_perception_sample())
    await entered.wait()
    camera._odom_session_id = 'replacement'
    finish.set()
    assert await pending is None and camera._perception_sample is None


async def test_async_sampler_delivers_same_decoded_hd_image_to_person_and_motion(camera, monkeypatch):
    image = still()
    monkeypatch.setattr(video_probe, 'read_camera_image', AsyncMock(return_value=image))
    people_images, motion_images, facts = [], [], []
    delivered, person_delivered = asyncio.Event(), asyncio.Event()
    def detect(array, frame_id):
        people_images.append(array)
        return {'frame_id': frame_id, 'persons': {'detected': False, 'count': 0},
                'faces': {'detected': False, 'count': 0, 'boxes': []}}
    def analyze(array, frame, event):
        motion_images.append(array)
        return {**frame, 'observations': {event: None}, 'events': []}
    monkeypatch.setattr(vision, 'detect', detect)
    monkeypatch.setattr(vision, '_goal_revision', lambda: 1)
    monkeypatch.setattr(vision, 'motion_detector', SimpleNamespace(
        analyze_gesture=lambda array, frame: analyze(array, frame, 'vision.hand_gesture'),
        analyze_posture=lambda array, frame: analyze(array, frame, 'vision.body_posture'),
        reset=lambda: None))
    loop = vision.VisionLoop()
    loop.add_callback(lambda _: person_delivered.set())
    def on_motion(fact):
        facts.append(fact)
        if len(facts) == 2:
            delivered.set()
    loop.add_motion_callback(on_motion)
    loop.start(camera.capture_perception_sample)
    sampler = loop._task
    try:
        await asyncio.wait_for(asyncio.gather(delivered.wait(), person_delivered.wait()), 3)
        assert len(motion_images) == 2
        assert all(array is people_images[0] for array in motion_images)
        assert motion_images[0].shape == (1080, 1920, 3)
        assert facts[0]['width'] == 1920 and facts[0]['height'] == 1080
        assert facts[0]['image_source'] == 'videohub'
    finally:
        loop.stop()
        await asyncio.gather(sampler, return_exceptions=True)
        await loop.wait_idle()
