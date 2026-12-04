"""Local-file comparison of existing OpenCV and added MediaPipe inference.

Run with uv run python scripts/benchmark_go2_mediapipe.py --image /tmp/person.jpg
or --video /tmp/actions.mp4. --negative-smoke explicitly uses a blank image and
cannot establish positive-person/gesture inference performance or accuracy.
The script never connects to devices, loads deployment secrets, or writes data.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

from cloud.go2.perception.mediapipe_motion import MediaPipeMotion
from cloud.go2.perception.human_motion import GESTURES, BODY_ACTIONS
from cloud.go2.perception.vision import decode_frame, detect, vision_loop


def _rss_kib():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _distribution(values):
    ordered = sorted(values)
    return {'mean_ms': statistics.mean(values),
            'p95_ms': ordered[max(0, int(np.ceil(.95 * len(ordered))) - 1)]}


def _recognized_values(result):
    observations = result.get('observations') or {}
    hand = observations.get('vision.hand_gesture') or {}
    body = observations.get('vision.body_posture') or {}
    return ({hand['gesture']} if hand.get('gesture') in GESTURES else set(),
            set(body.get('postures') or ()) & set(BODY_ACTIONS))


def _samples(args):
    if args.negative_smoke:
        ok, encoded = cv2.imencode('.jpg', np.zeros((480, 640, 3), dtype=np.uint8))
        if not ok:
            raise ValueError('Could not encode the negative sample')
        for _ in range(args.samples):
            yield encoded.tobytes()
    elif args.image:
        for i in range(args.samples):
            yield args.image[i % len(args.image)].read_bytes()
    else:
        capture = cv2.VideoCapture(str(args.video))
        if not capture.isOpened():
            raise ValueError('Could not open the local video')
        try:
            for i in range(args.samples):
                capture.set(cv2.CAP_PROP_POS_MSEC, i * 1000)
                ok, image = capture.read()
                if not ok:
                    break
                ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 90])
                if not ok:
                    raise ValueError('Could not encode a local video sample')
                yield encoded.tobytes()
        finally:
            capture.release()


def _measure(args, detector=None):
    totals, decodes, opencv, motions, gestures, poses = [], [], [], [], [], []
    evidence_frames = 0
    recognized_gestures, recognized_postures = set(), set()
    before_rss = _rss_kib()
    cpu_started, started = time.process_time(), time.perf_counter()
    for i, jpeg in enumerate(_samples(args), 1):
        before = time.perf_counter()
        image = decode_frame(jpeg)
        decoded = time.perf_counter()
        detect(image, i)
        detected = time.perf_counter()
        if detector is not None:
            result = detector.analyze(image, {'frame_id': i, 'source_frame_id': i,
                'camera_session_id': 'local-benchmark', 'ts': float(i), 'goal_revision': 0})
            timings = result.get('timings', {})
            if 'gesture_ms' in timings:
                gestures.append(timings['gesture_ms'])
            if 'pose_ms' in timings:
                poses.append(timings['pose_ms'])
            hand_values, posture_values = _recognized_values(result)
            recognized_gestures.update(hand_values)
            recognized_postures.update(posture_values)
            if hand_values or posture_values:
                evidence_frames += 1
            motions.append((time.perf_counter() - detected) * 1000)
        decodes.append((decoded - before) * 1000)
        opencv.append((detected - decoded) * 1000)
        totals.append((time.perf_counter() - before) * 1000)
    wall = time.perf_counter() - started
    cpu = time.process_time() - cpu_started
    if not totals:
        raise ValueError('The source yielded no decodable samples')
    report = {'samples': len(totals), 'total': _distribution(totals),
        'decode': _distribution(decodes), 'opencv': _distribution(opencv),
        'cpu_seconds': cpu, 'wall_seconds_including_file_io': wall,
        'cpu_percent_of_one_vcpu': cpu / wall * 100 if wall else None,
        'rss_before_kib': before_rss, 'rss_after_kib': _rss_kib(),
        'process_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'configured_raw_sample_interval_s': vision_loop.interval,
        'estimated_detection_capacity_fps': min(1 / vision_loop.interval, 1000 / statistics.mean(totals)),
        'interval_note': 'Local file timing and configured sampling budget only; latest-frame dropping and concurrent playback require live measurement.'}
    if detector is not None:
        report.update(motion=_distribution(motions), recognized_frames=evidence_frames,
                      recognized_gestures=sorted(recognized_gestures),
                      recognized_postures=sorted(recognized_postures))
        if gestures:
            report['gesture'] = _distribution(gestures)
        if poses:
            report['pose'] = _distribution(poses)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--image', type=Path, action='append', help='Local JPEG; repeat for multiple samples')
    source.add_argument('--video', type=Path, help='Local video, sampled at 1s offsets')
    source.add_argument('--negative-smoke', action='store_true', help='Blank-image loading/negative-path performance only')
    parser.add_argument('--samples', type=int, default=30)
    args = parser.parse_args()
    if not 2 <= args.samples <= 1000:
        parser.error('--samples must be between 2 and 1000')
    for path in (args.image or []) + ([args.video] if args.video else []):
        if not path.is_file():
            parser.error(f'Input must be an existing local file: {path}')
    report = {'cpu_visible': os.cpu_count(), 'negative_smoke': args.negative_smoke,
        'scope': 'Local sample timing only; no live video, motion-loop latency or recognition accuracy acceptance.'}
    detector = MediaPipeMotion()
    try:
        report['baseline'] = _measure(args)
        started = time.perf_counter()
        before_rss = _rss_kib()
        report['availability'] = detector.prepare()
        report['model_load_ms'] = (time.perf_counter() - started) * 1000
        after_rss = _rss_kib()
        report['model_load_rss_delta_kib'] = after_rss - before_rss if after_rss is not None and before_rss is not None else None
        if not all(item['available'] for item in report['availability'].values()):
            report['verification_status'] = 'models_unavailable'
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2
        report['with_mediapipe'] = _measure(args, detector)
        report['verification_status'] = ('negative_path_only' if args.negative_smoke
            or report['with_mediapipe']['recognized_frames'] == 0 else 'local_sample_timing_only')
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        detector.close()


if __name__ == '__main__':
    raise SystemExit(main())
