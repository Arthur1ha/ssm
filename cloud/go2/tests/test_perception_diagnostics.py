"""Inspect original inference evidence without capturing or dispatching work."""

import json
import time
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from cloud.go2 import router
from cloud.go2.perception.vision import VisionLoop

HAND = 'vision.hand_gesture'
BODY = 'vision.body_posture'


@pytest.fixture
def evidence(monkeypatch):
    loop = VisionLoop()
    frame = {'frame_id': 1, 'source_frame_id': 10, 'ts': time.time(),
             'camera_session_id': 'camera', 'goal_revision': 7,
             'image_source': 'videohub', 'width': 1920, 'height': 1080}
    loop._frames[1] = b'exact-hand-image'
    loop._frames[2] = b'newer-body-image'
    loop.latest_motion = {
        'observation_frames': {HAND: frame, BODY: {**frame, 'frame_id': 2}},
        'observations': {HAND: None, BODY: {'body': 'standing'}},
        'diagnostics': {HAND: {'category': 'None', 'score': .7}},
    }
    robot = SimpleNamespace(is_connected=True, _odom_session_id='camera')
    goals = SimpleNamespace(is_current=lambda revision: revision == 7)
    monkeypatch.setattr(router, 'vision_loop', loop)
    monkeypatch.setattr(router, 'go2', robot)
    monkeypatch.setattr('cloud.space.user_goals.get_goal_registry', lambda: goals)
    return loop, frame, robot


async def test_frame_and_classification_share_exact_branch_evidence(evidence):
    _, frame, _ = evidence
    response = await router.go2_perception_frame()
    assert response.body == b'exact-hand-image'
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['x-frame-source'] == 'videohub'
    metadata = json.loads(response.headers['x-perception-evidence'])
    assert metadata['frame'] == frame
    assert metadata['diagnostics'] == {'category': 'None', 'score': .7}
    assert metadata['observation'] is None
    body = await router.go2_perception_frame(observation_id=BODY)
    assert body.body == b'newer-body-image'


@pytest.mark.parametrize('invalid', ['stale', 'session', 'offline', 'goal', 'evicted', 'missing_id'])
async def test_invalid_evidence_never_returns_a_different_newer_image(evidence, invalid):
    loop, frame, robot = evidence
    if invalid == 'stale':
        frame['ts'] -= 10
    elif invalid == 'session':
        robot._odom_session_id = 'replacement'
    elif invalid == 'offline':
        robot.is_connected = False
    elif invalid == 'goal':
        frame['goal_revision'] = 6
    elif invalid == 'evicted':
        del loop._frames[1]
    else:
        del frame['frame_id']
    with pytest.raises(HTTPException) as error:
        await router.go2_perception_frame()
    assert error.value.status_code == 503


async def test_connection_change_during_encoding_retires_the_image(evidence, monkeypatch):
    loop, _, robot = evidence
    loop._frames[1] = SimpleNamespace(jpeg=lambda: b'old-camera')

    async def encode(callback):
        robot._odom_session_id = 'replacement'
        return callback()

    monkeypatch.setattr('cloud.go2.perception.vision.image_work', encode)
    with pytest.raises(HTTPException) as error:
        await router.go2_perception_frame()
    assert error.value.status_code == 503


def test_frame_read_requires_existing_authentication(evidence):
    app = FastAPI()
    app.include_router(router.router)
    with TestClient(app) as client:
        response = client.get('/api/go2/diagnostics/perception/frame')
    assert response.status_code == 401


def test_fresh_branch_images_remain_bounded_and_expired_evidence_is_released(evidence):
    loop, frame, _ = evidence
    for frame_id in range(3, 30):
        loop._frames[frame_id] = str(frame_id).encode()
        loop._trim_frames()
    assert loop.get_frame(1) == b'exact-hand-image'
    assert loop.get_frame(2) == b'newer-body-image'
    assert len(loop._frames) <= 3
    frame['ts'] -= 10
    loop.latest_motion['observation_frames'][BODY]['ts'] -= 10
    for frame_id in range(30, 33):
        loop._frames[frame_id] = b'new-capture'
        loop._trim_frames()
    assert loop.get_frame_sample(1) is None
    loop.stop()
    assert not loop._frames
