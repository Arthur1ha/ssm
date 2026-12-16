"""Build a deterministic training catalog from device Card declarations."""
from copy import deepcopy
from functools import lru_cache
import hashlib
import json

from cloud.agents.common.training.events import (
    SHARED_EVENTS, DEVICE_EVENT_IDS, event_sources_for,
)
from cloud.agents.common.training.colors import COLOR_MATCHING
from cloud.agents.common.training.timers import TIMER_EVENT


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def transition_id(region, edge):
    identity = [region, edge['src'], edge['dst'], edge['trigger'], edge.get('action', ''),
                {key: edge.get('params', {}).get(key) for key in sorted(edge.get('training_fixed_params', []))}]
    return 'tr_' + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:24]


def declaration_key(card):
    declaration = {key: card[key] for key in (
        'unit_id', 'state_machine', 'skills', 'observations') if key in card}
    return json.dumps(declaration, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def catalog_for(card: dict, *, source_cards=None, source_partitions=None) -> dict:
    # Cache only current declarations. Live state and peer sources are projected
    # afresh and never cached as authorization or observation.
    result = deepcopy(_declared_catalog(declaration_key(card)))
    state = card.get('state') or {}
    token = state.get('localization_session_id')
    if state.get('connected') is True and isinstance(token, str) and token:
        result['bindings'] = {'localization_session_id': token}
    result['event_sources'] = (event_sources_for(card, source_cards) if source_partitions is None
                              else event_sources_for(card, source_cards, source_partitions=source_partitions))
    _add_peer_messages(result)
    return result


def _add_peer_messages(catalog):
    """Bind communication to editable positions without changing the device Card."""
    positions = {(edge['region'], edge['src']): edge for edge in catalog['transitions']
                 if edge['trainable']}
    if not positions:
        return
    targets = [row['unit_id'] for row in catalog['event_sources']]
    schema = {'type': 'object', 'additionalProperties': False, 'required': ['target', 'content'],
              'properties': {'target': {'type': 'string', 'enum': targets, 'title': '接收设备'},
                             'content': {'type': 'string', 'minLength': 1, 'maxLength': 1000,
                                         'title': '消息内容'}}}
    for (region, src), source in sorted(positions.items()):
        edge = {'region': region, 'src': src, 'dst': src, 'completion_state': src,
                'action': 'send_message', 'trigger': 'send_message', 'cloud_action': True,
                'state_field': source['state_field'], 'parent': source['parent'],
                'source_label': source['source_label'], 'destination_label': source['source_label'],
                'trainable': True, 'goal_eligible': False, 'selector_params': {}, 'fixed_params': [],
                'conditions': list(catalog['state_fields']), 'params_schema': deepcopy(schema),
                'events': [event['id'] for event in catalog['events']]}
        edge['id'] = transition_id(region, edge)
        catalog['transitions'].append(edge)
    catalog['presentation']['actions']['send_message'] = '发送消息'
    catalog['presentation']['parameters']['send_message'] = {'target': '接收设备', 'content': '消息内容'}


@lru_cache(maxsize=4)
def _declared_catalog(key):
    return _build_catalog(json.loads(key))


def _build_catalog(card: dict) -> dict:
    machine = card.get('state_machine') or {}
    regions = machine.get('regions', [])
    region_fields = {region['id']: region['state_field'] for region in regions}
    skills = {s.get('invoke', {}).get('action'): s.get('params_schema', {}) for s in card.get('skills', [])}
    fields = {r['state_field']: {'type': 'string', 'enum': list(r['states']),
                                'label': r.get('label', r['state_field']),
                                'labels': {key: (r.get('views', {}).get(key) or {}).get('label', key)
                                           for key in r['states']}}
              for r in regions if r.get('state_field') and r.get('states')}
    fields['requester_is_owner'] = {'type': 'boolean'}
    events = deepcopy(card.get('observations', []))
    transitions = []
    for region in regions:
        for edge in region.get('transitions', []):
            action = edge.get('action') or ''
            # Go2 actions and life transitions have fixed parameters; only
            # parameterized public skills contribute a schema.
            schema = deepcopy(skills.get(action) or {'type': 'object', 'properties': {}, 'additionalProperties': False})
            completions = [candidate['dst'] for candidate in region.get('transitions', [])
                           if candidate['src'] == edge['dst'] and candidate.get('trigger') == 'action_completed']
            completion_state = edge.get('completion_state') or (completions[0] if len(set(completions)) == 1 else edge['dst'])
            item = {'id': transition_id(region['id'], edge), 'region': region['id'],
                'src': edge['src'], 'dst': edge['dst'], 'action': action,
                'source_label': (region.get('views', {}).get(edge['src']) or {}).get('label', edge['src']),
                'destination_label': (region.get('views', {}).get(edge['dst']) or {}).get('label', edge['dst']),
                'trigger': edge['trigger'], 'state_field': region['state_field'],
                'completion_state': completion_state,
                'goal_eligible': ((edge.get('completion') == 'joint_posture' and not completions
                                   and edge['src'] != completion_state)
                                  or (action == 'LIFE' and edge['src'] != edge['dst'])),
                'parent': ({'state_field': region_fields.get(region['parent']['region']),
                            'state': region['parent']['state']} if region.get('parent') else None),
                'trainable': bool(action and not edge.get('safety') and not edge.get('training_disabled') and action != 'StopMove'),
                'selector_params': {key: edge.get('params', {}).get(key) for key in edge.get('training_fixed_params', [])},
                'params_schema': schema, 'fixed_params': deepcopy(edge.get('training_fixed_params', [])), 'conditions': list(fields),
                'events': [event_id for event_id in edge.get('training_events', []) if event_id in {e['id'] for e in events}]}
            if edge.get('composable_skill'):
                item.update(skill_id=edge['skill_id'], completion=edge['completion'])
            transitions.append(item)
    transitions.sort(key=lambda e: e['id'])
    if len({e['id'] for e in transitions}) != len(transitions):
        raise ValueError('duplicate transition identity')
    result = {'unit_id': card['unit_id'], 'transitions': transitions, 'state_fields': fields,
              'events': events, 'limits': {'cooldown_s': {'minimum': 1, 'maximum': 3600}}}
    if any(edge['trainable'] for edge in transitions):
        result['events'].extend(deepcopy(SHARED_EVENTS))
        for edge in result['transitions']:
            if edge['trainable']:
                edge['events'].extend(sorted(DEVICE_EVENT_IDS))
        result['events'].append(deepcopy(TIMER_EVENT))
        for edge in result['transitions']:
            if edge['trainable']:
                edge['events'].append('system.timer')
        result['color_matching'] = deepcopy(COLOR_MATCHING)
    # Provider health controls runtime admission, not execution capability.
    capability = deepcopy(result)
    # Execution lifecycle is a cloud event extension, not a change to a Card's
    # physical execution capabilities. Validate its live source/object/phase
    # independently; adding it must not invalidate unrelated saved behaviors.
    capability['events'] = [event for event in capability['events'] if event['id'] != 'device.execution']
    for edge in capability['transitions']:
        edge['events'] = [event_id for event_id in edge['events'] if event_id != 'device.execution']
    for event in capability['events']:
        if event['id'] == 'peer.message':
            # Optional message filters are validated separately from physical capabilities.
            event['fields'].pop('content', None)
        event.pop('available', None)
        event.pop('unavailable_reason', None)
    result['hash'] = _fingerprint(capability)
    # Display names do not change execution capabilities or invalidate saved rules.
    result['presentation'] = {'actions': {
        edge.get('action'): edge.get('label') or edge.get('action')
        for region in regions for edge in region.get('transitions', []) if edge.get('action')
    }, 'parameters': {skill['invoke']['action']: deepcopy(skill.get('parameter_labels', {}))
                      for skill in card.get('skills', [])}}
    return result


def capability_matches(record: dict, catalog: dict) -> bool:
    """Only the current capability fingerprint authorizes a saved definition."""
    return record.get('capability_hash') == catalog['hash']


def declare_transition_ids(card: dict) -> dict:
    """Attach stable identities without embedding the derived training catalog."""
    for region in (card.get('state_machine') or {}).get('regions', []):
        for edge in region['transitions']:
            edge['id'] = transition_id(region['id'], edge)
    return card
