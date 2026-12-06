"""One public navigation goal spans Card, teaching schema and completion proof."""
import pytest

from cloud.go2.card import _build_go2_card
from cloud.go2.navigation.contract import navigation_schema, validate_navigation_goal
from cloud.peers.gateway import _validate_schema
from cloud.go2.tools.registry import TOOL_REGISTRY, target_navigation_complete


def test_navigation_card_exposes_one_complete_skill_and_keeps_relative_movement_separate():
    card = _build_go2_card()
    composed = [skill for skill in card['skills'] if skill.get('composable')]
    assert {skill['invoke']['action'] for skill in composed} == {'NAVIGATE', 'MOVE'}
    navigation, = [skill for skill in composed if skill['invoke']['action'] == 'NAVIGATE']
    assert navigation['id'] == 'go2_navigate'
    assert navigation['params_schema']['properties']['target_type']['enum'] == ['visual', 'location', 'coordinate']
    assert 'localization_session_id' in navigation['params_schema']['dependentRequired']['x']
    assert navigation['params_schema']['properties']['localization_session_id']['readOnly']
    assert not {'go2_navigate_to', 'go2_navigate_to_coordinate', 'go2_navigate_to_visible_target',
                'go2_find_object'} & TOOL_REGISTRY.keys()
    edges = [edge for region in card['state_machine']['regions'] for edge in region.get('transitions', [])]
    assert len([edge for edge in edges if edge.get('action') == 'NAVIGATE']) == 1
    assert not any(edge.get('action') in {'NAVIGATE_COORDINATE', 'VISUAL_NAVIGATE', 'FIND_OBJECT'} for edge in edges)


def test_destination_variants_keep_their_meaning_and_coordinate_session_binding():
    for params in ({'target_type': 'visual', 'target': '面前的人'},
                   {'target_type': 'location', 'target': '门口'},
                   {'target_type': 'coordinate', 'x': 1, 'y': 2, 'localization_session_id': 'current-map'}):
        assert validate_navigation_goal(params, require_localization_session=True) == params
    with pytest.raises(ValueError, match='localization_session'):
        validate_navigation_goal({'target_type': 'coordinate', 'x': 1, 'y': 2}, require_localization_session=True)
    with pytest.raises(ValueError, match='coordinate_parameters'):
        validate_navigation_goal({'target_type': 'visual', 'target': '人', 'x': 1, 'y': 2})


@pytest.mark.parametrize('params', [
    {'target_type': 'visual', 'target': '人'},
    {'target_type': 'location', 'target': '门口'},
    {'target_type': 'coordinate', 'x': 1, 'y': 2, 'localization_session_id': 'map'},
])
def test_card_navigation_variants_accept_complete_matching_parameters(params):
    _validate_schema(navigation_schema(require_localization_session=True), params)


@pytest.mark.parametrize('params', [
    {'target_type': 'visual'},
    {'target_type': 'location', 'target': '门口', 'decision_reason': '看到了门'},
    {'target_type': 'visual', 'target': '人', 'x': 1, 'y': 2, 'localization_session_id': 'map'},
    {'target_type': 'coordinate', 'x': 1, 'y': 2},
    {'target_type': 'coordinate', 'x': 1, 'y': 2, 'localization_session_id': 'map', 'target': '门口'},
])
def test_card_navigation_variants_reject_missing_or_mixed_destination_parameters(params):
    with pytest.raises(ValueError):
        _validate_schema(navigation_schema(require_localization_session=True), params)


def test_visual_completion_does_not_depend_on_a_second_public_tool_receipt():
    receipt = {'result': 'ok', 'target_type': 'visual', 'target': '人', 'task_id': 'one-navigation',
        'confirmation': 'visual_nearby', 'found': True, 'outcome': 'nearby', 'stop': {'result': 'ok'}, 'arrived': True}
    assert target_navigation_complete(receipt, '人')
    assert not target_navigation_complete({**receipt, 'arrived': False}, '人')
    assert not target_navigation_complete({**receipt, 'stop': {'result': 'unknown'}}, '人')
