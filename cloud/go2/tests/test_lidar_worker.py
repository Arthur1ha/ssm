"""Real SDK envelopes/listeners with a controlled decoder; no robot or network."""

import asyncio
import json
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from pyee.asyncio import AsyncIOEventEmitter
import pytest

from cloud.go2.connection.lidar_worker import LidarWorker


def packet(value, *, wide=False, topic='rt/utlidar/voxel_map_compressed'):
    header = json.dumps({'type': 'msg', 'topic': topic, 'data': {'value': value}}).encode()
    if wide:
        return struct.pack('<HHII', 2, 0, len(header), 0) + header + bytes([value])
    return struct.pack('<HH', len(header), 0) + header + bytes([value])


async def until(predicate):
    async with asyncio.timeout(2.):
        while not predicate():
            await asyncio.sleep(.001)


@pytest.fixture
async def setup(monkeypatch):
    import unitree_webrtc_connect.webrtc_datachannel as sdk
    monkeypatch.setattr(sdk, 'UnifiedLidarDecoder', MagicMock())
    workers, releases = [], []

    def create(*, decode=None, enabled=True, max_age_s=2., extra_listener=None):
        channel = AsyncIOEventEmitter()
        if extra_listener is not None:
            channel.on('message', extra_listener)
        channel.send = lambda message: None
        channel.readyState = 'open'
        data = sdk.WebRTCDataChannel(SimpleNamespace(), SimpleNamespace(createDataChannel=lambda _: channel))
        owner = SimpleNamespace(enabled=enabled)
        output, response_threads, decode_threads = [], [], []
        main_thread = threading.get_ident()
        def decoding(payload, header):
            decode_threads.append(threading.get_ident())
            return decode(payload, header) if decode else list(payload)
        data.decoder = SimpleNamespace(decode=decoding)
        def resolved(message):
            assert threading.get_ident() == main_thread
            output.append(message)
        async def responded(message):
            response_threads.append(threading.get_ident())
        data.pub_sub.run_resolve = resolved
        data.handle_response = responded
        adapter = LidarWorker(data, lambda: owner.enabled, max_age_s=max_age_s).install()
        workers.append(adapter)
        return SimpleNamespace(adapter=adapter, channel=channel, data=data, output=output,
            owner=owner, response_threads=response_threads, decode_threads=decode_threads,
            main_thread=main_thread)

    yield SimpleNamespace(create=create, releases=releases)
    for release in releases:
        release.set()
    for worker in workers:
        worker.close()
    await asyncio.sleep(.02)


@pytest.mark.parametrize('wide', [False, True])
async def test_slow_decode_does_not_block_odom_control_or_loop(setup, wide):
    started, release = threading.Event(), threading.Event()
    setup.releases.append(release)
    def decode(payload, header):
        started.set()
        assert release.wait(2.)
        return list(payload)
    f = setup.create(decode=decode)
    before = time.monotonic()
    f.channel.emit('message', packet(1, wide=wide))
    await until(started.is_set)
    after = time.monotonic()
    f.channel.emit('message', json.dumps({'type': 'msg', 'topic': 'rt/odom', 'data': {'x': 1}}))
    f.channel.emit('message', json.dumps({'type': 'response', 'topic': 'rt/api/sport/response', 'data': {'ok': True}}))
    f.channel.emit('message', packet(7, topic='rt/file/chunk'))
    await until(lambda: len(f.output) == 3)
    assert [msg['topic'] for msg in f.output] == ['rt/odom', 'rt/api/sport/response', 'rt/file/chunk']
    assert f.output[-1]['data']['data'] == bytes([7])
    assert f.adapter.snapshot()['in_flight']
    release.set()
    await until(lambda: f.adapter.snapshot()['delivered'] == 1)
    lidar = f.output[-1]
    assert before <= lidar['_ssm_received_at'] <= after
    assert lidar['data']['data'] == [1]
    assert f.decode_threads == [f.decode_threads[0]]
    assert f.decode_threads[0] != f.main_thread
    assert all(t == f.main_thread for t in f.response_threads)


async def test_one_decoder_and_only_latest_pending_packet(setup):
    started, release = threading.Event(), threading.Event()
    setup.releases.append(release)
    decoded = []
    def decode(payload, header):
        decoded.append(payload[0])
        if payload[0] == 1:
            started.set()
            assert release.wait(2.)
        return list(payload)
    f = setup.create(decode=decode)
    f.channel.emit('message', packet(1))
    await until(started.is_set)
    for value in range(2, 21):
        f.channel.emit('message', packet(value))
    assert decoded == [1]
    assert f.adapter.snapshot()['pending'] == 1
    assert f.adapter.snapshot()['dropped'] == 18
    release.set()
    await until(lambda: f.adapter.snapshot()['delivered'] == 2)
    assert decoded == [1, 20]
    assert len(set(f.decode_threads)) == 1
    assert [msg['data']['value'] for msg in f.output] == [1, 20]
    stats = f.adapter.snapshot()
    assert stats['received'] == 20 and stats['decoded'] == 2
    assert stats['decode_max_s'] > 0 and stats['queue_age_max_s'] > 0


@pytest.mark.parametrize('close', [False, True])
async def test_retired_connection_cannot_publish_and_close_does_not_wait(setup, close):
    started, release = threading.Event(), threading.Event()
    setup.releases.append(release)
    def decode(payload, header):
        started.set()
        assert release.wait(2.)
        return list(payload)
    old = setup.create(decode=decode)
    old.channel.emit('message', packet(1))
    await until(started.is_set)
    if close:
        old.channel.emit('message', packet(2))
        assert old.adapter.snapshot()['pending'] == 1
    old.owner.enabled = False
    if close:
        began = time.monotonic()
        old.channel.emit('close')
        assert time.monotonic() - began < .1
        assert old.adapter.snapshot()['closed']
    new = setup.create()
    new.channel.emit('message', packet(3))
    await until(lambda: new.adapter.snapshot()['delivered'] == 1)
    release.set()
    await until(lambda: not old.adapter.snapshot()['in_flight'])
    assert old.output == []
    assert new.output[0]['data']['value'] == 3
    assert old.adapter.snapshot()['dropped'] >= 1


async def test_expired_decode_is_dropped_and_next_packet_recovers(setup):
    started, release = threading.Event(), threading.Event()
    setup.releases.append(release)
    def decode(payload, header):
        if payload[0] == 1:
            started.set()
            assert release.wait(2.)
        return list(payload)
    f = setup.create(decode=decode, max_age_s=.02)
    f.channel.emit('message', packet(1))
    await until(started.is_set)
    await asyncio.sleep(.03)
    release.set()
    await until(lambda: f.adapter.snapshot()['dropped'] == 1)
    assert not f.output
    f.channel.emit('message', packet(2))
    await until(lambda: f.adapter.snapshot()['delivered'] == 1)
    assert f.output[0]['data']['value'] == 2


async def test_decode_failure_recovers_and_install_before_connected_is_lazy(setup):
    def decode(payload, header):
        if payload[0] == 1:
            raise ValueError('invalid fixture voxel')
        return list(payload)
    f = setup.create(decode=decode, enabled=False)
    assert f.adapter._executor is None and f.adapter._task is None
    f.channel.emit('message', packet(9))
    assert f.adapter.snapshot()['dropped'] == 1
    f.owner.enabled = True
    f.channel.emit('message', packet(1))
    await until(lambda: f.adapter.snapshot()['errors'] == 1)
    f.channel.emit('message', packet(2))
    await until(lambda: f.adapter.snapshot()['delivered'] == 1)
    assert [msg['data']['value'] for msg in f.output] == [2]


async def test_install_preserves_unrelated_listeners_and_rejects_unknown_sdk(setup):
    unrelated = []
    def another(message):
        unrelated.append(message)
    f = setup.create(extra_listener=another)
    f.channel.emit('message', 'ordinary')
    await asyncio.sleep(0)
    assert unrelated == ['ordinary']
    f.adapter.close()
    assert f.channel.listeners('message') == [another]
    with pytest.raises(RuntimeError, match='Unsupported WebRTC SDK'):
        LidarWorker(f.data, lambda: True).install()
    assert f.channel.listeners('message') == [another]


async def test_snapshot_includes_current_loop_stall_before_heartbeat_runs(setup):
    f = setup.create()
    f.adapter._next_heartbeat = time.monotonic() - .2
    snapshot = f.adapter.snapshot()
    assert snapshot['loop_lag_last_s'] >= .2
    assert snapshot['loop_lag_max_s'] >= .2
