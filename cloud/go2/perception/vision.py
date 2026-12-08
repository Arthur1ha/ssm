import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextvars
from dataclasses import dataclass
import inspect
import logging
import math
import time
from collections import OrderedDict
from typing import Awaitable, Callable, NotRequired, TypedDict

import cv2
import numpy as np
from cloud.go2.perception.mediapipe_motion import motion_detector

logger = logging.getLogger(__name__)

# Keep native vision work out of asyncio's shared executor. Lane mailboxes
# bound submissions; each model still has exactly one caller at a time.
_VISION_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='go2-vision')


async def image_work(callback, *args):
    context = contextvars.copy_context()
    native = _VISION_EXECUTOR.submit(context.run, callback, *args)
    cancelled = False
    # Completion stays on the owning event loop, as in the shared blocking
    # adapter; a timer also works where thread-to-loop wakeups are unavailable.
    while not native.done():
        try:
            await asyncio.sleep(.005)
        except asyncio.CancelledError:
            # Even repeated cancellation cannot stop native inference. Retain
            # the model lane and compute slot until the call actually returns.
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return native.result()


@dataclass
class _DetectionLane:
    task: asyncio.Task | None = None
    pending: tuple | None = None
    processing_frame_id: int | None = None


_MOTION_LANES = {'gesture': 'vision.hand_gesture', 'posture': 'vision.body_posture'}


# ── 结构化输出类型 ─────────────────────────────────────────────────

class PersonInfo(TypedDict):
    detected: bool
    # Conservative estimate: face and body detections may be the same people.
    count: int


class FaceInfo(TypedDict):
    detected: bool
    count: int
    boxes: list[tuple[int, int, int, int]]


class CameraFrame(TypedDict):
    """One sampled original frame, before any semantic detector runs."""

    frame_id: int
    ts: float
    source_frame_id: NotRequired[int]
    camera_session_id: NotRequired[str]
    goal_revision: NotRequired[int]
    image_source: NotRequired[str]
    width: NotRequired[int]
    height: NotRequired[int]
    timestamp_source: NotRequired[str]


class VisionFrame(CameraFrame):
    persons: PersonInfo
    faces: FaceInfo


# ── 检测器惰性初始化 ──────────────────────────────────────────────

_hog: cv2.HOGDescriptor | None = None
_face_cascade: cv2.CascadeClassifier | None = None

FRAME_MAX_AGE_S = 5.0
_BODY_DETECT_WIDTH = 320
_FACE_DETECT_WIDTH = 640


def frame_is_fresh(frame: dict | None, *, now: float | None = None) -> bool:
    ts = frame.get("ts") if isinstance(frame, dict) else None
    return (type(ts) in (int, float) and math.isfinite(ts)
            and 0 <= (time.time() if now is None else now) - ts <= FRAME_MAX_AGE_S)


def _resize_for_detection(img, max_width):
    height, width = img.shape[:2]
    if width <= max_width:
        return img
    return cv2.resize(img, (max_width, max(1, round(height * max_width / width))),
                      interpolation=cv2.INTER_AREA)


class VisionFaceRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _get_hog() -> cv2.HOGDescriptor:
    global _hog
    if _hog is None:
        _hog = cv2.HOGDescriptor()
        _hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    return _hog


def _get_face_cascade() -> cv2.CascadeClassifier:
    global _face_cascade
    if _face_cascade is None:
        _face_cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
    return _face_cascade


# ── 纯检测函数 ────────────────────────────────────────────────────

def decode_frame(frame_bytes: bytes):
    arr = np.frombuffer(frame_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise VisionFaceRejected("invalid_jpeg", "视频帧不是有效 JPEG")
    return img


def detect(frame_bytes: bytes | np.ndarray, frame_id: int = 0) -> VisionFrame:
    """Analyze JPEG or the sampler's shared decoded image."""
    img = frame_bytes if isinstance(frame_bytes, np.ndarray) else decode_frame(frame_bytes)
    original_h, original_w = img.shape[:2]
    body_img = _resize_for_detection(img, _BODY_DETECT_WIDTH)
    face_img = _resize_for_detection(img, _FACE_DETECT_WIDTH)
    gray = cv2.cvtColor(face_img, cv2.COLOR_BGR2GRAY)

    rects = ()
    if body_img.shape[0] >= 128 and body_img.shape[1] >= 64:
        rects, _ = _get_hog().detectMultiScale(
            body_img, winStride=(8, 8), padding=(4, 4), scale=1.05
        )
    faces = _get_face_cascade().detectMultiScale(
        gray, scaleFactor=1.1, minNeighbors=5, minSize=(30, 30)
    )
    face_count = len(faces)
    # Either detector is evidence of a person. Do not sum the counts: a face
    # and a body may belong to the same person. All presence consumers share
    # this result, so switching detector sources is not a new appearance.
    person_count = max(len(rects), face_count)
    scale_x = original_w / face_img.shape[1]
    scale_y = original_h / face_img.shape[0]
    face_boxes = [
        (
            max(0, round(int(x) * scale_x)),
            max(0, round(int(y) * scale_y)),
            min(original_w, round(int(w) * scale_x)),
            min(original_h, round(int(h) * scale_y)),
        )
        for x, y, w, h in faces
    ]

    return VisionFrame(
        frame_id=frame_id,
        ts=time.time(),
        persons=PersonInfo(detected=person_count > 0, count=person_count),
        faces=FaceInfo(detected=face_count > 0, count=face_count, boxes=face_boxes),
    )


def crop_face_jpeg(
    frame_bytes: bytes,
    box: tuple[int, int, int, int],
    padding: float = 0.2,
) -> bytes:
    """按原图坐标裁剪人脸；padding 按四边各增加脸宽/高的比例。"""
    arr = np.frombuffer(frame_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise VisionFaceRejected("invalid_jpeg", "视频帧不是有效 JPEG")
    height, width = img.shape[:2]
    x, y, w, h = box
    if w <= 0 or h <= 0:
        raise VisionFaceRejected("invalid_face_box", "人脸框无效")
    pad_x, pad_y = round(w * padding), round(h * padding)
    x1, y1 = max(0, x - pad_x), max(0, y - pad_y)
    x2, y2 = min(width, x + w + pad_x), min(height, y + h + pad_y)
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        raise VisionFaceRejected("invalid_face_box", "人脸框超出画面")
    ok, encoded = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise VisionFaceRejected("jpeg_encode_failed", "人脸裁剪编码失败")
    return encoded.tobytes()


def select_enrollment_face(frame: VisionFrame, frame_bytes: bytes) -> bytes:
    """选择唯一且足够大的人脸并返回裁剪 JPEG。"""
    boxes = frame["faces"].get("boxes", [])
    if len(boxes) == 0:
        raise VisionFaceRejected("no_face", "画面中没有检测到人脸")
    if len(boxes) != 1:
        raise VisionFaceRejected("multiple_faces", "身份识别时画面中必须恰好有一张人脸")
    if min(boxes[0][2], boxes[0][3]) < 80:
        raise VisionFaceRejected("face_too_small", "人脸过小，请靠近镜头后重试")
    return crop_face_jpeg(frame_bytes, boxes[0])


# ── 后台检测循环 ──────────────────────────────────────────────────

OnFrameCallback = Callable[[VisionFrame], None | Awaitable[None]]
OnCameraCallback = Callable[[CameraFrame], None | Awaitable[None]]
OnMotionCallback = Callable[[dict], None | Awaitable[None]]


def _goal_revision():
    from cloud.space.user_goals import get_goal_registry
    return get_goal_registry().current()['revision']


class VisionLoop:
    """
    The existing camera sampler fans out original frames before detection.
    Object observers subscribe with add_camera_callback; person/face consumers
    use add_callback and detect every fresh sample, including static scenes.
    Explicit observe/search tools read the same camera source on demand.
    """

    def __init__(self, interval: float = 0.2) -> None:
        self.interval = interval
        self.latest: VisionFrame | None = None
        self._callbacks: list[OnFrameCallback] = []
        self._camera_callbacks: list[OnCameraCallback] = []
        self._motion_callbacks: list[OnMotionCallback] = []
        self.latest_motion: dict | None = None
        self._task: asyncio.Task | None = None
        self._generation = 0
        self._next_frame_id = 1
        self._frames: OrderedDict[int, object] = OrderedDict()
        self._last_source: tuple | None = None
        self._lanes = {name: _DetectionLane() for name in ('person', *_MOTION_LANES)}
        self._native_slots = asyncio.Semaphore(2)
        self._motion_log_states = {}
        self._motion_log_times = {}

    def add_camera_callback(self, cb: OnCameraCallback) -> None:
        if cb not in self._camera_callbacks:
            self._camera_callbacks.append(cb)

    def remove_camera_callback(self, cb: OnCameraCallback) -> None:
        if cb in self._camera_callbacks:
            self._camera_callbacks.remove(cb)

    def add_callback(self, cb: OnFrameCallback) -> None:
        if cb not in self._callbacks:
            self._callbacks.append(cb)

    def add_motion_callback(self, cb: OnMotionCallback) -> None:
        if cb not in self._motion_callbacks:
            self._motion_callbacks.append(cb)

    def remove_motion_callback(self, cb: OnMotionCallback) -> None:
        if cb in self._motion_callbacks:
            self._motion_callbacks.remove(cb)

    def remove_callback(self, cb: OnFrameCallback) -> None:
        try:
            self._callbacks.remove(cb)
        except ValueError:
            pass

    def start(self, frame_provider: Callable[[], object | None]) -> None:
        if self._task and not self._task.done():
            return
        self._generation += 1
        self._last_source = None
        for lane in self._lanes.values():
            lane.pending = None
        motion_detector.reset()
        self._task = asyncio.create_task(self._run(frame_provider))
        logger.info("[Vision] 检测循环已启动（间隔 %.1fs）", self.interval)

    def stop(self) -> None:
        self._generation += 1
        if self._task:
            self._task.cancel()
            self._task = None
        self.latest = None
        self.latest_motion = None
        self._last_source = None
        self._frames.clear()
        for lane in self._lanes.values():
            lane.pending = None
        # Native calls cannot be cancelled by cancelling an asyncio waiter.
        # Keep each lane occupied until its call really returns; discard old
        # generations and let the same worker consume a new connection's frame.
        motion_detector.reset()
        logger.info("[Vision] 检测循环已停止")

    async def wait_idle(self) -> None:
        tasks = [lane.task for lane in self._lanes.values() if lane.task is not None]
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)

    def get_frame(self, frame_id: int | None = None) -> bytes | None:
        sample = self.get_frame_sample(frame_id)
        return sample if isinstance(sample, bytes) or sample is None else sample.jpeg()

    def get_frame_sample(self, frame_id: int | None = None):
        if frame_id is None:
            frame_id = self.latest["frame_id"] if self.latest else None
        return self._frames.get(frame_id) if frame_id is not None else None

    def latest_frame_metadata(self) -> VisionFrame | None:
        """Read current detection evidence without materializing a JPEG."""
        frame = self.latest
        return frame.copy() if frame_is_fresh(frame) else None

    def latest_frame_pair(self) -> tuple[VisionFrame | None, bytes | None]:
        frame = self.latest
        if not frame_is_fresh(frame):
            return None, None
        return frame, self.get_frame(frame["frame_id"] if frame else None)

    def _trim_frames(self) -> None:
        # Pin exact originals for every lane and fresh published observations,
        # plus one newest raw capture. The bound grows with the fixed lane count,
        # never with the number of camera samples.
        pinned = {lane.processing_frame_id for lane in self._lanes.values()}
        pinned.update(lane.pending[1]['frame_id'] for lane in self._lanes.values()
                      if lane.pending is not None)
        if self.latest is not None:
            pinned.add(self.latest['frame_id'])
        for evidence in (self.latest_motion or {}).get('observation_frames', {}).values():
            if frame_is_fresh(evidence):
                pinned.add(evidence.get('frame_id'))
        keep = {key for key in pinned if key in self._frames}
        for key in reversed(self._frames):
            if len(keep) >= max(3, len(pinned - {None}) + 1):
                break
            keep.add(key)
        for key in tuple(self._frames):
            if key not in keep:
                del self._frames[key]

    async def _sample(self, captured, *, wait_detection: bool = True) -> None:
        """Process one new source frame; repeated/stalled captures are not events."""
        if captured is None:
            return
        if isinstance(captured, tuple):
            sample, meta = captured
        else:
            sample, meta = captured, captured.metadata
        observed = {"ts": meta.get("captured_at")}
        if not frame_is_fresh(observed):
            return
        source = (meta.get("odom_session_id"), meta.get("frame_id"))
        if (not isinstance(source[0], str) or not source[0]
                or type(source[1]) is not int
                or self._last_source is not None and source[0] == self._last_source[0]
                and source[1] <= self._last_source[1]):
            return
        if self._last_source is not None and source[0] != self._last_source[0]:
            self.latest = None
            self.latest_motion = None
            self._frames.clear()
            motion_detector.reset()
        generation = self._generation
        frame_id = self._next_frame_id
        self._next_frame_id += 1
        frame = CameraFrame(frame_id=frame_id, ts=observed['ts'],
                            source_frame_id=source[1], camera_session_id=source[0])
        frame.update({key: meta[key] for key in ('image_source', 'width', 'height', 'timestamp_source')
                      if key in meta})
        frame['goal_revision'] = _goal_revision()
        self._last_source = source
        if isinstance(sample, bytes) and self._motion_callbacks:
            # JPEG fixtures and explicit JPEG inputs also decode just once,
            # protected by FrameSample's representation lock.
            from cloud.go2.connection.frames import FrameSample
            sample = FrameSample(None, meta, jpeg=sample)
        self._frames[frame_id] = sample
        self._trim_frames()
        await self._broadcast(self._camera_callbacks, frame,
                              is_current=lambda: generation == self._generation and frame_is_fresh(frame))
        if not (self._callbacks or self._motion_callbacks) or generation != self._generation:
            return
        work = (sample, frame, generation)
        active = []
        for name, lane in self._lanes.items():
            if not (self._callbacks if name == 'person' else self._motion_callbacks):
                continue
            lane.pending = work
            if lane.task is None or lane.task.done():
                lane.task = asyncio.create_task(self._detect_pending(name), name='go2-vision:' + name)
                lane.task.add_done_callback(self._detection_done)
            active.append(lane.task)
        self._trim_frames()
        if wait_detection and active:
            # Explicit test/tool waits may join lanes; the live sampler never
            # waits for inference and each lane publishes immediately.
            outcomes = await asyncio.gather(*(asyncio.shield(task) for task in active),
                                            return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome

    async def _detect_pending(self, name: str) -> None:
        lane = self._lanes[name]
        failure = None
        try:
            while lane.pending is not None:
                # Wait for compute capacity before taking the mailbox: a lane
                # waiting for a slot must still consume its newest capture.
                async with self._native_slots:
                    work, lane.pending = lane.pending, None
                    if work is None:
                        continue
                    sample, frame, generation = work
                    if not self._lane_current(name, frame, generation):
                        continue
                    lane.processing_frame_id = frame['frame_id']
                    try:
                        result = await image_work(self._detect_sample, name, sample, frame, generation)
                    except Exception as exc:
                        result = exc
                try:
                    if not self._lane_current(name, frame, generation):
                        continue
                    if isinstance(result, Exception):
                        if name == 'person':
                            if failure is None:
                                failure = result
                            continue
                        logger.warning('[Vision] %s 识别失败: %s', name, type(result).__name__)
                        result = {**frame, 'observations': {_MOTION_LANES[name]: None},
                                  'events': [], 'availability': motion_detector.availability()}
                    if result is not None:
                        await self._publish_lane(name, result, frame, generation)
                finally:
                    lane.processing_frame_id = None
                    self._trim_frames()
            if failure is not None:
                raise failure
        finally:
            lane.processing_frame_id = None
            lane.task = None
            self._trim_frames()

    @staticmethod
    def _detection_done(task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning('[Vision] 检测失败: %s', task.exception())

    def _sample_current(self, frame, generation) -> bool:
        # Newer raw samples may arrive during inference. A fresh result from
        # this serialized worker remains valid in its original camera session.
        return (generation == self._generation and self._last_source is not None
                and frame['camera_session_id'] == self._last_source[0]
                and frame_is_fresh(frame))

    def _lane_current(self, name, frame, generation):
        return (self._sample_current(frame, generation)
                and bool(self._callbacks if name == 'person' else self._motion_callbacks)
                and frame.get('goal_revision') == _goal_revision())

    def _detect_sample(self, name, sample, frame, generation):
        # A queued executor job may outlive stop/reconnect. Never let it reopen
        # a retired model or consume an old sample after its lane was revoked.
        if not self._lane_current(name, frame, generation):
            return None
        image = sample if isinstance(sample, bytes) else sample.image()
        if not self._lane_current(name, frame, generation):
            return None
        if name == 'person':
            result = detect(image, frame['frame_id'])
            return {**result, **frame}
        analyze = (motion_detector.analyze_gesture if name == 'gesture'
                   else motion_detector.analyze_posture)
        return analyze(image, frame)

    async def _publish_lane(self, name, result, frame, generation):
        if name == 'person':
            self.latest = result
            await self._broadcast(self._callbacks, result,
                                  is_current=lambda: self._lane_current(name, frame, generation))
            return
        # Callbacks receive only this branch's original observation. The
        # diagnostics projection merges values with their individual evidence;
        # a new posture must never renew an older hand observation.
        if not result.get('observations'):
            return
        self._merge_motion(result)
        self._log_motion(result)
        await self._broadcast(self._motion_callbacks, result,
                              is_current=lambda: self._lane_current(name, frame, generation))

    def _merge_motion(self, result):
        previous = self.latest_motion or {}
        if (previous.get('camera_session_id') != result.get('camera_session_id')
                or previous.get('goal_revision') != result.get('goal_revision')):
            previous = {}
        observations = dict(previous.get('observations') or {})
        evidence = dict(previous.get('observation_frames') or {})
        diagnostics = dict(previous.get('diagnostics') or {})
        metadata = {key: result[key] for key in CameraFrame.__annotations__ if key in result}
        for event_id, value in result['observations'].items():
            observations[event_id] = value
            evidence[event_id] = dict(metadata)
            diagnostics.pop(event_id, None)
            if event_id in (result.get('diagnostics') or {}):
                diagnostics[event_id] = result['diagnostics'][event_id]
        self.latest_motion = {**result, 'observations': observations,
                              'observation_frames': evidence, 'diagnostics': diagnostics}

    def _log_motion(self, result):
        from cloud.observability import emit_agent_event
        observations = result.get('observations') or {}
        hand = observations.get('vision.hand_gesture') or {}
        diagnostics = result.get('diagnostics') or {}
        # Scores and angles vary every frame. Log diagnostic category changes
        # immediately, keeping numeric details on the existing heartbeat.
        quality = {event: {key: value for key, value in row.items()
                           if key not in ('score', 'knee_angles_deg')}
                   for event, row in diagnostics.items()}
        signature = (result.get('camera_session_id'), result.get('goal_revision'),
                     hand.get('gesture'), observations.get('vision.body_posture'), result.get('availability'), quality)
        branch = tuple(observations)
        now = time.monotonic()
        if (signature != self._motion_log_states.get(branch) or result.get('events')
                or now - self._motion_log_times.get(branch, 0.) >= 10):
            self._motion_log_states[branch], self._motion_log_times[branch] = signature, now
            emit_agent_event('vision.motion', agent_id='go2', session_id='go2-teachings',
                phase='perception', source_frame_id=result.get('source_frame_id'),
                camera_session_id=result.get('camera_session_id'), frame_id=result.get('frame_id'),
                observed_at=result.get('ts'), goal_revision=result.get('goal_revision'),
                image_source=result.get('image_source'), width=result.get('width'),
                height=result.get('height'), timestamp_source=result.get('timestamp_source'),
                observations=result.get('observations'), events=result.get('events'),
                availability=result.get('availability'), timings=result.get('timings'),
                diagnostics=diagnostics)

    @staticmethod
    async def _broadcast(callbacks, result, *, is_current=None) -> None:
        for cb in list(callbacks):
            if is_current is not None and not is_current():
                break
            if cb not in callbacks:
                continue
            try:
                outcome = cb(result)
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception as exc:
                logger.warning("[Vision] 回调异常: %s", exc)

    async def _run(self, frame_provider: Callable[[], object | None]) -> None:
        next_sample = time.monotonic()
        while True:
            try:
                generation = self._generation
                goal_revision = _goal_revision()
                captured = frame_provider()
                if inspect.isawaitable(captured):
                    captured = await captured
                if generation == self._generation and goal_revision == _goal_revision():
                    await self._sample(captured, wait_detection=False)
            except Exception as exc:
                logger.warning("[Vision] 检测失败: %s", exc)
            next_sample = max(next_sample + self.interval, time.monotonic())
            await asyncio.sleep(max(0.001, next_sample - time.monotonic()))


vision_loop = VisionLoop()
