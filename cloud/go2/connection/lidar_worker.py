"""Bound SDK lidar decoding away from the WebRTC/control event loop.

Only the known SDK message listener is replaced. All non-lidar messages retain
the SDK path; decoding has a single thread and one replaceable pending frame.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import struct
import time

logger = logging.getLogger(__name__)
_SDK_MODULE = 'unitree_webrtc_connect.webrtc_datachannel'
_SDK_LISTENER = 'WebRTCDataChannel.__init__.<locals>.on_message'
_MAX_HEADER_BYTES = 65536
_HEARTBEAT_S = .05


class LidarWorker:
    def __init__(self, datachannel, can_continue, *, max_age_s=2.):
        self.datachannel = datachannel
        self.can_continue = can_continue
        self.max_age_s = max_age_s
        self._loop = None
        self._original = None
        self._executor = None
        self._task = None
        self._pending = None
        self._closed = False
        self._in_flight = False
        self._decode_started_at = None
        self._heartbeat = None
        self._next_heartbeat = None
        self._stats = dict(received=0, decoded=0, delivered=0, dropped=0, errors=0,
                           decode_last_s=0., decode_max_s=0.,
                           queue_age_last_s=0., queue_age_max_s=0.,
                           loop_lag_last_s=0., loop_lag_max_s=0.)

    def install(self):
        if self._original is not None:
            return self
        if self._closed:
            raise RuntimeError('Cannot install a closed lidar worker')
        channel = self.datachannel.channel
        known = [handler for handler in channel.listeners('message')
                 if getattr(handler, '__module__', None) == _SDK_MODULE
                 and getattr(handler, '__qualname__', None) == _SDK_LISTENER]
        if len(known) != 1:
            raise RuntimeError('Unsupported WebRTC SDK message listener; lidar worker not installed')
        self._loop = asyncio.get_running_loop()
        self._original = known[0]
        channel.remove_listener('message', self._original)
        channel.on('message', self._on_message)
        channel.on('close', self.close)
        self._schedule_heartbeat()
        return self

    def _schedule_heartbeat(self):
        self._next_heartbeat = time.monotonic() + _HEARTBEAT_S
        self._heartbeat = self._loop.call_later(_HEARTBEAT_S, self._beat)

    def _beat(self):
        if self._closed:
            return
        lag = max(0., time.monotonic() - self._next_heartbeat)
        self._stats['loop_lag_last_s'] = lag
        self._stats['loop_lag_max_s'] = max(lag, self._stats['loop_lag_max_s'])
        self._schedule_heartbeat()

    @staticmethod
    def _lidar_header(message):
        """Inspect only the bounded JSON envelope; never invoke a decoder here."""
        if not isinstance(message, bytes) or len(message) < 4:
            return None
        first, second = struct.unpack_from('<HH', message)
        if (first, second) == (2, 0):
            if len(message) < 12:
                return None
            length, = struct.unpack_from('<I', message, 4)
            offset = 12
        else:
            length, offset = first, 4
        if not 0 < length <= _MAX_HEADER_BYTES or offset + length > len(message):
            return None
        try:
            header = json.loads(message[offset:offset + length])
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        if (not isinstance(header, dict) or not isinstance(header.get('topic'), str)
                or 'utlidar' not in header['topic']):
            return None
        return header, offset + length

    def _on_message(self, message):
        if self._closed:
            return None
        received_at = time.monotonic()
        envelope = self._lidar_header(message)
        if envelope is None:
            return self._original(message)
        self._stats['received'] += 1
        if not self.can_continue():
            self._stats['dropped'] += 1
            return None
        if self._pending is not None:
            self._stats['dropped'] += 1
        self._pending = (message, envelope, received_at)
        if self._task is None or self._task.done():
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='go2-lidar')
            self._task = self._loop.create_task(self._run(), name='go2-lidar-decode')
        return None

    def _decode(self, item):
        message, (header, offset), received_at = item
        started = time.monotonic()
        try:
            header['data']['data'] = self.datachannel.decoder.decode(message[offset:], header['data'])
            header['_ssm_received_at'] = received_at
            return header, None, time.monotonic() - started
        except Exception as exc:
            return None, exc, time.monotonic() - started

    async def _run(self):
        try:
            while self._pending is not None and not self._closed:
                item, self._pending = self._pending, None
                age = time.monotonic() - item[2]
                self._stats['queue_age_last_s'] = age
                self._stats['queue_age_max_s'] = max(age, self._stats['queue_age_max_s'])
                if not self.can_continue() or age > self.max_age_s:
                    self._stats['dropped'] += 1
                    continue
                self._in_flight = True
                self._decode_started_at = time.monotonic()
                msg, error, elapsed = await self._loop.run_in_executor(self._executor, self._decode, item)
                self._in_flight = False
                self._decode_started_at = None
                self._stats['decode_last_s'] = elapsed
                self._stats['decode_max_s'] = max(elapsed, self._stats['decode_max_s'])
                if error is not None:
                    self._stats['errors'] += 1
                    logger.warning('Go2 lidar decode failed: %s', type(error).__name__)
                    continue
                self._stats['decoded'] += 1
                if (self._closed or not self.can_continue()
                        or time.monotonic() - item[2] > self.max_age_s):
                    self._stats['dropped'] += 1
                    continue
                try:
                    self.datachannel.pub_sub.run_resolve(msg)
                    await self.datachannel.handle_response(msg)
                    self._stats['delivered'] += 1
                except Exception as exc:
                    self._stats['errors'] += 1
                    logger.warning('Go2 lidar dispatch failed: %s', type(exc).__name__)
        except asyncio.CancelledError:
            if self._in_flight:
                self._stats['dropped'] += 1
            raise
        finally:
            self._in_flight = False
            self._decode_started_at = None

    def snapshot(self):
        stats = self._stats.copy()
        # A watchdog may run before the overdue heartbeat after a loop stall.
        if self._next_heartbeat is not None and not self._closed:
            current = max(0., time.monotonic() - self._next_heartbeat)
            stats['loop_lag_last_s'] = max(stats['loop_lag_last_s'], current)
            stats['loop_lag_max_s'] = max(stats['loop_lag_max_s'], current)
        now = time.monotonic()
        stats.update(in_flight=self._in_flight, pending=int(self._pending is not None), closed=self._closed,
                     decode_active_s=0. if self._decode_started_at is None else now - self._decode_started_at,
                     pending_age_s=0. if self._pending is None else now - self._pending[2])
        return stats

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._pending is not None:
            self._stats['dropped'] += 1
            self._pending = None
        if self._heartbeat is not None:
            self._heartbeat.cancel()
        if self._task is not None:
            self._task.cancel()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
        if self._original is not None:
            self.datachannel.channel.remove_listener('message', self._on_message)
            self.datachannel.channel.remove_listener('close', self.close)
