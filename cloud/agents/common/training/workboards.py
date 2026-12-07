"""Canvas organization and atomic entry edits; saving never dispatches work."""
from copy import deepcopy
import json
import time
from typing import Literal
from uuid import uuid4

from pydantic import Field, StrictInt, StrictStr, TypeAdapter, model_validator

from cloud.agents.common.training import service as training, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import (
    CapabilityHash, Identifier, Partition, StrictModel, TeachingBehaviorEdit, Timestamp,
    TeachingBoardEdit, WorkboardLayout, WorkboardBehavior, WorkboardEntry, WorkboardPolicyRemoval,
)
from cloud.agents.common.training.responses.models import SavePolicy

_IDENTIFIER = TypeAdapter(Identifier)


class Workboard(StrictModel):
    board_id: Identifier
    unit_id: Identifier
    space_id: Identifier
    name: StrictStr = Field(min_length=1, max_length=120)
    revision: StrictInt = Field(ge=1)
    policy_ids: list[Identifier] = Field(default_factory=list, max_length=500)
    behavior_id: Identifier | None = None
    source_transition_id: Identifier | None = Field(default=None,
        exclude_if=lambda value: value is None)
    layout: WorkboardLayout = Field(default_factory=WorkboardLayout)
    desired_status: Literal['enabled', 'removed'] = 'enabled'
    created_at: Timestamp
    updated_at: Timestamp

    @model_validator(mode='after')
    def valid_board(self):
        if not self.name.strip():
            raise ValueError('workboard_name_required')
        if len(set(self.policy_ids)) != len(self.policy_ids):
            raise ValueError('duplicate_workboard_policy')
        if self.updated_at < self.created_at:
            raise ValueError('workboard_time_mismatch')
        return self


class SaveWorkboard(TeachingBoardEdit):
    unit_id: Identifier
    capability_hash: CapabilityHash


class DeleteWorkboard(StrictModel):
    unit_id: Identifier
    expected_revision: StrictInt = Field(ge=1)
    capability_hash: CapabilityHash


def _catalog(unit_id, session, capability_hash=None, *, admin=False):
    training._session(session, admin=admin)
    catalog = catalog_for(training._target(unit_id, session['space_id']))
    if capability_hash is not None and capability_hash != catalog['hash']:
        raise training.TrainingError('capability_changed', 409)
    return catalog


def _current(data, board_id, expected_revision):
    current = data['workboards'].get(board_id)
    if current is not None and current['desired_status'] == 'removed':
        raise training.TrainingError('workboard_removed', 409)
    if (current is None and expected_revision != 0
            or current is not None and current['revision'] != expected_revision):
        raise training.TrainingError('revision_conflict', 409)
    return current


def _publish(board, cursor):
    training._emit('training.updated', unit_id=board['unit_id'], space_id=board['space_id'],
                   board_id=board['board_id'], revision=board['revision'], cursor=cursor)


def _other_policy_references(data, board_id):
    return {policy_id for other in data['workboards'].values()
            if other['board_id'] != board_id and other['desired_status'] != 'removed'
            for policy_id in other['policy_ids']}


def snapshot(unit_id, session):
    _catalog(unit_id, session)
    with store.partition_lock(unit_id, space_id=session['space_id']) as data:
        return {'unit_id': unit_id, 'space_id': session['space_id'],
                'boards': deepcopy([board for board in data['workboards'].values()
                                    if board['desired_status'] != 'removed']),
                'owned_behavior_ids': list(dict.fromkeys(board['behavior_id']
                    for board in data['workboards'].values() if board.get('behavior_id'))),
                'cursor': data['cursor']}


def _save_behavior(args, current, working, catalog, board_id, identities):
    """The main statechart is owned by this board, not a copied library child."""
    from cloud.agents.common.training import authoring
    edit = args['behavior']
    identity = current.get('behavior_id') if current else None
    if (identity is not None and edit['teaching_id'] != identity
            or identity is None and edit['teaching_id'] is not None):
        raise training.TrainingError('workboard_behavior_mismatch', 409)
    change = TeachingBehaviorEdit.model_validate({**edit, 'key': 'board_root',
        'operation': 'update' if identity is not None else 'create'}).model_dump()
    planned, _ = authoring._plan({'unit_id': args['unit_id'], 'capability_hash': args['capability_hash'],
        'behaviors': [change], 'policies': []}, working, catalog,
        '通过智能编排白板保存：' + args['name'], time.time(),
        identities={'behaviors': {'board_root': identities.get('behavior_id')}, 'policies': []},
        library=False)
    row = planned[0]
    return training._commit(working, row['after'], row['expected_revision'],
                            'workboard_' + board_id + '_' + str(args['expected_revision'] + 1))


def _entry_targets(candidates, records):
    result = set()
    for candidate in candidates:
        entry = candidate.get('entry_node')
        record = records.get(candidate['teaching_id'])
        if entry is None and record and record['definition'].get('graph'):
            entry = record['definition']['graph']['entry']
        result.add((candidate['teaching_id'], entry))
    return result


def _save_entries(args, current, working, catalog, behavior, baseline, identities):
    """Compile entry bindings onto the original response admission contract."""
    from cloud.agents.common.training.responses.service import save_locked, validate_conflicts
    graph = behavior['definition'].get('graph')
    if graph is None:
        raise training.TrainingError('workboard_requires_statechart')
    nodes = {node['id']: node for node in graph['nodes']}
    permitted = {graph['entry'], *graph.get('entries', [])}
    groups = {}
    timer_phases = {}
    for entry in args['entries']:
        key = json.dumps(entry['trigger'], sort_keys=True, separators=(',', ':'))
        groups.setdefault(key, []).append(entry)
        if entry['trigger']['event_id'] == 'system.timer':
            timer_phases.setdefault(entry['entry_node'] or graph['entry'], set()).add(key)
    for phase, timers in timer_phases.items():
        if (len(timers) != 1
                or any((entry['entry_node'] or graph['entry']) == phase
                       and json.dumps(entry['trigger'], sort_keys=True, separators=(',', ':')) not in timers
                       for entry in args['entries'])
                or any(edge['source'] == phase and edge.get('trigger') is not None
                       for edge in graph['transitions'])):
            raise training.TrainingError('workboard_timer_requires_dedicated_phase', 422, details=phase)
    saved, used = [], set()
    shared = _other_policy_references(baseline, args['board_id'])
    allowed = set(args['policy_ids']) | set(current['policy_ids'] if current else [])
    for position, group in enumerate(groups.values()):
        requested_ids = {entry['policy_id'] for entry in group if entry['policy_id'] is not None}
        versions = {entry['expected_revision'] for entry in group if entry['policy_id'] is not None}
        statuses = {entry['desired_status'] for entry in group}
        if len(requested_ids) > 1 or len(versions) > 1 or len(statuses) > 1:
            raise training.TrainingError('workboard_entry_group_conflict', 409)
        policy_id = next(iter(requested_ids), None)
        if policy_id is not None:
            if policy_id not in allowed:
                raise training.TrainingError('workboard_policy_not_referenced')
            if policy_id in used:
                raise training.TrainingError('workboard_entry_group_conflict', 409)
            used.add(policy_id)
        elif any(entry['expected_revision'] != 0 for entry in group):
            raise training.TrainingError('revision_conflict', 409)
        candidates, starts = [], set()
        for entry in group:
            start = entry['entry_node'] or graph['entry']
            if start not in nodes or start not in permitted or start in starts:
                raise training.TrainingError('workboard_entry_unavailable')
            starts.add(start)
            node = nodes[start]
            candidates.append({'teaching_id': behavior['teaching_id'], 'revision': behavior['revision'],
                'entry_node': start, 'conditions': ([{'field': node['field'], 'op': 'eq', 'value': node['value']}]
                    if len(group) > 1 else []), 'situation': ''})
        request = SavePolicy.model_validate({'unit_id': args['unit_id'], 'capability_hash': args['capability_hash'],
            'policy_id': policy_id, 'expected_revision': next(iter(versions), 0),
            'name': group[0]['name'], 'desired_status': group[0]['desired_status'],
            'definition': {'trigger': group[0]['trigger'], 'mode': 'conditions' if len(group) > 1 else 'fixed',
                           'instructions': '', 'candidates': candidates}}).model_dump()
        previous = baseline['response_policies'].get(policy_id)
        if previous is not None and policy_id in shared and (
                previous['desired_status'] != request['desired_status']
                or previous['definition']['trigger'] != request['definition']['trigger']
                or _entry_targets(previous['definition']['candidates'], baseline['records'])
                != _entry_targets(request['definition']['candidates'], working['records'])):
            raise training.TrainingError('workboard_shared_entry_conflict', 409, details=policy_id)
        reserved = identities.get('policies', [])
        saved.append(save_locked(request, working, catalog, check_conflicts=False,
            reserved_id=reserved[position] if position < len(reserved) else None))
    for policy in saved:
        validate_conflicts(policy, working)
    return saved


def stage_save(request, data, catalog, *, identities=None):
    """Plan one board inside the caller's atomic transaction; never publish."""
    args = SaveWorkboard.model_validate(request).model_dump()
    if args['unit_id'] != data['unit_id'] or args['capability_hash'] != catalog['hash']:
        raise training.TrainingError('capability_changed', 409)
    identities = identities or {}
    board_id = args['board_id'] or identities.get('board_id') or 'board_' + uuid4().hex
    current = _current(data, board_id, args['expected_revision'])
    if args['board_id'] is not None and current is None:
        raise training.TrainingError('workboard_not_found', 404)
    if current is None and len(data['workboards']) >= 500:
        raise training.TrainingError('workboard_limit', 409)
    source = args.get('source_transition_id')
    if current is not None and source != current.get('source_transition_id'):
        raise training.TrainingError('workboard_source_mismatch', 409)
    if source is not None:
        native = next((edge for edge in catalog['transitions'] if edge['id'] == source), None)
        if native is None or not native.get('trainable') or not native.get('action'):
            raise training.TrainingError('workboard_source_unavailable', 422)
        if args['behavior'] is None and not (current or {}).get('behavior_id'):
            raise training.TrainingError('workboard_source_requires_behavior', 422)
        definition = (args['behavior'] or data['records'].get(current.get('behavior_id'), {})).get('definition') or {}
        graph = definition.get('graph') or {}
        entry = next((node for node in graph.get('nodes', []) if node['id'] == graph.get('entry')), None)
        if entry is None or (entry['field'], entry['value']) != (native['state_field'], native['src']):
            raise training.TrainingError('workboard_source_state_mismatch', 422)
        if any(other['board_id'] != board_id and other['desired_status'] != 'removed'
               and other.get('source_transition_id') == source for other in data['workboards'].values()):
            raise training.TrainingError('workboard_source_conflict', 409)
    for policy_id in args['policy_ids']:
        policy = data['response_policies'].get(policy_id)
        if (policy is None or policy['desired_status'] == 'removed'
                or (policy['unit_id'], policy['space_id']) != (args['unit_id'], data['space_id'])):
            raise training.TrainingError('workboard_policy_unavailable', 409, details=policy_id)
    working = deepcopy(data)
    saved_behavior = None
    behavior_id = current.get('behavior_id') if current else None
    if args['behavior'] is not None:
        saved_behavior = _save_behavior(args, current, working, catalog, board_id, identities)
        behavior_id = saved_behavior['teaching_id']
    saved_entries = []
    removed_policies = []
    if args['policy_removals']:
        from cloud.agents.common.training.responses.service import _check_version, remove_locked
        shared = _other_policy_references(data, board_id)
        for removal in args['policy_removals']:
            policy_id = removal['policy_id']
            if current is not None and policy_id not in current['policy_ids']:
                raise training.TrainingError('workboard_policy_not_referenced')
            policy = working['response_policies'].get(policy_id)
            if (policy is None or (policy['unit_id'], policy['space_id'])
                    != (args['unit_id'], data['space_id'])):
                raise training.TrainingError('workboard_policy_unavailable', 409, details=policy_id)
            _check_version(policy, removal['expected_revision'])
            if policy_id not in shared:
                removed_policies.append(remove_locked(policy_id, {
                    'unit_id': args['unit_id'], 'expected_revision': removal['expected_revision'],
                    'capability_hash': args['capability_hash']}, working, catalog))
    if args['entries'] is not None:
        behavior = working['records'].get(behavior_id)
        if behavior is None or behavior['desired_status'] != 'enabled':
            raise training.TrainingError('workboard_behavior_unavailable', 409)
        saved_entries = _save_entries(args, current, working, catalog, behavior, data, identities)
        final_ids = [policy['policy_id'] for policy in saved_entries]
        prior_ids = current['policy_ids'] if current else args['policy_ids']
        if any(policy_id not in final_ids and working['response_policies'][policy_id]['desired_status'] != 'removed'
               and policy_id not in {row['policy_id'] for row in args['policy_removals']}
               for policy_id in prior_ids if policy_id in working['response_policies']):
            raise training.TrainingError('workboard_entry_removal_required', 409)
        args['policy_ids'] = final_ids
    now = time.time()
    board = Workboard.model_validate({
        'board_id': board_id, 'unit_id': args['unit_id'], 'space_id': data['space_id'],
        'name': args['name'].strip(), 'revision': args['expected_revision'] + 1,
        'policy_ids': args['policy_ids'], 'behavior_id': behavior_id, 'source_transition_id': source,
        'layout': args['layout'], 'desired_status': 'enabled',
        'created_at': current['created_at'] if current else now, 'updated_at': now,
    }).model_dump()
    working['workboards'][board_id] = board
    working['cursor'] += 1
    validated = Partition.model_validate(working).model_dump()
    receipt = {'saved': True, 'executed': False, 'board': deepcopy(board), 'cursor': working['cursor'],
        **({'behavior': saved_behavior} if saved_behavior is not None else {}),
        **({'policies': saved_entries} if args['entries'] is not None else {}),
        **({'removed_policies': removed_policies} if removed_policies else {})}
    return validated, receipt


def save(request, session):
    training._session(session, admin=True)
    args = SaveWorkboard.model_validate(request).model_dump()
    catalog = _catalog(args['unit_id'], session, args['capability_hash'], admin=True)
    with store.partition_lock(args['unit_id'], space_id=session['space_id'], write=True) as data:
        working, receipt = stage_save(args, data, catalog)
        data.clear()
        data.update(working)
    _publish(receipt['board'], receipt['cursor'])
    return receipt


def remove(board_id, request, session):
    training._session(session, admin=True)
    _IDENTIFIER.validate_python(board_id)
    args = DeleteWorkboard.model_validate(request).model_dump()
    catalog = _catalog(args['unit_id'], session, args['capability_hash'], admin=True)
    with store.partition_lock(args['unit_id'], space_id=session['space_id'], write=True) as data:
        if board_id not in data['workboards']:
            raise training.TrainingError('workboard_not_found', 404)
        current = _current(data, board_id, args['expected_revision'])
        working = deepcopy(data)
        shared = _other_policy_references(data, board_id)
        from cloud.agents.common.training.responses.service import remove_locked
        removed_policies = []
        for policy_id in current['policy_ids']:
            policy = working['response_policies'].get(policy_id)
            if policy_id in shared or policy is None or policy['desired_status'] == 'removed':
                continue
            removed_policies.append(remove_locked(policy_id, {
                'unit_id': args['unit_id'], 'expected_revision': policy['revision'],
                'capability_hash': args['capability_hash']}, working, catalog))
        board = Workboard.model_validate({**current, 'revision': current['revision'] + 1,
            'desired_status': 'removed', 'updated_at': time.time()}).model_dump()
        working['workboards'][board_id] = board
        removed_behavior = _retire_owned_behavior(board, working, catalog)
        working['cursor'] += 1
        validated = Partition.model_validate(working).model_dump()
        data.clear()
        data.update(validated)
        cursor = data['cursor']
    _publish(board, cursor)
    return {'saved': True, 'executed': False, 'board': deepcopy(board), 'cursor': cursor,
            **({'removed_behavior': removed_behavior} if removed_behavior is not None else {}),
            **({'removed_policies': removed_policies} if removed_policies else {})}


def _retire_owned_behavior(board, working, catalog):
    identity = board.get('behavior_id')
    record = working['records'].get(identity)
    if record is None or record['desired_status'] == 'removed':
        return None
    if any(other['desired_status'] != 'removed' and other.get('behavior_id') == identity
           for other in working['workboards'].values()):
        return None
    if any(policy['desired_status'] != 'removed' and any(candidate['teaching_id'] == identity
           for candidate in policy['definition']['candidates']) for policy in working['response_policies'].values()):
        return None
    if any(other['teaching_id'] != identity and other['desired_status'] != 'removed'
           and any((edge.get('behavior') or {}).get('teaching_id') == identity
                   for edge in (other['definition'].get('graph') or {}).get('transitions', []))
           for other in working['records'].values()):
        return None
    from cloud.agents.common.training import authoring
    change = TeachingBehaviorEdit.model_validate({'key': 'board_root', 'operation': 'remove',
        'teaching_id': identity, 'expected_revision': record['revision']}).model_dump()
    planned, _ = authoring._plan({'unit_id': board['unit_id'], 'capability_hash': catalog['hash'],
        'behaviors': [change], 'policies': []}, working, catalog,
        '删除智能编排白板：' + board['name'], time.time())
    row = planned[0]
    return training._commit(working, row['after'], row['expected_revision'],
                            'workboard_remove_' + board['board_id'] + '_' + str(board['revision']))
