import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image
import pytest

from cloud.go2.connection import video_probe as probe


def camera():
    from unitree_webrtc_connect.msgs.future_resolver import FutureResolver
    resolver = FutureResolver()
    pub = SimpleNamespace(future_resolver=resolver, publish=AsyncMock(),
                          run_resolve=resolver.run_resolve_for_topic)
    connection = SimpleNamespace(pc=SimpleNamespace(getTransceivers=lambda: []),
                                 datachannel=SimpleNamespace(pub_sub=pub))
    # A real SDK connection is hashable; use an object with the same attributes.
    class Connection:
        pass
    conn = Connection()
    conn.pc, conn.datachannel = connection.pc, connection.datachannel
    return SimpleNamespace(is_connected=True, _conn=conn, _odom_session_id='camera',
                           video_diagnostics=lambda: {'source_width': 640, 'source_height': 360}), pub


async def test_image_sample_reads_exact_documented_camera_api_without_changing_video():
    robot, pub = camera()
    output = io.BytesIO()
    Image.new('RGB', (1280, 720)).save(output, format='JPEG')
    pub.publish.return_value = {'data': {'header': {'status': {'code': 0}}, 'data': output.getvalue()}}
    result = await probe.inspect_video_source(robot, sample=True)
    assert result['video']['source_width'] == 640
    assert result['image_sample'] == {'status': 'ok', 'request_status_code': 0,
                                      'width': 1280, 'height': 720, 'format': 'JPEG'}
    topic, payload, message_type = pub.publish.call_args.args
    assert topic == 'rt/api/videohub/request' and message_type == 'req'
    assert payload['header']['identity']['api_id'] == 1001
    assert payload['parameter'] == '' and payload['binary'] == []
    assert not probe._inflight


async def test_late_photo_chunks_are_discarded_without_disturbing_other_topics():
    robot, pub = camera()
    probe._guard_late_camera_replies(pub)
    pub.run_resolve({'type': 'res', 'topic': 'rt/api/videohub/response', 'data': {
        'header': {'identity': {'id': 999, 'api_id': 1001}},
        'content_info': {'enable_chunking': True, 'chunk_index': 1, 'total_chunk_num': 2},
        'data': b'late image fragment'}})
    assert pub.future_resolver.chunk_data_storage == {}
    pending = asyncio.get_running_loop().create_future()
    pub.future_resolver.pending_callbacks[123] = [pending]
    pub.run_resolve({'type': 'res', 'topic': 'rt/api/sport/response',
                     'data': {'header': {'identity': {'id': 123}}}})
    assert pending.done()


async def test_plain_diagnostics_do_not_request_a_still_image():
    robot, pub = camera()
    await probe.inspect_video_source(robot)
    pub.publish.assert_not_called()


@pytest.mark.parametrize('cancel', [False, True])
async def test_timed_out_or_cancelled_probe_cleans_only_its_pending_request(monkeypatch, cancel):
    robot, pub = camera()
    resolver = pub.future_resolver
    resolver.pending_callbacks[123] = ['unrelated']
    entered = asyncio.Event()
    async def blocked(topic, payload, message_type):
        key = payload['header']['identity']['id']
        resolver.pending_callbacks[key] = [asyncio.get_running_loop().create_future()]
        resolver.chunk_data_storage[key] = [b'partial']
        entered.set()
        await asyncio.Event().wait()
    pub.publish.side_effect = blocked
    monkeypatch.setattr(probe, 'SAMPLE_TIMEOUT_S', .02)
    task = asyncio.create_task(probe.inspect_video_source(robot, sample=True))
    await entered.wait()
    with pytest.raises(ValueError, match='busy'):
        await probe.inspect_video_source(robot, sample=True)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        result = await task
        assert result['image_sample']['status'] == 'timeout'
    assert resolver.pending_callbacks == {123: ['unrelated']}
    assert resolver.chunk_data_storage == {} and not probe._inflight


async def test_retired_connection_cannot_return_photo_evidence():
    robot, pub = camera()
    async def retire(*args):
        robot._odom_session_id = 'new'
        return {'data': {'header': {'status': {'code': 0}}}}
    pub.publish.side_effect = retire
    with pytest.raises(ValueError, match='connection_changed'):
        await probe.inspect_video_source(robot, sample=True)
    assert not probe._inflight
