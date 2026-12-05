"""Reusable CPU MediaPipe tasks fed only by the existing Go2 camera sampler."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
import time

import cv2

from cloud.go2.perception.human_motion import (
    GESTURES, MIN_MOTION_CONFIDENCE, MOTION_EVENTS, MotionStabilizer, classify_posture,
)

logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]


class MediaPipeMotion:
    """Independent native tasks, with one invocation per model at a time.

    Worker-only prepare/close acquire both model locks before changing tasks.
    reset only invalidates a generation and never blocks the event loop. Each
    branch owns its temporal evidence; posture anchors cannot reset a hand
    observation. Static IMAGE tasks do not track across camera sessions.
    """

    def __init__(self):
        self._lifecycle_lock = threading.Lock()
        self._model_locks = {event: threading.Lock() for event in MOTION_EVENTS}
        self._generation = 0
        self._applied_generations = {event: -1 for event in MOTION_EVENTS}
        self._attempted = False
        self._mp = None
        self._gesture = self._pose = None
        self._stabilizers = {event: MotionStabilizer() for event in MOTION_EVENTS}
        self._status = {event: {'available': False, 'unavailable_reason': '识别模型尚未加载'}
                        for event in MOTION_EVENTS}

    def availability(self):
        return {event: dict(value) for event, value in self._status.items()}

    def _status_for(self, event, available, reason=''):
        self._status[event] = {'available': available, 'unavailable_reason': reason}

    def prepare(self):
        """Explicit, idempotent preparation; another call retries failed models."""
        with self._lifecycle_lock, self._model_locks[MOTION_EVENTS[0]], self._model_locks[MOTION_EVENTS[1]]:
            self._attempted = True
            if os.getenv('GO2_MEDIAPIPE_ENABLED', 'true').strip().lower() not in ('1', 'true', 'yes', 'on'):
                for event in MOTION_EVENTS:
                    self._status_for(event, False, '手势与动作识别已关闭')
                self.reset()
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
                            min_hand_detection_confidence=MIN_MOTION_CONFIDENCE,
                            min_hand_presence_confidence=MIN_MOTION_CONFIDENCE))
                    else:
                        task = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
                            base_options=base, running_mode=vision.RunningMode.IMAGE, num_poses=1,
                            min_pose_detection_confidence=MIN_MOTION_CONFIDENCE,
                            min_pose_presence_confidence=MIN_MOTION_CONFIDENCE,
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
        with self._lifecycle_lock, self._model_locks[MOTION_EVENTS[0]], self._model_locks[MOTION_EVENTS[1]]:
            self._close_models()
            self._attempted = False
            for event in MOTION_EVENTS:
                self._status_for(event, False, '识别模型尚未加载')

    def _analyze(self, image, frame, event):
        if not self._attempted:
            self.prepare()
        generation = self._generation
        with self._model_locks[event]:
            if generation != self._generation:
                return {**frame, 'observations': {}, 'events': [], 'availability': self.availability()}
            stability = self._stabilizers[event]
            if generation != self._applied_generations[event]:
                stability.reset()
                self._applied_generations[event] = generation
            started = time.monotonic()
            gesture = pose = None
            timings = {}
            task = self._gesture if event == MOTION_EVENTS[0] else self._pose
            diagnostics = {'status': 'model_unavailable'}
            if self._mp is not None and task is not None:
                rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
                before = time.monotonic()
                if event == MOTION_EVENTS[0]:
                    try:
                        result = task.recognize(mp_image)
                        categories = result.gestures
                        hand_count = len(getattr(result, 'hand_landmarks', categories))
                        diagnostics = {'status': 'no_gesture_category' if hand_count else 'no_hand_detected',
                                       'hand_count': hand_count}
                        if categories and categories[0]:
                            top = max(categories[0], key=lambda value: value.score)
                            diagnostics.update(status='gesture_below_threshold',
                                               category=top.category_name, score=float(top.score))
                            if top.category_name not in (*GESTURES, 'None'):
                                diagnostics['status'] = 'unsupported_gesture'
                            if top.score >= MIN_MOTION_CONFIDENCE and top.category_name in (*GESTURES, 'None'):
                                gesture = {'gesture': top.category_name, 'score': float(top.score)}
                                diagnostics['status'] = 'awaiting_confirmation'
                    except Exception as exc:
                        diagnostics = {'status': 'inference_failed', 'error_type': type(exc).__name__}
                        logger.warning('[Go2/Motion] 手势推理失败: %s', type(exc).__name__)
                    timings['gesture_ms'] = (time.monotonic() - before) * 1000
                else:
                    try:
                        result = task.detect(mp_image)
                        diagnostics = {'status': 'no_pose_detected', 'pose_count': len(result.pose_landmarks)}
                        if len(result.pose_landmarks) == 1:
                            diagnostics['status'] = 'pose_unclassified'
                            world = getattr(result, 'pose_world_landmarks', None)
                            pose = classify_posture(result.pose_landmarks[0],
                                aspect_ratio=image.shape[1] / image.shape[0],
                                world_landmarks=world[0] if world and len(world) == 1 else [],
                                diagnostics=diagnostics)
                            diagnostics.update(body=pose['body'], arms=pose['arms'])
                            if pose['body'] is not None or pose['arms'] is not None:
                                diagnostics['status'] = 'awaiting_confirmation'
                    except Exception as exc:
                        diagnostics = {'status': 'inference_failed', 'error_type': type(exc).__name__}
                        logger.warning('[Go2/Motion] 人体推理失败: %s', type(exc).__name__)
                    timings['pose_ms'] = (time.monotonic() - before) * 1000
            if generation != self._generation:
                return {**frame, 'observations': {}, 'events': [], 'availability': self.availability()}
            result = stability.observe(frame, gesture, pose)
            # Absence of the other branch is not negative or unknown evidence.
            result['observations'] = {key: value for key, value in result['observations'].items() if key == event}
            result['events'] = [value for value in result['events'] if value['event_id'] == event]
            observed = result['observations'].get(event)
            if observed and (observed.get('gesture') is not None
                             or observed.get('body') is not None or observed.get('arms') is not None):
                diagnostics['status'] = 'confirmed'
            timings['motion_ms'] = (time.monotonic() - started) * 1000
            return {**frame, **result, 'availability': self.availability(), 'timings': timings,
                    'diagnostics': {event: diagnostics}}

    def analyze_gesture(self, image, frame):
        """Analyze only the hand model, independent of posture completion."""
        return self._analyze(image, frame, MOTION_EVENTS[0])

    def analyze_posture(self, image, frame):
        """Analyze only the body model, with its own continuity and history."""
        return self._analyze(image, frame, MOTION_EVENTS[1])

    def analyze(self, image, frame):
        """Sequential combined helper for offline callers and benchmarks."""
        if not self._attempted:
            self.prepare()
        generation = self._generation
        started = time.monotonic()
        hand = self.analyze_gesture(image, frame)
        body = self.analyze_posture(image, frame)
        if generation != self._generation:
            return {**frame, 'observations': {}, 'events': [], 'availability': self.availability()}
        timings = {**hand.get('timings', {}), **body.get('timings', {})}
        timings['motion_ms'] = (time.monotonic() - started) * 1000
        return {**frame, 'observations': {**hand['observations'], **body['observations']},
                'events': [*hand['events'], *body['events']],
                'availability': self.availability(), 'timings': timings,
                'diagnostics': {**hand.get('diagnostics', {}), **body.get('diagnostics', {})}}


motion_detector = MediaPipeMotion()
