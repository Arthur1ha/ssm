"""Repeated camera/timer reads reuse declarations, never live facts or edits."""
from copy import deepcopy

from cloud.agents.common.training import catalog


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
