"""Build a deterministic training catalog from device Card declarations."""
from copy import deepcopy
from functools import lru_cache
import hashlib
import json

from cloud.agents.common.training.events import (
    SHARED_EVENTS, LEGACY_SHARED_EVENTS, DEVICE_EVENT_IDS, COLOR_EVENT_IDS, event_sources_for,
)
from cloud.agents.common.training.colors import COLOR_MATCHING
from cloud.agents.common.training.timers import TIMER_EVENT


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def transition_id(region, edge):
    identity = [region, edge['src'], edge['dst'], edge['trigger'], edge.get('action', ''),
                {key: edge.get('params', {}).get(key) for key in sorted(edge.get('training_fixed_params', []))}]
    return 'tr_' + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:24]


def catalog_for(card: dict, *, source_cards=None) -> dict:
    # Compatibility fingerprints are pure declaration work. Rebuilding all
    # rollout predecessors on every camera/timer tick blocks the shared event
    # loop. Include every declaration in the key; state and peer sources are
    # projected afresh below and never cached as authorization or observation.
    declaration = {key: card[key] for key in (
        'unit_id', 'state_machine', 'skills', 'observations', 'training_observations_legacy') if key in card}
    key = json.dumps(declaration, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    result = deepcopy(_declared_catalog(key))
    state = card.get('state') or {}
    token = state.get('localization_session_id')
    if state.get('connected') is True and isinstance(token, str) and token:
        result['bindings'] = {'localization_session_id': token}
    result['event_sources'] = event_sources_for(card, source_cards)
    return result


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
                'trainable': bool(action and not edge.get('safety') and not edge.get('training_disabled') and action != 'StopMove'),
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
    predecessors = [deepcopy(result)]
    if 'training_observations_legacy' in card:
        legacy = deepcopy(result)
        legacy['events'] = deepcopy(card['training_observations_legacy'])
        original = {edge['id']: edge for region in regions for edge in region.get('transitions', [])}
        for edge in legacy['transitions']:
            raw = original.get(edge['id'], {})
            if 'training_events_legacy' in raw:
                edge['events'] = deepcopy(raw['training_events_legacy'])
        predecessors.append(legacy)
    if any(edge['trainable'] for edge in transitions):
        result['events'].extend(deepcopy(LEGACY_SHARED_EVENTS))
        for edge in result['transitions']:
            if edge['trainable']:
                edge['events'].extend(sorted(DEVICE_EVENT_IDS))
    predecessors.append(deepcopy(result))
    if any(edge['trainable'] for edge in transitions):
        result['events'].append(deepcopy(TIMER_EVENT))
        for edge in result['transitions']:
            if edge['trainable']:
                edge['events'].append('system.timer')
    predecessors.append(deepcopy(result))
    if 'training_observations_legacy' in card:
        # Preserve deployed catalogs at every shared-event/timer rollout stage.
        # Their fingerprints authorize only the observation IDs they contained.
        current_ids = {event['id'] for event in card.get('observations', [])}
        old_events = card['training_observations_legacy']
        removed_events = current_ids - {event['id'] for event in old_events}
        for predecessor in list(predecessors):
            legacy = deepcopy(predecessor)
            legacy['events'] = deepcopy(old_events) + [event for event in legacy['events']
                                                        if event['id'] not in current_ids]
            for edge in legacy['transitions']:
                edge['events'] = [key for key in edge['events'] if key not in removed_events]
            predecessors.append(legacy)
    if any(edge['trainable'] for edge in transitions):
        # Range semantics belong to the execution fingerprint. Old hashes keep
        # exact RGB rules but cannot authorize the newly added category filter.
        current_shared = {event['id']: event for event in SHARED_EVENTS}
        result['events'] = [deepcopy(current_shared.get(event['id'], event)) for event in result['events']]
        result['color_matching'] = deepcopy(COLOR_MATCHING)
        # Preserve additive Card rollouts built with the current color contract
        # as well as the deployed exact-RGB predecessors above.
        for predecessor in list(predecessors):
            if not any(event['id'] == 'device.parameter_changed' for event in predecessor['events']):
                continue
            current = deepcopy(predecessor)
            current['events'] = [deepcopy(current_shared.get(event['id'], event)) for event in current['events']]
            current['color_matching'] = deepcopy(COLOR_MATCHING)
            predecessors.append(current)
    # Provider health controls runtime admission, not execution capability.
    # Keep raw predecessors below for already confirmed deployed fingerprints.
    capability = deepcopy(result)
    for event in capability['events']:
        event.pop('available', None)
        event.pop('unavailable_reason', None)
    result['hash'] = _fingerprint(capability)
    for predecessor in list(predecessors):
        stable = deepcopy(predecessor)
        for event in stable['events']:
            event.pop('available', None)
            event.pop('unavailable_reason', None)
        predecessors.append(stable)
    if predecessors:
        # A strictly additive rollout preserves the exact old fingerprint.
        # It grants compatibility only to definitions using the unchanged
        # original transitions; records and their saved versions stay intact.
        exclusions, contracts = {}, {}
        # Native controls arrived after composable skills. Preserve both exact
        # deployed catalogs, and restrict each fingerprint to its own old IDs.
        for predecessor in predecessors:
            for removed in (set(), native_control_ids, native_control_ids | added_ids):
                legacy = deepcopy(predecessor)
                legacy['transitions'] = [edge for edge in legacy['transitions'] if edge['id'] not in removed]
                fingerprint = _fingerprint(legacy)
                if fingerprint != result['hash']:
                    exclusions[fingerprint] = sorted(removed)
                    contracts[fingerprint] = {
                        'color_matching': legacy.get('color_matching') == result.get('color_matching'),
                        'event_ids': [event['id'] for event in legacy['events']],
                        'transition_events': {edge['id']: edge['events'] for edge in legacy['transitions']
                                              if edge['trainable']}}
        result['compatible_hashes'] = list(exclusions)
        result['compatible_hash_exclusions'] = exclusions
        result['compatible_hash_contracts'] = contracts
        result['added_transition_ids'] = sorted(added_ids | native_control_ids)
    # Display names do not change execution capabilities or invalidate saved rules.
    result['presentation'] = {'actions': {
        edge.get('action'): edge.get('label') or edge.get('action')
        for region in regions for edge in region.get('transitions', []) if edge.get('action')
    }, 'parameters': {skill['invoke']['action']: deepcopy(skill.get('parameter_labels', {}))
                      for skill in card.get('skills', [])}}
    return result


def capability_matches(record: dict, catalog: dict) -> bool:
    """Accept only current or provably unchanged pre-extension definitions."""
    if record.get('capability_hash') == catalog['hash']:
        return True
    if (record.get('definition') or {}).get('graph') is not None:
        # Graphs are new executable definitions. Old per-transition event
        # fingerprints cannot authorize internal graph events or edges.
        return False
    if record.get('capability_hash') not in catalog.get('compatible_hashes', []):
        return False
    contract = catalog.get('compatible_hash_contracts', {}).get(record.get('capability_hash'))
    trigger = (record.get('definition') or {}).get('trigger') or {}
    if (trigger.get('event_id') in COLOR_EVENT_IDS and 'color' in trigger.get('where', {})
            and not (contract or {}).get('color_matching')):
        return False
    if contract is not None:
        definition = record.get('definition') or {}
        edges = contract['transition_events']
        if any(edge_id not in edges for step in definition.get('steps', [])
               for edge_id in step.get('transition_ids', [])):
            return False
        trigger = definition.get('trigger')
        if trigger:
            if trigger.get('event_id') not in contract['event_ids']:
                return False
            first = (definition.get('steps') or [{}])[0]
            if any(trigger['event_id'] not in edges[edge_id]
                   for edge_id in first.get('transition_ids', [])):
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
