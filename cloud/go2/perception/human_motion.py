"""Small, conservative posture rules and sample-based motion event stability.

These observations describe the visible person, never the robot's body state,
identity, permissions, or a position in the robot's navigation frame.
"""

from __future__ import annotations

import math

GESTURES = ('Closed_Fist', 'Open_Palm', 'Pointing_Up', 'Thumb_Down',
            'Thumb_Up', 'Victory', 'ILoveYou')
POSTURES = ('standing', 'crouching', 'one_hand_raised', 'both_hands_raised', 'arms_extended')
BODY_ACTIONS = (*POSTURES, 'crouch_to_stand')
MOTION_EVENTS = ('vision.hand_gesture', 'vision.body_posture')
MIN_MOTION_CONFIDENCE = .5


def _point(landmarks, index, aspect):
    if len(landmarks) <= index:
        return None
    item = landmarks[index]
    get = item.get if isinstance(item, dict) else lambda name, default=None: getattr(item, name, default)
    x, y = get('x'), get('y')
    visibility, presence = get('visibility', 1.), get('presence', 1.)
    if (any(type(v) not in (int, float) or not math.isfinite(v)
            for v in (x, y, visibility, presence))
            or visibility < MIN_MOTION_CONFIDENCE or presence < MIN_MOTION_CONFIDENCE
            or not 0 <= x <= 1 or not 0 <= y <= 1):
        return None
    return x * aspect, y


def _distance(a, b):
    return math.dist(a, b)


def _angle(a, b, c):
    ab, cb = _distance(a, b), _distance(c, b)
    if min(ab, cb) < 1e-6:
        return None
    value = sum((x - y) * (z - y) for x, y, z in zip(a, b, c)) / (ab * cb)
    return math.degrees(math.acos(max(-1., min(1., value))))


def _world_point(landmarks, index):
    if len(landmarks) <= index:
        return None
    item = landmarks[index]
    get = item.get if isinstance(item, dict) else lambda name, default=None: getattr(item, name, default)
    point = tuple(get(axis) for axis in ('x', 'y', 'z'))
    confidence = (get('visibility', 1.), get('presence', 1.))
    if (any(type(v) not in (int, float) or not math.isfinite(v) for v in (*point, *confidence))
            or any(value < MIN_MOTION_CONFIDENCE for value in confidence)):
        return None
    return point


def classify_posture(landmarks, *, aspect_ratio=1., world_landmarks=None, diagnostics=None):
    """Independent body/arm dimensions; missing evidence remains unknown.

    Prefer model-space knee angles: frontal knee flexion can disappear in the
    screen projection. Image visibility still gates every joint. An explicitly
    supplied but incomplete world pose is unknown, never a straight-leg fallback.
    """
    result = {'body': None, 'arms': None, 'postures': [], 'anchor': None}
    quality = diagnostics if diagnostics is not None else {}
    quality.update(body_reason='invalid_geometry', arms_reason='invalid_geometry')
    if type(aspect_ratio) not in (int, float) or not math.isfinite(aspect_ratio) or aspect_ratio <= 0:
        return result
    p = {i: _point(landmarks, i, aspect_ratio) for i in (11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28)}
    quality['unusable_image_joints'] = [i for i, point in p.items() if point is None]
    if not all(p[i] is not None for i in (11, 12)):
        quality.update(body_reason='shoulders_unobservable', arms_reason='shoulders_unobservable')
        return result
    shoulders = tuple((p[11][j] + p[12][j]) / 2 for j in (0, 1))
    hips = (tuple((p[23][j] + p[24][j]) / 2 for j in (0, 1))
            if p[23] is not None and p[24] is not None else None)
    # Upper-body gestures remain observable when the legs/hips are cropped.
    torso = _distance(shoulders, hips) if hips else 1.5 * _distance(p[11], p[12])
    if torso < .04 or hips and hips[1] <= shoulders[1] + .2 * torso:
        return result
    result['anchor'] = (shoulders[0] / aspect_ratio, shoulders[1], torso)
    quality.update(body_reason='leg_joints_unobservable', arms_reason='arm_joints_unobservable')
    if all(p[i] is not None for i in (13, 14, 15, 16)):
        raised = [p[w][1] < p[s][1] - .25 * torso and p[e][1] < p[s][1] + .3 * torso
                  for s, e, w in ((11, 13, 15), (12, 14, 16))]
        lowered = [p[w][1] > p[s][1] + .15 * torso for s, w in ((11, 15), (12, 16))]
        if all(raised):
            result['arms'] = 'both_hands_raised'
        elif any(raised) and all(up or down for up, down in zip(raised, lowered)):
            result['arms'] = 'one_hand_raised'
        else:
            extended = all(abs(p[w][1] - p[s][1]) < .3 * torso
                           and abs(p[e][1] - p[s][1]) < .3 * torso
                           and abs(p[w][0] - p[s][0]) > .6 * torso
                           and (_angle(p[s], p[e], p[w]) or 0) >= 150
                           for s, e, w in ((11, 13, 15), (12, 14, 16)))
            result['arms'] = 'arms_extended' if extended else 'neutral' if all(lowered) else None
        quality['arms_reason'] = 'classified' if result['arms'] else 'arm_geometry_unclassified'
    if hips is not None and all(p[i] is not None for i in (25, 26, 27, 28)):
        legs = p if world_landmarks is None else {i: _world_point(world_landmarks, i)
                                                  for i in (23, 24, 25, 26, 27, 28)}
        quality['unusable_world_joints'] = ([i for i, point in legs.items() if point is None]
                                             if world_landmarks is not None else [])
        quality['body_reason'] = 'world_joints_unobservable'
        angles = ([_angle(legs[h], legs[k], legs[a]) for h, k, a in ((23, 25, 27), (24, 26, 28))]
                  if all(legs[i] is not None for i in (23, 24, 25, 26, 27, 28)) else [])
        if angles and all(angle is not None for angle in angles):
            quality['knee_angles_deg'] = [round(angle, 1) for angle in angles]
            quality['body_reason'] = 'leg_geometry_unclassified'
            if (all(angle >= 155 for angle in angles)
                    and all(p[h][1] < p[k][1] < p[a][1] for h, k, a in ((23, 25, 27), (24, 26, 28)))):
                result['body'] = 'standing'
            # Deep crouches can have knee angles below 45 degrees. Keep
            # degenerate geometry unknown, without discarding deeper flexion.
            elif (all(0 < angle <= 135 for angle in angles)
                  and all(p[k][1] < p[a][1] for k, a in ((25, 27), (26, 28)))):
                result['body'] = 'crouching'
            if result['body']:
                quality['body_reason'] = 'classified'
    result['postures'] = [value for value in (result['body'], result['arms']) if value in POSTURES]
    return result


class MotionStabilizer:
    """Two distinct consecutive captures confirm a value; unknown never rearms.

    No wall-clock heartbeat, copied image, inference timestamp, or cached model
    result can confirm a second sample. Long gaps and camera-session changes
    discard all temporal evidence.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._source = None
        self._last_ts = None
        self._candidates = {}
        self._confirmed = {}
        self._body_history = None
        self._anchor = None
        self._goal_revision = None

    def _confirm(self, key, value):
        if value is None:
            self._candidates.pop(key, None)
            return False
        previous, count = self._candidates.get(key, (None, 0))
        self._candidates[key] = (value, count + 1 if value == previous else 1)
        if self._candidates[key][1] < 2 or self._confirmed.get(key) == value:
            return False
        self._confirmed[key] = value
        return True

    def observe(self, frame, gesture, pose):
        source = (frame.get('camera_session_id'), frame.get('source_frame_id'))
        ts = frame.get('ts')
        if (not isinstance(source[0], str) or not source[0] or type(source[1]) is not int
                or type(ts) not in (int, float) or not math.isfinite(ts)):
            return {'observations': {}, 'events': []}
        if self._source is not None:
            if source[0] == self._source[0] and (source[1] <= self._source[1] or ts <= self._last_ts):
                return {'observations': {}, 'events': []}
            if source[0] != self._source[0] or ts - self._last_ts > 3.5:
                self.reset()
        revision = frame.get('goal_revision')
        if self._goal_revision is not None and revision != self._goal_revision:
            # Already-held poses remain latched, but old-goal candidates and
            # crouch history cannot confirm a new-goal event.
            self._candidates.clear()
            self._body_history = None
        anchor = pose.get('anchor') if pose else None
        if self._anchor and anchor:
            old, new = self._anchor, anchor
            if (math.hypot(old[0] - new[0], old[1] - new[1]) > max(.25, old[2])
                    or not .5 <= new[2] / old[2] <= 2):
                self.reset()
        # Anchor discontinuity also resets temporal state; retain this sample's
        # goal so a later goal cannot inherit its first confirmation frame.
        self._goal_revision = revision
        self._source, self._last_ts = source, ts
        if anchor:
            self._anchor = anchor
        events, observations = [], {key: None for key in MOTION_EVENTS}
        name = gesture.get('gesture') if gesture is not None else None
        if self._confirm('gesture', name) and name in GESTURES:
            events.append({'event_id': MOTION_EVENTS[0], 'values': {'gesture': name}})
        if name in (*GESTURES, 'None') and self._confirmed.get('gesture') == name:
            observations[MOTION_EVENTS[0]] = {'gesture': name, 'score': gesture.get('score')}
        current, dimensions = [], {'body': None, 'arms': None}
        for dimension in ('body', 'arms'):
            value = pose.get(dimension) if pose else None
            if dimension == 'body' and value is None:
                self._body_history = None
            changed = self._confirm(dimension, value)
            if changed:
                if value in POSTURES:
                    events.append({'event_id': MOTION_EVENTS[1], 'values': {'posture': value}})
                if dimension == 'body':
                    if value == 'standing' and self._body_history == 'crouching':
                        events.append({'event_id': MOTION_EVENTS[1],
                                       'values': {'posture': 'crouch_to_stand'}})
                        current.append('crouch_to_stand')
                    self._body_history = value
            if value in POSTURES and self._confirmed.get(dimension) == value:
                current.append(value)
            if value is not None and self._confirmed.get(dimension) == value:
                dimensions[dimension] = value
                if dimension == 'body' and self._candidates.get(dimension, (None, 0))[1] >= 2:
                    self._body_history = value
        if pose is not None:
            observations[MOTION_EVENTS[1]] = {'postures': current, **dimensions}
        return {'observations': observations, 'events': events}
