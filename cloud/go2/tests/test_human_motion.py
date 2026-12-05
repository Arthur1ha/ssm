"""Geometry and causal stability checks without models, hardware or storage."""

from copy import deepcopy
import math

import pytest

from cloud.go2.perception.human_motion import MotionStabilizer, classify_posture


def landmarks():
    points = [{'x': .5, 'y': .5, 'visibility': 1., 'presence': 1.} for _ in range(33)]
    coordinates = {11: (.4, .2), 12: (.6, .2), 13: (.4, .35), 14: (.6, .35),
                   15: (.4, .47), 16: (.6, .47), 23: (.4, .5), 24: (.6, .5),
                   25: (.4, .7), 26: (.6, .7), 27: (.4, .9), 28: (.6, .9)}
    for i, (x, y) in coordinates.items():
        points[i].update(x=x, y=y)
    return points


def sample(i, session='camera', ts=None):
    return {'frame_id': i, 'source_frame_id': i, 'camera_session_id': session,
            'ts': float(i if ts is None else ts), 'goal_revision': 1}


def pose(body='standing', arms='neutral', anchor=(.5, .5, .3)):
    return {'body': body, 'arms': arms, 'anchor': anchor}


def gesture(name='Thumb_Up'):
    return {'gesture': name, 'score': .95}


def test_standing_and_independent_arm_poses():
    points = landmarks()
    result = classify_posture(points)
    assert result['body'] == 'standing'
    assert result['arms'] == 'neutral'
    points[13].update(y=.12)
    points[15].update(y=.02)
    result = classify_posture(points)
    assert result['postures'] == ['standing', 'one_hand_raised']
    points[14].update(y=.12)
    points[16].update(y=.02)
    assert classify_posture(points)['postures'] == ['standing', 'both_hands_raised']


def test_arms_extended_requires_straight_visible_arms():
    points = landmarks()
    for index, x in ((13, .25), (15, .1), (14, .75), (16, .9)):
        points[index].update(x=x, y=.2)
    assert classify_posture(points)['arms'] == 'arms_extended'
    points[15]['visibility'] = .2
    result = classify_posture(points)
    assert result['arms'] is None and result['body'] == 'standing'


def test_crouching_needs_both_bent_visible_legs():
    points = landmarks()
    points[23].update(y=.55)
    points[24].update(y=.55)
    points[25].update(x=.25, y=.65)
    points[26].update(x=.75, y=.65)
    assert classify_posture(points)['body'] == 'crouching'
    points[27]['presence'] = .1
    assert classify_posture(points)['body'] is None


def test_frontal_knee_flexion_uses_depth_instead_of_straight_screen_projection():
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    for index in (25, 26):
        world[index]['z'] = -.3
    # From the front both legs project as straight; their actual flexion is
    # in depth. Image-only classification used to report standing here.
    assert classify_posture(points)['body'] == 'standing'
    assert classify_posture(points, world_landmarks=world)['body'] == 'crouching'
    points[27]['visibility'] = .2
    assert classify_posture(points, world_landmarks=world)['body'] is None


@pytest.mark.parametrize('angles', [(45.1, 37.4), (42., 36.), (43.9, 44.5)])
def test_live_deep_crouch_angles_remain_observable_and_keep_the_pending_event(angles):
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    for side, angle in zip(((23, 25, 27), (24, 26, 28)), angles):
        hip, knee, ankle = side
        world[hip].update(y=0.)
        world[knee].update(y=.3)
        world[ankle].update(y=.3 - .3 * math.cos(math.radians(angle)),
                            z=.3 * math.sin(math.radians(angle)))
    quality = {}
    classified = classify_posture(points, world_landmarks=world, diagnostics=quality)
    assert classified['body'] == 'crouching'
    assert quality['knee_angles_deg'] == list(angles)
    tracker = MotionStabilizer()
    assert tracker.observe(sample(1), None, classified)['events'] == []
    confirmed = tracker.observe(sample(2), None, classified)
    assert confirmed['events'] == [{'event_id': 'vision.body_posture',
                                    'values': {'posture': 'crouching'}}]
    held = tracker.observe(sample(3), None, classified)
    assert held['observations']['vision.body_posture']['body'] == 'crouching'
    assert held['events'] == []
    # Joint visibility remains mandatory even for a deep crouch.
    points[27]['visibility'] = .1
    assert classify_posture(points, world_landmarks=world)['body'] is None


def test_invalid_world_pose_cannot_fall_back_to_false_standing():
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    assert classify_posture(points, world_landmarks=world)['body'] == 'standing'
    world[25]['z'] = float('nan')
    assert classify_posture(points, world_landmarks=world)['body'] is None
    assert classify_posture(points, world_landmarks=[])['body'] is None


@pytest.mark.parametrize('score,expected', [(.49, None), (.5, 'standing'), (.6, 'standing')])
def test_joint_confidence_boundary_keeps_geometry_and_visibility_requirements(score, expected):
    points = landmarks()
    world = deepcopy(points)
    for point in world:
        point['z'] = 0.
    for representation in (points, world):
        for point in representation:
            point.update(visibility=score, presence=score)
    assert classify_posture(points, world_landmarks=world)['body'] == expected
    # Lower confidence requirements do not make an offscreen ankle observable.
    points[27]['y'] = 1.2
    assert classify_posture(points, world_landmarks=world)['body'] is None


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -1, 0])
def test_invalid_aspect_is_unknown(value):
    assert classify_posture(landmarks(), aspect_ratio=value)['postures'] == []


def test_invalid_points_do_not_become_standing():
    points = landmarks()
    points[23]['x'] = float('nan')
    assert classify_posture(points)['postures'] == []


def test_visible_raised_arms_do_not_require_visible_hips_or_legs():
    points = landmarks()
    points[13].update(y=.12)
    points[15].update(y=.02)
    points[14].update(y=.12)
    points[16].update(y=.02)
    for index in (23, 24, 25, 26, 27, 28):
        points[index]['visibility'] = .1
    result = classify_posture(points)
    assert result['body'] is None and result['arms'] == 'both_hands_raised'


def test_two_distinct_samples_confirm_and_held_gesture_does_not_repeat():
    tracker = MotionStabilizer()
    assert tracker.observe(sample(1), gesture(), pose())['events'] == []
    assert tracker.observe(sample(1, ts=1.1), gesture(), pose())['events'] == []
    events = tracker.observe(sample(2), gesture(), pose())['events']
    assert events == [{'event_id': 'vision.hand_gesture', 'values': {'gesture': 'Thumb_Up'}},
                      {'event_id': 'vision.body_posture', 'values': {'posture': 'standing'}}]
    assert tracker.observe(sample(3), gesture(), pose())['events'] == []


def test_anchor_reset_cannot_hide_goal_change_from_next_sample():
    tracker = MotionStabilizer()
    tracker.observe(sample(1), gesture(), pose(anchor=(.1, .1, .1)))
    tracker.observe(sample(2), gesture(), pose(anchor=(.9, .9, .1)))
    fresh_goal = {**sample(3), 'goal_revision': 2}
    assert tracker.observe(fresh_goal, gesture(), pose(anchor=(.9, .9, .1)))['events'] == []
    confirmed = tracker.observe({**sample(4), 'goal_revision': 2}, gesture(),
                                pose(anchor=(.9, .9, .1)))
    assert any(event['event_id'] == 'vision.hand_gesture' for event in confirmed['events'])


def test_unknown_does_not_rearm_but_known_neutral_does():
    tracker = MotionStabilizer()
    for i in (1, 2):
        tracker.observe(sample(i), gesture(), None)
    tracker.observe(sample(3), None, None)
    assert tracker.observe(sample(4), gesture(), None)['events'] == []
    assert tracker.observe(sample(5), gesture(), None)['events'] == []
    for i in (6, 7):
        tracker.observe(sample(i), gesture('None'), None)
    tracker.observe(sample(8), gesture(), None)
    assert tracker.observe(sample(9), gesture(), None)['events'][0]['event_id'] == 'vision.hand_gesture'


def test_standing_requires_prior_continuous_crouch_to_emit_complete_action():
    tracker = MotionStabilizer()
    for i in (1, 2):
        assert not any(e['values'].get('posture') == 'crouch_to_stand'
                       for e in tracker.observe(sample(i), None, pose())['events'])
    for i in (3, 4):
        tracker.observe(sample(i), None, pose('crouching'))
    tracker.observe(sample(5), None, pose())
    result = tracker.observe(sample(6), None, pose())
    assert {'event_id': 'vision.body_posture',
            'values': {'posture': 'crouch_to_stand'}} in result['events']
    assert 'crouch_to_stand' in result['observations']['vision.body_posture']['postures']


@pytest.mark.parametrize('interruption', ['unknown', 'session', 'gap', 'person_change'])
def test_discontinuity_cannot_invent_a_crouch_to_stand_transition(interruption):
    tracker = MotionStabilizer()
    for i in (1, 2):
        tracker.observe(sample(i), None, pose('crouching'))
    if interruption == 'unknown':
        tracker.observe(sample(3), None, None)
    start = 10 if interruption == 'gap' else 4
    session = 'other' if interruption == 'session' else 'camera'
    anchor = (.9, .1, .1) if interruption == 'person_change' else (.5, .5, .3)
    results = [tracker.observe(sample(i, session), None, pose(anchor=anchor)) for i in (start, start + 1)]
    assert not any(e['values'].get('posture') == 'crouch_to_stand'
                   for result in results for e in result['events'])


def test_body_and_arms_confirm_independently_and_invalid_sample_is_ignored():
    tracker = MotionStabilizer()
    first = pose(arms='both_hands_raised')
    tracker.observe(sample(1), None, first)
    bad = sample(2)
    bad['ts'] = float('nan')
    assert tracker.observe(bad, None, deepcopy(first))['events'] == []
    result = tracker.observe(sample(3), None, first)
    assert result['observations']['vision.body_posture']['postures'] == ['standing', 'both_hands_raised']


def test_old_goal_candidate_cannot_confirm_new_goal_and_held_values_stay_latched():
    tracker = MotionStabilizer()
    tracker.observe(sample(1), gesture(), None)
    new_goal = {**sample(2), 'goal_revision': 2}
    assert tracker.observe(new_goal, gesture(), None)['events'] == []
    new_goal = {**sample(3), 'goal_revision': 2}
    assert tracker.observe(new_goal, gesture(), None)['events']
    for i in (4, 5):
        assert tracker.observe({**sample(i), 'goal_revision': 3}, gesture(), None)['events'] == []


def test_crouch_history_can_be_reestablished_after_unknown():
    tracker = MotionStabilizer()
    for i in (1, 2):
        tracker.observe(sample(i), None, pose('crouching'))
    tracker.observe(sample(3), None, None)
    for i in (4, 5):
        tracker.observe(sample(i), None, pose('crouching'))
    tracker.observe(sample(6), None, pose())
    assert any(e['values'].get('posture') == 'crouch_to_stand'
               for e in tracker.observe(sample(7), None, pose())['events'])
