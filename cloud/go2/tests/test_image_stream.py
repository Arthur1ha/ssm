"""Tunnel playback never queues history, changes goals or executes actions."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from cloud.go2.connection import image_stream as stream


@pytest.fixture
def viewer(monkeypatch):
    socket = SimpleNamespace(headers={'origin': 'https://space.test', 'host': 'space.test'},
        accept=AsyncMock(), close=AsyncMock(), send_bytes=AsyncMock())
    robot = SimpleNamespace(is_connected=True, _odom_session_id='camera',
        wait_for_video_frame=AsyncMock(return_value=(None, {'frame_id': 1})),
        frame_snapshot=AsyncMock(return_value=(b'jpeg', {})))
    monkeypatch.setattr(stream, 'require_session', AsyncMock(return_value={'session_id': 'viewer'}))
    monkeypatch.setattr(stream, 'session_is_active', lambda _: True)
    monkeypatch.setattr(stream, 'ENCODE_INTERVAL_S', 0)
    return socket, robot


async def test_waits_for_paint_before_reading_newest_frame(viewer):
    socket, robot = viewer
    painted = asyncio.Event()
    async def ack():
        await painted.wait()
        return 'next'
    socket.receive_text = ack
    task = asyncio.create_task(stream.stream_camera_images(socket, robot))
    while not socket.send_bytes.called:
        await asyncio.sleep(.001)
    assert robot.wait_for_video_frame.await_count == 1
    # Frames advance while the browser is busy. Only the newest is read after
    # its acknowledgment, and an old camera cannot continue this viewer.
    robot.wait_for_video_frame.return_value = (None, {'frame_id': 9})
    painted.set()
    while robot.frame_snapshot.await_count < 2:
        await asyncio.sleep(.001)
    assert robot.frame_snapshot.call_args.kwargs['frame_id'] == 9
    robot._odom_session_id = 'new-camera'
    await asyncio.wait_for(task, 1)
    assert not stream._viewers


@pytest.mark.parametrize('failure', ['origin', 'cookie', 'offline', 'revoked', 'limit'])
async def test_denies_foreign_origin_missing_session_and_revoked_viewers(viewer, monkeypatch, failure):
    socket, robot = viewer
    if failure == 'origin':
        socket.headers['origin'] = 'https://foreign.test'
    elif failure == 'cookie':
        monkeypatch.setattr(stream, 'require_session', AsyncMock(side_effect=HTTPException(401)))
    elif failure == 'offline':
        robot.is_connected = False
    elif failure == 'revoked':
        monkeypatch.setattr(stream, 'session_is_active', lambda _: False)
    else:
        monkeypatch.setattr(stream, 'MAX_VIEWERS', 0)
    await stream.stream_camera_images(socket, robot)
    assert not socket.send_bytes.called and socket.close.called
    assert not stream._viewers


async def test_camera_retired_during_conversion_cannot_send_frame(viewer):
    socket, robot = viewer
    async def convert(**kwargs):
        robot._odom_session_id = 'new-camera'
        return b'old-jpeg', {}
    robot.frame_snapshot.side_effect = convert
    await stream.stream_camera_images(socket, robot)
    assert not socket.send_bytes.called and not stream._viewers


async def test_admin_expiry_check_does_not_wait_in_inference_thread_pool(monkeypatch):
    import time
    from cloud.api.auth import session_is_active
    monkeypatch.setattr(stream, 'session_is_active', session_is_active)
    async def blocked(*args):
        pytest.fail('In-memory administrator expiry check queued behind native inference')
    monkeypatch.setattr(stream.asyncio, 'to_thread', blocked)
    assert await stream._session_active({'actor': 'admin', 'expires_at': time.time()+10})
    assert not await stream._session_active({'actor': 'admin', 'expires_at': time.time()-1})


@pytest.fixture
def browser_app(monkeypatch):
    from fastapi import FastAPI
    from cloud.api import intents
    from cloud.go2 import router
    monkeypatch.setenv('SSM_SESSION_SECRET', 'image-stream-test-session-secret' * 3)
    monkeypatch.setattr(intents, 'schedule_session_cleanup', lambda _: None)
    robot = SimpleNamespace(is_connected=True, _odom_session_id='camera',
        wait_for_video_frame=AsyncMock(return_value=(None, {'frame_id': 1})),
        frame_snapshot=AsyncMock(return_value=(b'jpeg', {})))
    monkeypatch.setattr(router, 'go2', robot)
    app = FastAPI()
    app.include_router(router.router)
    return app, robot


def test_real_route_accepts_signed_cookie_and_origin_then_retires_camera(browser_app):
    from fastapi.testclient import TestClient
    from cloud.api import auth
    app, robot = browser_app
    cookie = auth.encode_session(auth.new_session('admin'))
    with TestClient(app) as client:
        with client.websocket_connect('/api/go2/video/frames', headers={
                'origin': 'http://testserver', 'cookie': f'{auth.SESSION_COOKIE}={cookie}'}) as socket:
            assert socket.receive_bytes() == b'jpeg'
            robot.is_connected = False
            socket.send_text('next')
            assert socket.receive()['type'] == 'websocket.close'
    assert not stream._viewers


def test_real_route_denies_missing_cookie(browser_app):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    app, robot = browser_app
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/api/go2/video/frames', headers={'origin': 'http://testserver'}):
                pass
    assert not robot.frame_snapshot.called
