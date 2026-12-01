"""Lamp capability changes must preserve the original delegation boundary."""
import pytest

from cloud.peers.policy import permits_skill


@pytest.mark.parametrize('audience', ['steward', 'peer'])
@pytest.mark.parametrize('skill,params,delegated,autonomous', [
    ('set_light_steady', {}, True, True),
    ('set_light_steady', {'brightness': 30}, True, False),
    ('set_light_steady', {'r': 1, 'g': 2, 'b': 3}, True, False),
    ('set_light_steady', {'r': 1, 'g': 2, 'b': 3, 'brightness': 30}, True, False),
    ('turn_off_light', {}, True, True),
    ('turn_off_light', {'brightness': 30}, False, False),
    ('set_light_steady', {'r': 0, 'g': 0, 'b': 0}, False, False),
    ('set_light_steady', {'brightness': 0}, False, False),
    ('set_light_steady', {'r': 1}, False, False),
    ('set_light_steady', {'brightness': True}, False, False),
    ('set_light_state', {'state': 'ON'}, False, False),
    ('set_light_color', {'r': 1, 'g': 2, 'b': 3}, False, False),
    ('blink_light', {}, True, False),
    ('blink_light', {'count': 3}, True, False),
])
def test_lamp_delegation_matrix(audience, skill, params, delegated, autonomous):
    assert permits_skill('esp32_desk_led', skill, params, 'user_delegated', audience=audience) is delegated
    assert permits_skill('esp32_desk_led', skill, params, 'agent_autonomous', audience=audience) is autonomous
    assert permits_skill('esp32_desk_led', skill, params, 'agent_autonomous',
                         audience=audience, activity_authorized=True) is autonomous


@pytest.mark.parametrize('origin,audience', [('peer_message', 'peer'), ('user_delegated', 'browser'),
                                           ('admin', 'steward')])
def test_lamp_skill_never_infers_authority_from_untrusted_origin(origin, audience):
    assert not permits_skill('esp32_desk_led', 'set_light_steady', {}, origin, audience=audience)
