"""Reusable CPU MediaPipe tasks fed only by the existing Go2 camera sampler."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
import time

import cv2

from cloud.go2.perception.human_motion import GESTURES, MOTION_EVENTS, MotionStabilizer, classify_posture

logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]


class MediaPipeMotion:
    """One instance, one native invocation at a time, no internal camera loop.

    prepare/close/analyze run on a worker. reset only invalidates a generation,
    so stopping a connection never waits for an in-flight native call on the
    event loop. Static IMAGE tasks avoid native tracking across camera sessions;
    all temporal evidence is explicit in MotionStabilizer.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._generation = 0
        self._applied_generation = -1
        self._attempted = False
        self._mp = None
        self._gesture = self._pose = None
        self._stability = MotionStabilizer()
        self._status = {event: {'available': False, 'unavailable_reason': '识别模型尚未加载'}
                        for event in MOTION_EVENTS}

    def availability(self):
        return {event: dict(value) for event, value in self._status.items()}

    def _status_for(self, event, available, reason=''):
        self._status[event] = {'available': available, 'unavailable_reason': reason}

    def prepare(self):
        """Explicit, idempotent preparation; another call retries failed models."""
        with self._lock:
            self._attempted = True
            if os.getenv('GO2_MEDIAPIPE_ENABLED', 'true').strip().lower() not in ('1', 'true', 'yes', 'on'):
                for event in MOTION_EVENTS:
                    self._status_for(event, False, '手势与动作识别已关闭')
                self._close_models()
                return self.availability()
            try:
                import mediapipe as mp
                from mediapipe.tasks import python
                from mediapipe.tasks.python import vision
                self._mp = mp
            except Exception as exc:
                for event in MOTION_EVENTS:
                    self._status_for(event, False, 'MediaPipe 运行库不可用')
                logger.warning('[Go2/Motion] MediaPipe 初始化失败: %s', type(exc).__name__)
                return self.availability()
            specs = (
                ('_gesture', 'GO2_GESTURE_MODEL_PATH', 'gesture_recognizer.task', (MOTION_EVENTS[0],)),
                ('_pose', 'GO2_POSE_MODEL_PATH', 'pose_landmarker_lite.task', MOTION_EVENTS[1:]),
            )
            for attribute, variable, filename, events in specs:
                if getattr(self, attribute) is not None:
                    continue
                path = Path(os.getenv(variable, str(_ROOT / 'cloud/go2/models' / filename))).expanduser()
                if not path.is_absolute():
                    path = _ROOT / path
                if not path.is_file():
                    for event in events:
                        self._status_for(event, False, f'未准备识别模型：{filename}')
                    continue
                try:
                    base = python.BaseOptions(model_asset_path=str(path), delegate=python.BaseOptions.Delegate.CPU)
                    if attribute == '_gesture':
                        task = vision.GestureRecognizer.create_from_options(vision.GestureRecognizerOptions(
                            base_options=base, running_mode=vision.RunningMode.IMAGE, num_hands=1,
                            min_hand_detection_confidence=.65, min_hand_presence_confidence=.65))
                    else:
                        task = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
                            base_options=base, running_mode=vision.RunningMode.IMAGE, num_poses=1,
                            min_pose_detection_confidence=.65, min_pose_presence_confidence=.65,
                            output_segmentation_masks=False))
                    setattr(self, attribute, task)
                    for event in events:
                        self._status_for(event, True)
                except Exception as exc:
                    for event in events:
                        self._status_for(event, False, f'识别模型加载失败：{filename}')
                    logger.warning('[Go2/Motion] %s 加载失败: %s', filename, type(exc).__name__)
            return self.availability()

    def reset(self):
        self._generation += 1

    def _close_models(self):
        for attribute in ('_gesture', '_pose'):
            task = getattr(self, attribute)
            setattr(self, attribute, None)
            if task is not None:
                try:
                    task.close()
                except Exception as exc:
                    logger.warning('[Go2/Motion] 释放模型失败: %s', type(exc).__name__)

    def close(self):
        self.reset()
        with self._lock:
            self._close_models()
            self._attempted = False
            for event in MOTION_EVENTS:
                self._status_for(event, False, '识别模型尚未加载')

    def analyze(self, image, frame):
        """Return bounded semantic facts, never raw landmarks or image data."""
        if not self._attempted:
            self.prepare()
        with self._lock:
            generation = self._generation
            if generation != self._applied_generation:
                self._stability.reset()
                self._applied_generation = generation
            started = time.monotonic()
            gesture = pose = None
            timings = {}
            if self._mp is not None and (self._gesture is not None or self._pose is not None):
                rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
                if self._gesture is not None:
                    before = time.monotonic()
                    try:
                        result = self._gesture.recognize(mp_image)
                        categories = result.gestures
                        if categories and categories[0]:
                            top = max(categories[0], key=lambda value: value.score)
                            if top.score >= .7 and top.category_name in (*GESTURES, 'None'):
                                gesture = {'gesture': top.category_name, 'score': float(top.score)}
                    except Exception as exc:
                        logger.warning('[Go2/Motion] 手势推理失败: %s', type(exc).__name__)
                    timings['gesture_ms'] = (time.monotonic() - before) * 1000
                if self._pose is not None:
                    before = time.monotonic()
                    try:
                        result = self._pose.detect(mp_image)
                        if len(result.pose_landmarks) == 1:
                            world = getattr(result, 'pose_world_landmarks', None)
                            pose = classify_posture(result.pose_landmarks[0],
                                aspect_ratio=image.shape[1] / image.shape[0],
                                world_landmarks=world[0] if world and len(world) == 1 else [])
                    except Exception as exc:
                        logger.warning('[Go2/Motion] 人体推理失败: %s', type(exc).__name__)
                    timings['pose_ms'] = (time.monotonic() - before) * 1000
            if generation != self._generation:
                return {**frame, 'observations': {}, 'events': [], 'availability': self.availability()}
            result = self._stability.observe(frame, gesture, pose)
            timings['motion_ms'] = (time.monotonic() - started) * 1000
            return {**frame, **result, 'availability': self.availability(), 'timings': timings}


motion_detector = MediaPipeMotion()
