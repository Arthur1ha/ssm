"""Same-origin, bounded JPEG playback through HTTP tunnels.

One image is in flight per viewer. A browser paint acknowledgment permits the
next latest-frame read; no historical camera queue or robot command is exposed.
"""
import asyncio
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, WebSocket, WebSocketDisconnect

from cloud.api.auth import require_session, session_is_active
from cloud.go2.connection.video import ENCODE_INTERVAL_S

_viewers = {}
MAX_VIEWERS = 4
MAX_OWNER_VIEWERS = 2


async def _session_active(session):
    # Admin validity is an in-memory expiry check. Routing it twice per image
    # through the inference worker pool adds queue latency to every frame.
    if session.get('actor') == 'admin':
        return session_is_active(session)
    return await asyncio.to_thread(session_is_active, session)


async def stream_camera_images(socket: WebSocket, robot):
    origin = urlsplit(socket.headers.get('origin', ''))
    if origin.scheme not in {'http', 'https'} or origin.netloc != socket.headers.get('host'):
        await socket.close(code=1008)
        return
    try:
        session = await require_session(socket)
    except HTTPException:
        await socket.close(code=1008)
        return
    owner = session.get('login_session_id', session['session_id'])
    if (not robot.is_connected or len(_viewers) >= MAX_VIEWERS
            or sum(value == owner for value in _viewers.values()) >= MAX_OWNER_VIEWERS):
        await socket.close(code=1013)
        return
    key = object()
    _viewers[key] = owner
    camera_session = robot._odom_session_id
    previous = None
    try:
        await socket.accept()
        while (robot.is_connected and robot._odom_session_id == camera_session
               and await _session_active(session)):
            cycle_started = time.monotonic()
            snapshot = await robot.wait_for_video_frame(
                after_frame_id=previous, session=camera_session, timeout=3.)
            if snapshot is None:
                break
            previous = snapshot[1]['frame_id']
            image = await robot.frame_snapshot(preview=True, frame_id=previous)
            if image is None:
                continue  # Evicted/expired while encoding; choose a newer frame.
            if (not robot.is_connected or robot._odom_session_id != camera_session
                    or not await _session_active(session)):
                break
            async with asyncio.timeout(8.):
                await socket.send_bytes(image[0])
                if await socket.receive_text() != 'next':
                    break
            await asyncio.sleep(max(0, ENCODE_INTERVAL_S - (time.monotonic() - cycle_started)))
    except (WebSocketDisconnect, TimeoutError, RuntimeError):
        pass
    finally:
        _viewers.pop(key, None)
        try:
            await socket.close()
        except (WebSocketDisconnect, RuntimeError):
            pass
