"""Repeated camera/timer reads reuse declarations, never live facts or edits."""
from copy import deepcopy

import pytest

from cloud.agents.common.training import catalog
from cloud.agents.common.training.policy import step_parameters, validate_definition


def card():
    return {'unit_id': 'test-camera', 'observations': [], 'skills': [],
            'state_machine': {'regions': [{'id': 'body', 'state_field': 'body_state',
                'states': ['standing', 'lying'], 'transitions': [
                    {'src': 'standing', 'dst': 'lying', 'trigger': 'Sit', 'action': 'Sit'}]}]}}


def test_repeated_live_state_reads_build_declarations_once(monkeypatch):
    catalog._declared_catalog.cache_clear()
    builds = []
    original = catalog._build_catalog
    def build(value):
        builds.append(True)
        return original(value)
    monkeypatch.setattr(catalog, '_build_catalog', build)
    for index in range(20):
        value = catalog.catalog_for({**card(), 'state': {
            'connected': True, 'localization_session_id': str(index)}}, source_cards={})
        assert value['bindings']['localization_session_id'] == str(index)
    assert len(builds) == 1
    assert 'bindings' not in catalog.catalog_for(card(), source_cards={})


def test_cached_results_are_isolated_and_capability_edits_are_immediate():
    source = card()
    first = catalog.catalog_for(source, source_cards={})
    expected = deepcopy(first)
    first['transitions'][0]['events'].append('invented')
    first['state_fields']['body_state']['enum'].append('invented')
    assert catalog.catalog_for(source, source_cards={}) == expected
    source['state_machine']['regions'][0]['transitions'][0]['action'] = 'Changed'
    assert catalog.catalog_for(source, source_cards={})['hash'] != expected['hash']


def test_provider_health_is_fresh_without_changing_capability_hash():
    source = card()
    source['observations'] = [{'id': 'vision.person_presence', 'name': 'person',
                               'fields': {'detected': 'boolean'}, 'available': False}]
    first = catalog.catalog_for(source, source_cards={})
    source['observations'][0]['available'] = True
    second = catalog.catalog_for(source, source_cards={})
    assert second['hash'] == first['hash']
    assert second['events'][0]['available'] is True


def test_message_targets_follow_space_without_invalidating_device_behaviors():
    sender = card()
    peer = {'unit_id': 'lamp', 'agent_type': 'actuator', 'online': False}
    sensor = {'unit_id': 'sensor', 'agent_type': 'sensor'}
    available = catalog.catalog_for(sender, source_cards=[sender, sensor, peer])
    edge = next(row for row in available['transitions'] if row.get('cloud_action'))
    assert edge['src'] == edge['dst'] == 'standing'
    params = {'target': 'lamp', 'content': '一起玩吗？'}
    definition = validate_definition({'steps': [{'transition_ids': [edge['id']], 'defaults': params}],
                                      'origins': ['user_delegated'], 'reusable': True}, available)
    record = {'definition': definition}
    assert step_parameters(record, available, 0)['params'] == params
    for change in ({'target': 'sensor'}, {'target': sender['unit_id']}, {'content': ' '},
                   {'content': '字' * 1001}, {'reply_to': 'invented'}):
        edited = deepcopy(definition)
        edited['steps'][0]['defaults'].update(change)
        with pytest.raises(ValueError):
            validate_definition(edited, available)
    with pytest.raises(ValueError, match='message_parameters_require_revision'):
        step_parameters(record, available, 0, {'content': '换个内容'})
    removed = catalog.catalog_for(sender, source_cards=[sender, sensor])
    assert removed['hash'] == available['hash']
    with pytest.raises(ValueError, match='outside the skill choices'):
        validate_definition(definition, removed)
