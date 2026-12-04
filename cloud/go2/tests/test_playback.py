"""Video-only peers, bounded lifecycle and browser authentication; no robot I/O."""
import asyncio
from fractions import Fraction
import time
from types import SimpleNamespace

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import VideoFrame
from fastapi import FastAPI
import httpx
import pytest

from cloud.go2.connection import playback
from cloud.go2.connection.video import Go2Video

OFFER = ('v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
         'm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 0.0.0.0\r\n'
         'a=mid:0\r\na=recvonly\r\na=rtpmap:96 VP8/90000\r\n')


class Peer:
    def __init__(self, configuration):
        self.configuration = configuration
        self.events = {}
        self.connectionState = 'new'
        self.closed = 0
        self.tracks = []
        self.transceiver = SimpleNamespace(direction='recvonly', setCodecPreferences=lambda codecs: None)

    def on(self, event):
        return lambda callback: self.events.setdefault(event, callback)

    async def setRemoteDescription(self, description):
        self.remoteDescription = description

    def addTrack(self, track):
        self.tracks.append(track)

    def getTransceivers(self):
        return [self.transceiver]

    async def createAnswer(self):
        return RTCSessionDescription('answer-sdp', 'answer')

    async def setLocalDescription(self, description):
        self.localDescription = description

    async def close(self):
        self.closed += 1
        self.connectionState = 'closed'


@pytest.fixture
async def viewers(monkeypatch):
    monkeypatch.setenv('GO2_VIDEO_ICE_SERVERS', '[]')
    monkeypatch.setenv('GO2_VIDEO_WEBRTC_ENABLED', 'true')
    manager = playback.PlaybackViewers(peer_factory=Peer)
    yield manager
    await manager.close_all()


def authorization(owner='viewer'):
    return {'session_id': owner, 'actor': 'admin', 'expires_at': time.time() + 300}


def camera():
    return SimpleNamespace(is_connected=True, _odom_session_id='camera-a')


async def test_offer_is_video_only_and_does_not_create_robot_connection(viewers):
    robot = camera()
    answer = await viewers.create_answer(robot, authorization(), OFFER)
    item = viewers.viewers[answer['viewer_id']]
    assert answer['type'] == 'answer' and answer['sdp'] == 'answer-sdp'
    assert len(item.peer.tracks) == 1 and item.track.kind == 'video'
    assert item.peer.transceiver.direction == 'sendonly'
    assert item.robot is robot and item.camera_session == 'camera-a'


async def test_h264_preference_is_applied_during_real_offer_negotiation(monkeypatch):
    from aiortc.sdp import SessionDescription
    monkeypatch.setenv('GO2_VIDEO_ICE_SERVERS', '[]')
    monkeypatch.setenv('GO2_VIDEO_WEBRTC_ENABLED', 'true')
    client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    client.addTransceiver('video', direction='recvonly')
    manager = playback.PlaybackViewers()
    try:
        await client.setLocalDescription(await client.createOffer())
        answer = await manager.create_answer(camera(), authorization(), client.localDescription.sdp)
        video = SessionDescription.parse(answer['sdp']).media[0]
        assert video.rtp.codecs[0].mimeType.lower() == 'video/h264'
        assert any(codec.mimeType.lower() == 'video/vp8' for codec in video.rtp.codecs)
    finally:
        await manager.close_all()
        await client.close()


@pytest.mark.parametrize('sdp', [OFFER.replace('recvonly', 'sendrecv'),
                                 OFFER.replace('m=video', 'm=audio'),
                                 OFFER + 'm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n',
                                 'invalid-sdp'])
async def test_browser_cannot_upload_media_or_open_robot_data_channel(viewers, sdp):
    with pytest.raises(playback.PlaybackError) as exc:
        await viewers.create_answer(camera(), authorization(), sdp)
    assert exc.value.status == 422 and not viewers.viewers


async def test_foreign_owner_cannot_close_peer_and_repeated_close_is_safe(viewers):
    answer = await viewers.create_answer(camera(), authorization(), OFFER)
    item = viewers.viewers[answer['viewer_id']]
    with pytest.raises(playback.PlaybackError) as exc:
        await viewers.close(item.id, owner='another-login')
    assert exc.value.status == 404 and item.peer.closed == 0
    await asyncio.gather(viewers.close(item.id, owner='viewer'), viewers.close(item.id, owner='viewer'))
    assert item.peer.closed == 1 and not viewers.viewers


async def test_viewers_are_bounded_and_limits_release_after_close(viewers):
    robot = camera()
    for _ in range(playback.MAX_OWNER_VIEWERS):
        await viewers.create_answer(robot, authorization(), OFFER)
    with pytest.raises(playback.PlaybackError) as exc:
        await viewers.create_answer(robot, authorization(), OFFER)
    assert exc.value.status == 429
    await viewers.close_all()
    assert not viewers.viewers
    await viewers.create_answer(robot, authorization(), OFFER)


async def test_cancelled_negotiation_and_timeout_close_allocated_peer(viewers, monkeypatch):
    entered = asyncio.Event()
    async def blocked(self, description):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(Peer, 'setRemoteDescription', blocked)
    pending = asyncio.create_task(viewers.create_answer(camera(), authorization(), OFFER))
    await entered.wait()
    item = next(iter(viewers.viewers.values()))
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert item.peer.closed == 1 and not viewers.viewers
    monkeypatch.setattr(playback, 'NEGOTIATION_TIMEOUT_S', .02)
    with pytest.raises(TimeoutError):
        await viewers.create_answer(camera(), authorization(), OFFER)
    assert not viewers.viewers


async def test_expired_unconnected_and_retired_camera_viewers_close(viewers, monkeypatch):
    robot = camera()
    answer = await viewers.create_answer(robot, authorization(), OFFER)
    item = viewers.viewers[answer['viewer_id']]
    robot._odom_session_id = 'camera-b'
    await asyncio.wait_for(item.watcher, 2)
    assert item.peer.closed == 1 and not viewers.viewers
    monkeypatch.setattr(playback, 'UNCONNECTED_TIMEOUT_S', -.01)
    answer = await viewers.create_answer(robot, authorization(), OFFER)
    unconnected = viewers.viewers[answer['viewer_id']]
    await asyncio.wait_for(unconnected.watcher, 2)
    assert unconnected.peer.closed == 1 and not viewers.viewers
    await viewers.close_all()


async def test_owner_cleanup_and_old_camera_cleanup_do_not_close_new_session(viewers):
    robot = camera()
    a = await viewers.create_answer(robot, authorization('first'), OFFER)
    robot._odom_session_id = 'camera-b'
    b = await viewers.create_answer(robot, authorization('second'), OFFER)
    await viewers.close_robot(robot, session='camera-a')
    assert a['viewer_id'] not in viewers.viewers and b['viewer_id'] in viewers.viewers
    viewers.close_owner_soon('second')
    await viewers.close_all()
    assert not viewers.viewers


@pytest.mark.parametrize('source_step', [6000, 60])
async def test_video_track_copies_frame_without_jpeg_and_rejects_old_session(source_step):
    source = VideoFrame(1280, 720, 'yuv420p')
    source.pts, source.time_base = 3000, Fraction(1, 90000)
    robot = camera()
    count = 0
    async def wait(**kwargs):
        nonlocal count
        count += 1
        return source, {'frame_id': count, 'received_at': time.monotonic(),
                        'source_pts': count * source_step, 'source_time_base': 1 / 90000}
    robot.wait_for_video_frame = wait
    track = playback.CameraPlaybackTrack(robot, 'camera-a')
    first, second = await track.recv(), await track.recv()
    assert (first.width, first.height) == (1280, 720)
    assert first is not source and first is not second
    assert second.pts - first.pts >= 90000 / track.fps * .95
    assert source.pts == 3000, 'Playback cannot rewrite the original camera observation'
    robot._odom_session_id = 'camera-b'
    from aiortc.mediastreams import MediaStreamError
    with pytest.raises(MediaStreamError):
        await track.recv()
    track.stop()


def test_playback_defaults_preserve_720p_and_explicit_budget_still_downscales(monkeypatch):
    monkeypatch.delenv('GO2_VIDEO_PLAYBACK_WIDTH', raising=False)
    assert playback.playback_config()['width'] == 1280
    source = VideoFrame(1280, 720, 'yuv420p')
    full = playback._output_frame(source, playback.playback_config()['width'], 0)
    assert (full.width, full.height) == (1280, 720)
    monkeypatch.setenv('GO2_VIDEO_PLAYBACK_WIDTH', '640')
    small = playback._output_frame(source, playback.playback_config()['width'], 0)
    assert (small.width, small.height) == (640, 360)
    native = playback._output_frame(VideoFrame(640, 360, 'yuv420p'), 1280, 0)
    assert (native.width, native.height) == (640, 360), 'A small source cannot be upscaled into HD'


async def test_real_aiortc_loopback_plays_shared_video_without_jpeg(monkeypatch):
    from cloud.go2.connection.frames import FrameSample
    monkeypatch.setenv('GO2_VIDEO_ICE_SERVERS', '[]')
    monkeypatch.setenv('GO2_VIDEO_WEBRTC_ENABLED', 'true')
    monkeypatch.delenv('GO2_VIDEO_PLAYBACK_WIDTH', raising=False)
    monkeypatch.setattr(FrameSample, 'jpeg', lambda *a, **kw: pytest.fail('playback cannot require JPEG'))
    robot = Go2Video()
    robot.is_connected, robot._odom_session_id = True, 'loopback-camera'
    frame = VideoFrame(1280, 720, 'yuv420p')
    source = asyncio.Queue()
    robot._video_task = asyncio.create_task(robot._consume_video(SimpleNamespace(recv=source.get)))
    client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    client.addTransceiver('video', direction='recvonly')
    received = asyncio.get_running_loop().create_future()
    @client.on('track')
    def on_track(track):
        if not received.done():
            received.set_result(track)
    manager = playback.PlaybackViewers()
    async def feed():
        while True:
            await source.put(frame)
            await asyncio.sleep(1 / 30)
    feeding = asyncio.create_task(feed())
    try:
        await client.setLocalDescription(await client.createOffer())
        answer = await manager.create_answer(robot, authorization(), client.localDescription.sdp)
        await client.setRemoteDescription(RTCSessionDescription(answer['sdp'], answer['type']))
        track = await asyncio.wait_for(received, 5)
        first = await asyncio.wait_for(track.recv(), 8)
        second = await asyncio.wait_for(track.recv(), 3)
        assert first.width == second.width == 1280
        assert first.height == second.height == 720
        assert second.pts > first.pts
        assert len(robot._frame_samples) <= 3 and not robot._snapshot_jobs
    finally:
        feeding.cancel()
        await asyncio.gather(feeding, return_exceptions=True)
        await client.close()
        await manager.close_all()
        await robot._stop_video()


async def test_browser_routes_require_cookie_csrf_and_ownership(viewers, monkeypatch, tmp_path):
    from cloud.api import auth, intents, policy
    from cloud.go2 import router
    monkeypatch.setenv('SSM_SESSION_SECRET', 'test-video-session-secret' * 3)
    monkeypatch.setenv('SSM_COOKIE_SECURE', 'false')
    monkeypatch.setattr(policy, '_AUDIT_FILE', tmp_path / 'audit.jsonl')
    monkeypatch.setattr(intents, 'schedule_session_cleanup', lambda session: None)
    monkeypatch.setattr(router, 'playback_viewers', viewers)
    monkeypatch.setattr(router, 'go2', camera())
    app = FastAPI()
    app.include_router(router.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://video-test') as client:
        assert (await client.get('/api/go2/video/config')).status_code == 401
        user = auth.new_session('admin')
        client.cookies.set(auth.SESSION_COOKIE, auth.encode_session(user))
        client.cookies.set(auth.CSRF_COOKIE, user['csrf'])
        assert (await client.get('/api/go2/video/config')).json()['enabled'] is True
        assert (await client.post('/api/go2/video/offer', json={'sdp': OFFER, 'type': 'offer'})).status_code == 403
        response = await client.post('/api/go2/video/offer', json={'sdp': OFFER, 'type': 'offer'},
                                     headers={auth.CSRF_HEADER: user['csrf']})
        assert response.status_code == 200
        viewer_id = response.json()['viewer_id']
        other = auth.new_session('admin')
        client.cookies.set(auth.SESSION_COOKIE, auth.encode_session(other))
        client.cookies.set(auth.CSRF_COOKIE, other['csrf'])
        assert (await client.delete(f'/api/go2/video/viewers/{viewer_id}',
                                   headers={auth.CSRF_HEADER: other['csrf']})).status_code == 404
        client.cookies.set(auth.SESSION_COOKIE, auth.encode_session(user))
        client.cookies.set(auth.CSRF_COOKIE, user['csrf'])
        assert (await client.delete(f'/api/go2/video/viewers/{viewer_id}',
                                   headers={auth.CSRF_HEADER: user['csrf']})).status_code == 204
        assert not viewers.viewers
