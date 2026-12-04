import asyncio
import logging
import math
import time
from collections import OrderedDict
from typing import Callable, NotRequired, TypedDict

import cv2
import numpy as np
from cloud.agents.common.runner import invoke_blocking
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

OnFrameCallback = Callable[[VisionFrame], None]
OnCameraCallback = Callable[[CameraFrame], None]
OnMotionCallback = Callable[[dict], None]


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

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval
        self.latest: VisionFrame | None = None
        self._callbacks: list[OnFrameCallback] = []
        self._camera_callbacks: list[OnCameraCallback] = []
        self._motion_callbacks: list[OnMotionCallback] = []
        self.latest_motion: dict | None = None
        self._task: asyncio.Task | None = None
        self._generation = 0
        self._next_frame_id = 1
        self._frames: OrderedDict[int, bytes] = OrderedDict()
        self._last_source: tuple | None = None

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

    def start(self, frame_provider: Callable[[], tuple[bytes, dict] | None]) -> None:
        if self._task and not self._task.done():
            return
        self._generation += 1
        self._last_source = None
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
        motion_detector.reset()
        logger.info("[Vision] 检测循环已停止")

    def get_frame(self, frame_id: int | None = None) -> bytes | None:
        if frame_id is None:
            frame_id = self.latest["frame_id"] if self.latest else None
        return self._frames.get(frame_id) if frame_id is not None else None

    def latest_frame_pair(self) -> tuple[VisionFrame | None, bytes | None]:
        frame = self.latest
        if not frame_is_fresh(frame):
            return None, None
        return frame, self.get_frame(frame["frame_id"] if frame else None)

    async def _sample(self, captured: tuple[bytes, dict] | None) -> None:
        """Process one new source frame; repeated/stalled captures are not events."""
        if captured is None:
            return
        frame_bytes, meta = captured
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
        if self._motion_callbacks:
            frame['goal_revision'] = _goal_revision()
        self._last_source = source
        self._frames[frame_id] = frame_bytes
        # Keep two recent raw frames plus the original of the current detection.
        pinned = self.latest['frame_id'] if self.latest else None
        for old in list(self._frames)[:-2]:
            if old != pinned:
                del self._frames[old]
        self._broadcast(self._camera_callbacks, frame)
        if not (self._callbacks or self._motion_callbacks) or generation != self._generation:
            return
        # One decode serves all local detectors. Raw observers already received
        # their source frame; each semantic detector publishes independently.
        image = await invoke_blocking(decode_frame, frame_bytes) if self._motion_callbacks else None
        detection_error = None
        if self._callbacks:
            try:
                result: VisionFrame = await invoke_blocking(detect, image if image is not None else frame_bytes, frame_id)
                # Inference completion never renews a captured observation.
                result.update(frame)
                if (generation != self._generation or self._last_source != source
                        or not frame_is_fresh(result)):
                    return
                self.latest = result
                self._broadcast(self._callbacks, result)
            except Exception as exc:
                detection_error = exc
        if (generation == self._generation and self._last_source == source
                and frame_is_fresh(frame) and self._motion_callbacks
                and frame.get('goal_revision') == _goal_revision()):
            try:
                result = await invoke_blocking(motion_detector.analyze, image, frame)
                if (generation == self._generation and self._last_source == source
                        and frame_is_fresh(frame) and frame.get('goal_revision') == _goal_revision()):
                    self.latest_motion = result
                    self._broadcast(self._motion_callbacks, result)
                else:
                    motion_detector.reset()
            except Exception as exc:
                logger.warning('[Vision] 手势/动作识别失败: %s', type(exc).__name__)
                unknown = {**frame, 'observations': {}, 'events': [],
                           'availability': motion_detector.availability()}
                if (generation == self._generation and self._last_source == source and frame_is_fresh(frame)
                        and frame.get('goal_revision') == _goal_revision()):
                    self._broadcast(self._motion_callbacks, unknown)
        if detection_error is not None:
            raise detection_error

    @staticmethod
    def _broadcast(callbacks, result) -> None:
        for cb in list(callbacks):
            try:
                cb(result)
            except Exception as exc:
                logger.warning("[Vision] 回调异常: %s", exc)

    async def _run(self, frame_provider: Callable[[], tuple[bytes, dict] | None]) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self._sample(frame_provider())
            except Exception as exc:
                logger.warning("[Vision] 检测失败: %s", exc)


vision_loop = VisionLoop()
