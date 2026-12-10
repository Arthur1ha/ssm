"""Compile graph entry events into the existing response admission records."""
from copy import deepcopy
from hashlib import sha256
import json


def entry_events(record):
    graph = record['definition'].get('graph')
    if not graph or record['desired_status'] != 'enabled':
        return []
    permitted = {graph['entry'], *graph.get('entries', [])}
    groups = {}
    for edge in graph['transitions']:
        trigger = edge.get('trigger')
        if edge['source'] not in permitted or not trigger or trigger['event_id'] == 'user.request':
            continue
        key = json.dumps(trigger, sort_keys=True, separators=(',', ':'))
        group = groups.setdefault(key, {'trigger': deepcopy(trigger), 'nodes': []})
        if edge['source'] not in group['nodes']:
            group['nodes'].append(edge['source'])
    return list(groups.values())


def validate_graph_policy(definition, records):
    """An authored policy cannot create a hidden graph startup event."""
    for candidate in definition['candidates']:
        record = records[candidate['teaching_id']]
        graph = record['definition'].get('graph')
        if not graph:
            continue
        node = candidate.get('entry_node') or graph['entry']
        if not any(group['trigger'] == definition['trigger'] and node in group['nodes']
                   for group in entry_events(record)):
            raise ValueError('graph_start_event_mismatch')


def sync_entries(record, data, catalog, *, existing_ids=(), settings=(), response_enabled=None,
                 reserved_ids=(), protected_ids=()):
    from cloud.agents.common.training.responses.service import save_locked, remove_locked, _check_version
    from cloud.agents.common.training.responses.models import SavePolicy
    from cloud.agents.common.training import service

    previous_ids = list(dict.fromkeys([*record.get('entry_policy_ids', []), *existing_ids]))
    previous = [data['response_policies'][key] for key in previous_ids
                if key in data['response_policies'] and data['response_policies'][key]['desired_status'] != 'removed']
    controls = {item['policy_id']: item for item in settings}
    if len(controls) != len(settings):
        raise service.TrainingError('duplicate_entry_settings', 422)
    owned = set(record.get('entry_policy_ids', []))
    if any(row['policy_id'] not in owned and row['policy_id'] not in controls for row in previous):
        raise service.TrainingError('entry_settings_required', 409)
    for key, item in controls.items():
        if key not in previous_ids:
            raise service.TrainingError('workboard_policy_not_referenced', 409)
        _check_version(data['response_policies'].get(key), item['expected_revision'])
    def status(policy):
        return controls.get(policy['policy_id'], {}).get('desired_status', policy['desired_status'])
    default_status = 'disabled' if previous and all(status(row) == 'disabled' for row in previous) else 'enabled'
    if response_enabled is None:
        if record.get('response_enabled') is False or default_status == 'disabled':
            response_enabled = False
    if response_enabled is not None:
        record['response_enabled'] = response_enabled
    graph = record['definition'].get('graph') or {}
    nodes = {node['id']: node for node in graph.get('nodes', [])}
    saved, used = [], set()
    groups = entry_events(record)
    exact_ids = {row['policy_id'] for row in previous if any(
        row['definition']['trigger'] == group['trigger'] for group in groups)}
    for position, group in enumerate(groups):
        matching = [row for row in previous if row['policy_id'] not in used
                    and row['definition']['trigger'] == group['trigger']]
        if not matching:
            matching = [row for row in previous if row['policy_id'] not in used
                and row['policy_id'] not in exact_ids and any(
                candidate['teaching_id'] == record['teaching_id']
                and (candidate.get('entry_node') or graph.get('entry')) in group['nodes']
                for candidate in row['definition']['candidates'])]
        old = matching[0] if len(matching) == 1 else None
        inherited = status(old) if old else ('disabled' if any(status(row) == 'disabled' for row in matching)
                                           else default_status)
        desired = ('enabled' if response_enabled else 'disabled') if response_enabled is not None else inherited
        candidates = [{'teaching_id': record['teaching_id'], 'revision': record['revision'],
            'entry_node': node_id, 'conditions': ([{'field': nodes[node_id]['field'], 'op': 'eq',
                'value': nodes[node_id]['value']}] if len(group['nodes']) > 1 else []), 'situation': ''}
            for node_id in group['nodes']]
        definition = {'trigger': group['trigger'], 'mode': 'conditions' if len(candidates) > 1 else 'fixed',
                      'instructions': '', 'candidates': candidates}
        comparable = lambda value: {**value, 'candidates': [
            {key: item for key, item in candidate.items() if key != 'revision'}
            for candidate in value['candidates']]}
        if old and old['policy_id'] in protected_ids and (
                comparable(old['definition']) != comparable(definition) or old['desired_status'] != desired):
            raise service.TrainingError('workboard_shared_entry_conflict', 409)
        identity = old['policy_id'] if old else (reserved_ids[position] if position < len(reserved_ids) else
            'rspg_' + sha256((record['teaching_id'] + ':' + str(record['revision']) + ':'
                             + json.dumps(group['trigger'], sort_keys=True)).encode()).hexdigest()[:32])
        request = SavePolicy.model_validate({'unit_id': record['unit_id'],
            'capability_hash': catalog['hash'], 'policy_id': old['policy_id'] if old else None,
            'expected_revision': old['revision'] if old else 0,
            'name': ('事件响应：' + record['name'])[:120], 'desired_status': desired,
            'definition': definition}).model_dump()
        saved.append(save_locked(request, data, catalog, check_conflicts=False, reserved_id=identity))
        used.add(identity)
    removed = []
    for old in previous:
        if old['policy_id'] in used:
            continue
        if old['policy_id'] in protected_ids:
            raise service.TrainingError('workboard_shared_entry_conflict', 409)
        removed.append(remove_locked(old['policy_id'], {'unit_id': record['unit_id'],
            'capability_hash': catalog['hash'], 'expected_revision': old['revision']}, data, catalog))
    record['entry_policy_ids'] = [row['policy_id'] for row in saved]
    data['records'][record['teaching_id']] = deepcopy(record)
    return saved, removed
