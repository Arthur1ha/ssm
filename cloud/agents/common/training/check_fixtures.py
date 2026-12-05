"""Pure behaviors and separate policies derived from real device declarations."""
from cloud.agents.common.training.catalog import catalog_for


def person_greeting_fixture():
    from cloud.go2.card import _build_go2_card
    catalog = catalog_for(_build_go2_card())
    edge = next(e for e in catalog['transitions'] if e['trigger'] == 'Hello' and e['src'] == 'standing')
    record = {
        'teaching_id': 'test-teaching', 'unit_id': catalog['unit_id'], 'space_id': 'main',
        'name': 'test teaching', 'source_text': 'test', 'capability_hash': catalog['hash'],
        'history': [], 'created_at': 0, 'updated_at': 0, 'schema_version': 2,
        'revision': 1, 'loaded_revision': 1, 'desired_status': 'enabled',
        'definition': {
            'steps': [{'transition_ids': [edge['id']], 'conditions': [], 'defaults': {}}],
            'origins': ['user_delegated', 'agent_autonomous'], 'reusable': True,
            'cooldown_s': None, 'trigger': None, 'situation': None, 'emotion': None,
        },
    }
    policy = {'schema_version': 1, 'policy_id': 'person-greeting', 'unit_id': catalog['unit_id'],
              'space_id': 'main', 'revision': 1, 'name': '看到人时打招呼',
              'capability_hash': catalog['hash'], 'desired_status': 'enabled',
              'created_at': 0, 'updated_at': 0, 'history': [], 'definition': {
                  'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}},
                  'mode': 'fixed', 'instructions': '', 'candidates': [{
                      'teaching_id': record['teaching_id'], 'revision': 1,
                      'conditions': [], 'situation': ''}]}}
    return {'catalog': catalog, 'records': [record], 'policies': [policy],
            'event': {'id': 'vision.person_presence', 'event_id': 'frame:1', 'ts': 100,
                      'deadline': 105, 'values': {'detected': True}},
            'facts': {'state_fresh': True, 'state': {'body_state': 'standing', 'activity_state': 'active'}}}
