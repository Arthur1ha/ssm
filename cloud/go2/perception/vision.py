import asyncio
from asyncio import to_thread as image_work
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
        self._inference_task: asyncio.Task | None = None
        self._pending_detection = None
        self._processing_frame_id: int | None = None
        self._motion_log_state = None
        self._motion_log_at = 0.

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
        self._pending_detection = None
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
        self._pending_detection = None
        # A cancelled to_thread await cannot stop native inference. Let the
        # single worker finish, discard its generation, and exit or consume the
        # next connection's one pending sample. Never overlap native detectors.
        motion_detector.reset()
        logger.info("[Vision] 检测循环已停止")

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
        # The published detection and in-flight detector must keep their exact
        # original; fill the remaining slot(s) with the newest raw captures.
        pinned = {self._processing_frame_id}
        if self.latest is not None:
            pinned.add(self.latest['frame_id'])
        keep = {key for key in pinned if key in self._frames}
        for key in reversed(self._frames):
            if len(keep) == 3:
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
        if self._motion_callbacks:
            frame['goal_revision'] = _goal_revision()
        self._last_source = source
        self._frames[frame_id] = sample
        self._trim_frames()
        await self._broadcast(self._camera_callbacks, frame,
                              is_current=lambda: generation == self._generation and frame_is_fresh(frame))
        if not (self._callbacks or self._motion_callbacks) or generation != self._generation:
            return
        self._pending_detection = (sample, frame, generation)
        if self._inference_task is None or self._inference_task.done():
            self._inference_task = asyncio.create_task(self._detect_pending(), name='go2-local-vision')
            self._inference_task.add_done_callback(self._detection_done)
        if wait_detection:
            await asyncio.shield(self._inference_task)

    async def _detect_pending(self) -> None:
        failure = None
        try:
            while self._pending_detection is not None:
                sample, frame, generation = self._pending_detection
                self._pending_detection = None
                if generation != self._generation or not frame_is_fresh(frame):
                    continue
                self._processing_frame_id = frame['frame_id']
                try:
                    await self._detect_sample(sample, frame, generation)
                except Exception as exc:
                    # A failed frame must not strand a newer sample already
                    # accepted by the raw sampler, even if the camera then
                    # stops producing frames. Keep the first error for an
                    # explicit awaiting sampler, after draining newer work.
                    if failure is None:
                        failure = exc
                finally:
                    self._processing_frame_id = None
                    self._trim_frames()
            if failure is not None:
                raise failure
        finally:
            self._inference_task = None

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

    async def _detect_sample(self, sample, frame, generation) -> None:
        # Decoded video samples share their BGR conversion; old JPEG fixtures
        # and explicit JPEG inputs retain the same evidence contract.
        if isinstance(sample, bytes):
            image = await image_work(decode_frame, sample) if self._motion_callbacks else None
        else:
            image = await image_work(sample.image)
        detection_error = None
        if self._callbacks:
            try:
                result: VisionFrame = await image_work(detect, image if image is not None else sample, frame['frame_id'])
                # Inference completion never renews a captured observation.
                result.update(frame)
                if not self._sample_current(frame, generation):
                    return
                self.latest = result
                await self._broadcast(self._callbacks, result,
                                      is_current=lambda: self._sample_current(frame, generation))
            except Exception as exc:
                detection_error = exc
        if (self._sample_current(frame, generation) and self._motion_callbacks
                and frame.get('goal_revision') == _goal_revision()):
            try:
                result = await image_work(motion_detector.analyze, image, frame)
                if (self._sample_current(frame, generation) and frame.get('goal_revision') == _goal_revision()):
                    self.latest_motion = result
                    self._log_motion(result)
                    await self._broadcast(self._motion_callbacks, result,
                                          is_current=lambda: self._sample_current(frame, generation)
                                          and frame.get('goal_revision') == _goal_revision())
                else:
                    motion_detector.reset()
            except Exception as exc:
                logger.warning('[Vision] 手势/动作识别失败: %s', type(exc).__name__)
                unknown = {**frame, 'observations': {}, 'events': [],
                           'availability': motion_detector.availability()}
                if (self._sample_current(frame, generation)
                        and frame.get('goal_revision') == _goal_revision()):
                    await self._broadcast(self._motion_callbacks, unknown,
                                          is_current=lambda: self._sample_current(frame, generation)
                                          and frame.get('goal_revision') == _goal_revision())
        if detection_error is not None:
            raise detection_error

    def _log_motion(self, result):
        from cloud.observability import emit_agent_event
        observations = result.get('observations') or {}
        hand = observations.get('vision.hand_gesture') or {}
        signature = (result.get('camera_session_id'), result.get('goal_revision'),
                     hand.get('gesture'), observations.get('vision.body_posture'), result.get('availability'))
        now = time.monotonic()
        if signature != self._motion_log_state or result.get('events') or now - self._motion_log_at >= 10:
            self._motion_log_state, self._motion_log_at = signature, now
            emit_agent_event('vision.motion', agent_id='go2', session_id='go2-teachings',
                phase='perception', source_frame_id=result.get('source_frame_id'),
                camera_session_id=result.get('camera_session_id'), frame_id=result.get('frame_id'),
                observed_at=result.get('ts'), goal_revision=result.get('goal_revision'),
                observations=result.get('observations'), events=result.get('events'),
                availability=result.get('availability'), timings=result.get('timings'))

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
                goal_revision = _goal_revision() if self._motion_callbacks else None
                captured = frame_provider()
                if inspect.isawaitable(captured):
                    captured = await captured
                if (generation == self._generation
                        and (not self._motion_callbacks or goal_revision == _goal_revision())):
                    await self._sample(captured, wait_detection=False)
            except Exception as exc:
                logger.warning("[Vision] 检测失败: %s", exc)
            next_sample = max(next_sample + self.interval, time.monotonic())
            await asyncio.sleep(max(0.001, next_sample - time.monotonic()))


vision_loop = VisionLoop()
