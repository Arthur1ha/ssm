"""Bounded, authenticated video-only browser peers fed by the shared camera.

The robot connection remains server-owned. Playback uses decoded video frames,
never the perception JPEG path; aiortc encodes the outbound video track.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from fractions import Fraction
import json
import logging
import math
import os
import time
import uuid

from aiortc import RTCConfiguration, RTCIceGatherer, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc import RTCRtpSender, VideoStreamTrack
from aiortc.mediastreams import MediaStreamError
from aiortc.sdp import SessionDescription
from av import VideoFrame
from av.video.reformatter import VideoReformatter

logger = logging.getLogger(__name__)
NEGOTIATION_TIMEOUT_S = 8.0
UNCONNECTED_TIMEOUT_S = 20.0
MAX_VIEWERS = 4
MAX_OWNER_VIEWERS = 2


class PlaybackError(ValueError):
    def __init__(self, reason, status=503):
        super().__init__(reason)
        self.status = status


def playback_config():
    enabled = os.getenv('GO2_VIDEO_WEBRTC_ENABLED', 'true').strip().lower() in {'1', 'true', 'yes', 'on'}
    raw = os.getenv('GO2_VIDEO_ICE_SERVERS', '').strip()
    try:
        servers = json.loads(raw) if raw else [
            {'urls': server.urls} for server in RTCIceGatherer.getDefaultIceServers()]
        if not isinstance(servers, list) or len(servers) > 8:
            raise ValueError
        normalized = []
        for server in servers:
            if not isinstance(server, dict) or set(server) - {'urls', 'username', 'credential'}:
                raise ValueError
            urls = server.get('urls')
            urls = urls if isinstance(urls, list) else [urls]
            if (not urls or len(urls) > 8 or any(not isinstance(url, str)
                    or len(url) > 2048 or not url.startswith(('stun:', 'stuns:', 'turn:', 'turns:')) for url in urls)):
                raise ValueError
            item = {'urls': urls}
            for key in ('username', 'credential'):
                if key in server:
                    if not isinstance(server[key], str) or len(server[key]) > 4096:
                        raise ValueError
                    item[key] = server[key]
            normalized.append(item)
        width = int(os.getenv('GO2_VIDEO_PLAYBACK_WIDTH', '640'))
        fps = int(os.getenv('GO2_VIDEO_PLAYBACK_FPS', '24'))
        if not 320 <= width <= 1280 or not 5 <= fps <= 30:
            raise ValueError
    except (ValueError, TypeError):
        raise PlaybackError('video_playback_configuration_invalid') from None
    return {'enabled': enabled, 'ice_servers': normalized, 'width': width, 'fps': fps}


def _video_offer(sdp):
    try:
        description = SessionDescription.parse(sdp)
        if (len(description.media) != 1 or description.media[0].kind != 'video'
                or description.media[0].direction != 'recvonly'):
            raise ValueError
    except (ValueError, AssertionError, IndexError, KeyError):
        raise PlaybackError('video_receive_only_offer_required', 422) from None


def _output_frame(source, width, pts):
    """Give each encoder its own frame: encoders may change frame.pict_type."""
    width = min(width, source.width)
    width = max(2, width - width % 2)
    height = max(2, round(source.height * width / source.width) // 2 * 2)
    # Do not share VideoFrame's cached reformatter with simultaneous BGR
    # conversion in the perception branch or with another viewer.
    resized = VideoReformatter().reformat(source, width=width, height=height, format='yuv420p')
    result = VideoFrame(width, height, 'yuv420p')
    for dst, src in zip(result.planes, resized.planes):
        # Plane stride may differ after resizing. Copy rows through ndarray
        # only when allocation alignment differs; normal YUV planes copy once.
        if dst.line_size == src.line_size and dst.buffer_size == src.buffer_size:
            dst.update(src)
        else:
            import numpy as np
            rows = np.frombuffer(src, dtype=np.uint8).reshape(src.height, src.line_size)
            target = np.zeros((dst.height, dst.line_size), dtype=np.uint8)
            target[:, :src.width] = rows[:, :src.width]
            dst.update(target)
    result.pts = pts
    result.time_base = Fraction(1, 90000)
    return result


class CameraPlaybackTrack(VideoStreamTrack):
    def __init__(self, robot, session, *, width=640, fps=24):
        super().__init__()
        self.robot, self.session = robot, session
        self.width, self.fps = width, fps
        self.last_id = None
        self.last_sent = None
        self.origin = None
        self.source_origin = None
        self.last_source_time = None
        self.last_pts = -1
        self.frames_sent = 0

    async def recv(self):
        if self.readyState != 'live' or not self.robot.is_connected or self.robot._odom_session_id != self.session:
            raise MediaStreamError
        if self.last_sent is not None:
            await asyncio.sleep(max(0, 1 / self.fps - (time.monotonic() - self.last_sent)))
        snapshot = await self.robot.wait_for_video_frame(
            after_frame_id=self.last_id, session=self.session, timeout=3.0)
        if snapshot is None or self.readyState != 'live':
            self.stop()
            raise MediaStreamError
        source, meta = snapshot
        received = meta['received_at']
        self.origin = received if self.origin is None else self.origin
        elapsed = received - self.origin
        source_pts, source_base = meta.get('source_pts'), meta.get('source_time_base')
        if (type(source_pts) is int and type(source_base) in (int, float)
                and math.isfinite(source_base) and source_base > 0):
            source_time = source_pts * source_base
            if math.isfinite(source_time) and (self.last_source_time is None or source_time > self.last_source_time):
                if self.source_origin is None:
                    self.source_origin = source_time - elapsed
                elapsed = source_time - self.source_origin
                self.last_source_time = source_time
        pts = max(self.last_pts + 1, round(elapsed * 90000))
        result = await asyncio.to_thread(_output_frame, source, self.width, pts)
        if (self.readyState != 'live' or not self.robot.is_connected
                or self.robot._odom_session_id != self.session or time.monotonic() - received > 3.0):
            self.stop()
            raise MediaStreamError
        self.last_id, self.last_pts = meta['frame_id'], pts
        self.last_sent = time.monotonic()
        self.frames_sent += 1
        return result


@dataclass
class Viewer:
    id: str
    robot: object
    camera_session: str
    owner: str
    login_owner: str
    authorization: dict
    peer: object
    track: CameraPlaybackTrack
    created_at: float
    watcher: asyncio.Task | None = None
    closing: asyncio.Task | None = None
    connected: bool = False
    retired: bool = False


class PlaybackViewers:
    def __init__(self, *, peer_factory=RTCPeerConnection):
        self.viewers: dict[str, Viewer] = {}
        self.peer_factory = peer_factory

    @staticmethod
    def _current(viewer):
        return (not viewer.retired and viewer.robot.is_connected
                and viewer.robot._odom_session_id == viewer.camera_session
                and viewer.authorization['expires_at'] > time.time())

    async def _watch(self, viewer):
        from cloud.api.auth import session_is_active
        try:
            while self._current(viewer):
                if (not viewer.connected and time.monotonic() - viewer.created_at > UNCONNECTED_TIMEOUT_S):
                    break
                if not await asyncio.to_thread(session_is_active, viewer.authorization):
                    break
                await asyncio.sleep(1)
        finally:
            await self.close(viewer.id)

    async def create_answer(self, robot, session, sdp):
        _video_offer(sdp)
        config = playback_config()
        if not config['enabled'] or not robot.is_connected:
            raise PlaybackError('video_playback_unavailable')
        owner = session['session_id']
        if (len(self.viewers) >= MAX_VIEWERS
                or sum(item.owner == owner for item in self.viewers.values()) >= MAX_OWNER_VIEWERS):
            raise PlaybackError('video_viewer_limit', 429)
        authorization = {key: session[key] for key in ('actor', 'expires_at', 'invite_version') if key in session}
        peer = self.peer_factory(RTCConfiguration(iceServers=[RTCIceServer(**server) for server in config['ice_servers']]))
        track = CameraPlaybackTrack(robot, robot._odom_session_id, width=config['width'], fps=config['fps'])
        viewer = Viewer(uuid.uuid4().hex, robot, robot._odom_session_id, owner,
                        session.get('login_session_id', owner), authorization, peer, track, time.monotonic())
        self.viewers[viewer.id] = viewer

        @peer.on('connectionstatechange')
        async def changed():
            if peer.connectionState == 'connected':
                viewer.connected = True
            elif peer.connectionState in {'failed', 'closed', 'disconnected'}:
                await self.close(viewer.id)

        @track.on('ended')
        def ended():
            if not viewer.retired:
                self.retire(viewer)

        viewer.watcher = asyncio.create_task(self._watch(viewer), name='go2-video-viewer-watch')
        try:
            async with asyncio.timeout(NEGOTIATION_TIMEOUT_S):
                await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type='offer'))
                peer.addTrack(track)
                for transceiver in peer.getTransceivers():
                    transceiver.direction = 'sendonly'
                    codecs = RTCRtpSender.getCapabilities('video').codecs
                    transceiver.setCodecPreferences(sorted(codecs, key=lambda codec: codec.mimeType.lower() != 'video/h264'))
                await peer.setLocalDescription(await peer.createAnswer())
            if not self._current(viewer):
                raise PlaybackError('video_camera_session_changed')
            return {'viewer_id': viewer.id, 'sdp': peer.localDescription.sdp, 'type': 'answer'}
        except BaseException:
            await self.close(viewer.id)
            raise

    def retire(self, viewer):
        if viewer.closing is not None:
            return viewer.closing
        viewer.retired = True
        viewer.track.stop()
        if viewer.watcher is not None and viewer.watcher is not asyncio.current_task():
            viewer.watcher.cancel()

        async def finish():
            try:
                await viewer.peer.close()
            finally:
                if self.viewers.get(viewer.id) is viewer:
                    self.viewers.pop(viewer.id, None)
        viewer.closing = asyncio.create_task(finish(), name='go2-video-viewer-close')
        viewer.closing.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        return viewer.closing

    async def close(self, viewer_id, *, owner=None):
        viewer = self.viewers.get(viewer_id)
        if viewer is None:
            return
        if owner is not None and owner != viewer.owner:
            raise PlaybackError('video_viewer_not_found', 404)
        task = self.retire(viewer)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        except TimeoutError:
            logger.warning('Video viewer close is still in progress')

    def close_owner_soon(self, owner):
        for viewer in tuple(self.viewers.values()):
            if owner in (viewer.owner, viewer.login_owner):
                self.retire(viewer)

    async def close_robot(self, robot, *, session=None):
        await asyncio.gather(*(self.close(viewer.id) for viewer in tuple(self.viewers.values())
                              if viewer.robot is robot and (session is None or viewer.camera_session == session)))

    async def close_all(self):
        await asyncio.gather(*(self.close(viewer.id) for viewer in tuple(self.viewers.values())))


playback_viewers = PlaybackViewers()
