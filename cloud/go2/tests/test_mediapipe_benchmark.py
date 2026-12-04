"""Benchmark labels distinguish semantic evidence from nonempty unknown maps."""
from scripts.benchmark_go2_mediapipe import _recognized_values


def test_unknown_dimensions_and_neutral_hand_are_not_positive_evidence():
    assert _recognized_values({'observations': {
        'vision.hand_gesture': {'gesture': 'None', 'score': .9},
        'vision.body_posture': {'postures': [], 'body': None, 'arms': 'neutral'},
    }}) == (set(), set())


def test_only_declared_semantic_categories_count_as_positive_evidence():
    assert _recognized_values({'observations': {
        'vision.hand_gesture': {'gesture': 'Thumb_Up', 'score': .9},
        'vision.body_posture': {'postures': ['standing', 'arms_extended', 'neutral']},
    }}) == ({'Thumb_Up'}, {'standing', 'arms_extended'})
