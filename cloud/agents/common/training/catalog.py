"""Build a deterministic training catalog from device Card declarations."""
from copy import deepcopy
import hashlib
import json


def transition_id(region, edge):
    identity = [region, edge['src'], edge['dst'], edge['trigger'], edge.get('action', ''),
                {key: edge.get('params', {}).get(key) for key in sorted(edge.get('training_fixed_params', []))}]
    return 'tr_' + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:24]


def catalog_for(card: dict) -> dict:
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
    added_ids = set()
    native_control_ids = set()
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
                'goal_eligible': ((edge.get('completion') == 'joint_posture' and not completions)
                                  or (action == 'LIFE' and edge['src'] != edge['dst'])),
                'parent': ({'state_field': region_fields.get(region['parent']['region']),
                            'state': region['parent']['state']} if region.get('parent') else None),
                'trainable': bool(action and not edge.get('safety') and not edge.get('training_disabled') and action not in ('STOP', 'StopMove')),
                'selector_params': {key: edge.get('params', {}).get(key) for key in edge.get('training_fixed_params', [])},
                'params_schema': schema, 'fixed_params': deepcopy(edge.get('training_fixed_params', [])), 'conditions': list(fields),
                'events': [event_id for event_id in edge.get('training_events', []) if event_id in {e['id'] for e in events}]}
            if edge.get('composable_skill'):
                item.update(skill_id=edge['skill_id'], completion=edge['completion'])
                added_ids.add(item['id'])
            if edge.get('velocity_control'):
                native_control_ids.add(item['id'])
            transitions.append(item)
    transitions.sort(key=lambda e: e['id'])
    if len({e['id'] for e in transitions}) != len(transitions):
        raise ValueError('duplicate transition identity')
    result = {'unit_id': card['unit_id'], 'transitions': transitions, 'state_fields': fields,
              'events': events, 'limits': {'cooldown_s': {'minimum': 1, 'maximum': 3600}}}
    result['hash'] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    if added_ids or native_control_ids:
        # A strictly additive rollout preserves the exact old fingerprint.
        # It grants compatibility only to definitions using the unchanged
        # original transitions; records and their saved versions stay intact.
        exclusions = {}
        # Native controls arrived after composable skills. Preserve both exact
        # deployed catalogs, and restrict each fingerprint to its own old IDs.
        for removed in (native_control_ids, native_control_ids | added_ids):
            if not removed:
                continue
            legacy = {key: deepcopy(value) for key, value in result.items() if key != 'hash'}
            legacy['transitions'] = [edge for edge in legacy['transitions'] if edge['id'] not in removed]
            fingerprint = hashlib.sha256(json.dumps(legacy, sort_keys=True,
                ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            exclusions[fingerprint] = sorted(removed)
        result['compatible_hashes'] = list(exclusions)
        result['compatible_hash_exclusions'] = exclusions
        result['added_transition_ids'] = sorted(added_ids | native_control_ids)
    # Display names do not change execution capabilities or invalidate saved rules.
    result['presentation'] = {'actions': {
        edge.get('action'): edge.get('label') or edge.get('action')
        for region in regions for edge in region.get('transitions', []) if edge.get('action')
    }, 'parameters': {skill['invoke']['action']: deepcopy(skill.get('parameter_labels', {}))
                      for skill in card.get('skills', [])}}
    state = card.get('state') or {}
    token = state.get('localization_session_id')
    if state.get('connected') is True and isinstance(token, str) and token:
        result['bindings'] = {'localization_session_id': token}
    return result


def capability_matches(record: dict, catalog: dict) -> bool:
    """Accept only current or provably unchanged pre-extension definitions."""
    if record.get('capability_hash') == catalog['hash']:
        return True
    if record.get('capability_hash') not in catalog.get('compatible_hashes', []):
        return False
    added = set(catalog.get('compatible_hash_exclusions', {}).get(record.get('capability_hash'),
                                                               catalog.get('added_transition_ids', [])))
    return not any(added.intersection(step.get('transition_ids', []))
                   for step in record.get('definition', {}).get('steps', []))


def declare_transition_ids(card: dict) -> dict:
    """Attach stable identities without embedding the derived training catalog."""
    for region in (card.get('state_machine') or {}).get('regions', []):
        for edge in region['transitions']:
            edge['id'] = transition_id(region['id'], edge)
    return card
