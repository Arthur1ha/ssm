"""Single camera receiver with bounded raw frames and on-demand image output."""
import asyncio
import base64
from collections import OrderedDict
import logging
import time

from cloud.go2.connection.frames import (
    FrameSample, JPEG_QUALITY, PREVIEW_JPEG_QUALITY, PREVIEW_MAX_WIDTH,
)

logger = logging.getLogger(__name__)

# Only the compatibility MJPEG output is throttled, not raw reception.
ENCODE_INTERVAL_S = 0.1
VIDEO_MAX_AGE_S = 3.0
FRAME_CACHE_SIZE = 3
MAX_SNAPSHOT_JOBS = 4


class Go2Video:
    def __init__(self) -> None:
        super().__init__()
        self._latest_frame: bytes | None = None
        self._latest_preview_frame: bytes | None = None
        self._latest_frame_meta: dict | None = None
        self._latest_sample: FrameSample | None = None
        self._frame_samples: OrderedDict[int, FrameSample] = OrderedDict()
        self._snapshot_jobs: dict[tuple, asyncio.Task] = {}
        self._frame_sequence = 0
        self._frame_ready: asyncio.Event | None = None
        self._video_task: asyncio.Task | None = None
        self._video_track_ended = False
        self._video_error: str | None = None
        self._video_received_at: float | None = None
        self._video_dropped_frames = 0
        self._video_evicted_frames = 0

    def _get_frame_event(self) -> asyncio.Event:
        if self._frame_ready is None:
            self._frame_ready = asyncio.Event()
        return self._frame_ready

    async def _stop_video(self) -> None:
        task, self._video_task = self._video_task, None
        session = getattr(self, '_odom_session_id', None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if session != getattr(self, '_odom_session_id', None) or self._video_task is not None:
            return
        self._latest_sample = None
        self._frame_samples.clear()
        self._latest_frame = self._latest_preview_frame = None
        self._latest_frame_meta = None
        self._video_track_ended = True
        self._get_frame_event().set()
        # Native conversion cannot be cancelled by cancelling its asyncio
        # waiter. Keep those bounded jobs counted until their workers finish;
        # their retired samples cannot publish into a later connection.

    async def _consume_video(self, track) -> None:
        """Receive continuously; image conversion cannot slow camera ingestion."""
        logger.info('[Go2/Video] 采集开始：原始视频帧，图片按需转换')
        session = getattr(self, '_odom_session_id', None)
        self._latest_sample = None
        self._frame_samples.clear()
        self._latest_frame = self._latest_preview_frame = None
        self._latest_frame_meta = None
        self._video_track_ended = False
        self._video_error = None
        self._video_received_at = None
        self._video_dropped_frames = 0
        self._video_evicted_frames = 0
        self._get_frame_event().set()

        def current():
            return self.is_connected and session == getattr(self, '_odom_session_id', None)

        try:
            while current():
                frame = await track.recv()
                if not current():
                    break
                received_at = time.monotonic()
                self._video_received_at = received_at
                self._frame_sequence += 1
                metadata = {
                    'captured_at': time.time(), 'received_at': received_at,
                    'timestamp_source': 'receiver', 'odom_session_id': session,
                    'pose_at_capture': getattr(self, '_odom', {}).copy(),
                    'pose_received_at': getattr(self, '_odom_received_at', None),
                    'frame_id': self._frame_sequence,
                    'width': frame.width, 'height': frame.height,
                }
                pts, time_base = getattr(frame, 'pts', None), getattr(frame, 'time_base', None)
                if pts is not None and time_base is not None:
                    metadata.update(source_pts=pts, source_time_base=float(time_base))
                sample = FrameSample(frame, metadata)
                self._latest_sample = sample
                self._frame_samples[self._frame_sequence] = sample
                while len(self._frame_samples) > FRAME_CACHE_SIZE:
                    self._frame_samples.popitem(last=False)
                    self._video_evicted_frames += 1
                self._latest_frame = self._latest_preview_frame = None
                self._latest_frame_meta = metadata
                self._get_frame_event().set()
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if current():
                self._video_error = type(exc).__name__
                logger.warning('[Go2/Video] track 结束: %s', type(exc).__name__)
        finally:
            if session == getattr(self, '_odom_session_id', None):
                self._video_track_ended = True
                self._get_frame_event().set()
            logger.info('[Go2/Video] 采集停止')

    def latest_frame_sample(self) -> FrameSample | None:
        sample = self._latest_sample
        if sample is not None and sample.metadata.get('odom_session_id') == getattr(self, '_odom_session_id', None):
            return sample
        return None

    def get_frame_sample(self, frame_id: int) -> FrameSample | None:
        sample = self._frame_samples.get(frame_id)
        if sample is not None and sample.metadata.get('odom_session_id') == getattr(self, '_odom_session_id', None):
            return sample
        return None

    def _live_metadata(self, metadata) -> bool:
        received = metadata.get('received_at')
        return bool(getattr(self, 'is_connected', False) and not self._video_track_ended
                    and metadata.get('odom_session_id') == getattr(self, '_odom_session_id', None)
                    and type(received) in (int, float)
                    and 0 <= time.monotonic() - received <= VIDEO_MAX_AGE_S)

    def latest_video_snapshot(self):
        sample = self.latest_frame_sample()
        if sample is None:
            return None
        metadata = sample.metadata
        return (sample.video_frame, metadata) if self._live_metadata(metadata) else None

    async def wait_for_video_frame(self, *, after_frame_id=None, session=None, timeout=3.0):
        """Wait for a newer frame without installing another track receiver."""
        owner = getattr(self, '_odom_session_id', None) if session is None else session
        deadline = time.monotonic() + timeout
        event = self._get_frame_event()
        while (getattr(self, 'is_connected', False) and owner == getattr(self, '_odom_session_id', None)
               and not self._video_track_ended):
            event.clear()
            snapshot = self.latest_video_snapshot()
            if snapshot is not None and snapshot[1]['frame_id'] != after_frame_id:
                return snapshot
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(event.wait(), remaining)
            except asyncio.TimeoutError:
                return None
        return None

    def _sample_jpeg(self, sample, *, preview=False):
        # Workers only mutate their pinned sample, never connection state.
        return sample.jpeg(preview=preview), sample.metadata

    def latest_frame_snapshot(self) -> tuple[bytes, dict] | None:
        """Original-resolution JPEG adapter; call from a worker when uncached."""
        sample = self.latest_frame_sample()
        if sample is not None:
            return self._sample_jpeg(sample)
        if self._latest_frame is None or self._latest_frame_meta is None:
            return None
        return self._latest_frame, self._latest_frame_meta.copy()

    def live_frame_snapshot(self, *, preview=False) -> tuple[bytes, dict] | None:
        """Synchronous adapter for workers; async routes use frame_snapshot."""
        sample = self.latest_frame_sample()
        if sample is not None:
            if not self._live_metadata(sample.metadata):
                return None
            result = self._sample_jpeg(sample, preview=preview)
        else:
            result = self.latest_frame_snapshot()
            if result is not None and preview and self._latest_preview_frame is not None:
                result = self._latest_preview_frame, result[1]
        return result if result is not None and self._live_metadata(result[1]) else None

    async def frame_snapshot(self, *, preview=False, frame_id=None):
        """Share bounded worker conversion and reject late/expired observations."""
        sample = self.latest_frame_sample() if frame_id is None else self.get_frame_sample(frame_id)
        if sample is None:
            # Already-encoded observations need no worker conversion.
            if frame_id is not None and (self._latest_frame_meta or {}).get('frame_id') != frame_id:
                return None
            return self.live_frame_snapshot(preview=preview)
        metadata = sample.metadata
        if not self._live_metadata(metadata):
            return None
        key = (metadata['odom_session_id'], metadata['frame_id'], bool(preview))
        job = self._snapshot_jobs.get(key)
        if job is None:
            if len(self._snapshot_jobs) >= MAX_SNAPSHOT_JOBS:
                return None
            job = asyncio.create_task(asyncio.to_thread(self._sample_jpeg, sample, preview=preview),
                                      name='go2-frame-conversion')
            self._snapshot_jobs[key] = job

            def finished(done):
                if self._snapshot_jobs.get(key) is done:
                    self._snapshot_jobs.pop(key, None)
                if not done.cancelled():
                    done.exception()

            job.add_done_callback(finished)
        # Cancelling one viewer must not cancel another consumer's conversion.
        result = await asyncio.shield(job)
        return result if self._live_metadata(result[1]) else None

    def video_diagnostics(self) -> dict:
        now = time.monotonic()
        received = (self._latest_frame_meta or {}).get('received_at')
        return {'receiving': bool(self._video_task is not None and not self._video_task.done()),
                'track_ended': self._video_track_ended, 'error': self._video_error,
                'received_age_s': None if self._video_received_at is None else now - self._video_received_at,
                'frame_age_s': None if received is None else now - received,
                'dropped_frames': self._video_dropped_frames,
                'evicted_frames': self._video_evicted_frames,
                'cached_frames': len(self._frame_samples), 'image_jobs': len(self._snapshot_jobs),
                'frame_id': (self._latest_frame_meta or {}).get('frame_id')}

    async def mjpeg_generator(self):
        """Compatibility output; primary playback consumes original video frames."""
        session = getattr(self, '_odom_session_id', None)
        event = self._get_frame_event()
        previous = None
        last_output = 0.0
        while self.is_connected and session == getattr(self, '_odom_session_id', None):
            event.clear()
            delay = ENCODE_INTERVAL_S - (time.monotonic() - last_output)
            if delay > 0:
                await asyncio.sleep(delay)
            snapshot = await self.frame_snapshot(preview=True)
            if snapshot is not None:
                frame, metadata = snapshot
                if metadata['frame_id'] != previous:
                    previous = metadata['frame_id']
                    last_output = time.monotonic()
                    age = max(0, int((last_output - metadata['received_at']) * 1000))
                    header = (f'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n'
                              f'X-Frame-Id: {previous}\r\nX-Frame-Timestamp: {metadata["captured_at"]}\r\n'
                              f'X-Frame-Age-Ms: {age}\r\n\r\n').encode('ascii')
                    yield header + frame + b'\r\n'
                    continue
            if self._video_track_ended or (previous is not None and snapshot is None):
                return
            try:
                await asyncio.wait_for(event.wait(), 1.0)
            except asyncio.TimeoutError:
                pass

    def latest_frame_b64(self) -> str | None:
        snapshot = self.latest_frame_snapshot()
        content = snapshot[0] if snapshot is not None else self._latest_frame
        return None if content is None else base64.b64encode(content).decode()
