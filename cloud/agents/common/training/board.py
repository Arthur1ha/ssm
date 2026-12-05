"""Validated visual input for the existing role and ordered training Graphs.

Editing never executes. Explicit play creates a transient user-delegated
definition; it neither saves a teaching nor invents an observation of its event.
"""
from copy import deepcopy
from hashlib import sha256
import json
import time

from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import BehaviorDraft, BoardLayout
from cloud.agents.common.training.policy import validate_definition, step_parameters
from cloud.agents.common.training.graph_definition import is_graph, project_transition


def validate_layout(value, card):
    """Reject invented state metadata without treating any layout as telemetry."""
    if value is None:
        return None
    layout = BoardLayout.model_validate(value).model_dump(exclude_none=True)
    declared = {(region['state_field'], state)
                for region in card.get('state_machine', {}).get('regions', [])
                for state in region.get('states', [])}
    if any((node['field'], node['value']) not in declared for node in layout['nodes']):
        raise ValueError('unknown_board_state')
    return layout


def validate_draft(value, card, *, actor='admin'):
    if actor != 'admin':
        raise ValueError('administrator_required')
    draft = BehaviorDraft.model_validate(value).model_dump()
    catalog = catalog_for(card)
    if draft['capability_hash'] != catalog['hash']:
        raise ValueError('capability_changed')
    draft['definition'] = validate_definition(draft['definition'], catalog)
    draft['layout'] = validate_layout(draft.get('layout'), card)
    # A visual definition is complete before it can enter a proposal or run.
    if is_graph(draft['definition']):
        for edge in draft['definition']['graph']['transitions']:
            projected = project_transition({'definition': draft['definition']}, edge['id'])
            for index in range(len(projected['definition']['steps'])):
                step_parameters(projected, catalog, index)
        if draft['layout']:
            nodes = {node['id']: node for node in draft['definition']['graph']['nodes']}
            if any(node['id'] not in nodes or (node['field'], node['value'])
                   != (nodes[node['id']]['field'], nodes[node['id']]['value']) for node in draft['layout']['nodes']):
                raise ValueError('behavior_layout_state_mismatch')
    else:
        for index in range(len(draft['definition']['steps'])):
            step_parameters({'definition': draft['definition']}, catalog, index)
    return draft


def save_visual(value, session):
    """One explicit Save commits a visual edit through the original version lock.

    The internal proposal is audit only. Retrying a lost response reuses the
    same save ID; it neither creates a second teaching nor executes a device.
    """
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.models import VisualSaveRequest

    service._session(session, admin=True)
    request = VisualSaveRequest.model_validate(value)
    if request.definition.graph is not None and request.connections is not None:
        raise ValueError('behavior_graph_cannot_use_board_group')
    if request.connections is not None:
        return _save_connections(request, session)
    body = request.model_dump(exclude={'save_id', 'connections'}, exclude_unset=True)
    normalized = request.model_dump(exclude={'save_id', 'connections'})
    trigger = (normalized.get('definition') or {}).get('trigger') or {}
    if trigger.get('event_id') == 'system.timer':
        from cloud.agents.common.training.timers import normalize_timer
        trigger['where'] = normalize_timer(trigger['where'])
        body['definition'] = normalized['definition']
    token = f"{session['session_id']}:{request.unit_id}:{request.save_id}"
    proposal_id = 'vsave_' + sha256(token.encode()).hexdigest()[:32]
    card = service._target(request.unit_id, session['space_id'])
    if request.layout is not None:
        normalized['layout'] = request.layout.model_dump(exclude_none=True)
        body['layout'] = normalized['layout']
    with store.partition_lock(request.unit_id, space_id=session['space_id']) as data:
        if proposal_id in data['board_saves']:
            raise service.TrainingError('save_request_changed', 409)
        previous = data['proposals'].get(proposal_id)
        if previous:
            if previous['request'] != normalized:
                raise service.TrainingError('save_request_changed', 409)
            saved = data['confirmed_proposals'].get(proposal_id)
            if saved:
                return deepcopy(saved)
    validate_draft({'definition': request.definition.model_dump(),
        'capability_hash': request.capability_hash, 'name': request.name or '新的教导',
        'layout': request.layout.model_dump(exclude_none=True) if request.layout else None}, card)
    trusted = {**session, 'training_source': service.UserText(
        session['session_id'], '通过行为白板保存：' + (request.name or '教导'))}
    service.propose(body, trusted, source_kind='visual_save', proposal_id=proposal_id)
    return service.confirm(proposal_id, request.expected_revision, session,
                           capability_hash=request.capability_hash)


def project_group(record, data):
    """Display grouping only; every edge remains an original executable Record."""
    if is_graph(record['definition']):
        return record
    members = data['board_groups'].get(record['teaching_id'])
    if not members:
        return record
    edges = []
    for member in members:
        current = data['records'].get(member['teaching_id'])
        if current and current['desired_status'] != 'removed':
            edges.append({**deepcopy(member), 'revision': current['revision'],
                          'definition': deepcopy(current['definition'])})
    return {**record, 'board': {'layout': deepcopy(record.get('layout')), 'edges': edges}}


def remove_group(unit_id, teaching_id, expected_revision, session, capability_hash):
    from uuid import uuid4
    from cloud.agents.common.training import service, store

    with store.partition_lock(unit_id, space_id=session['space_id'], write=True) as data:
        members = data['board_groups'].get(teaching_id)
        if members is None:
            return None
        current = data['records'][teaching_id]
        if current['revision'] != expected_revision or current['desired_status'] == 'removed':
            raise service.TrainingError('revision_conflict', 409)
        catalog = catalog_for(service._target(unit_id, session['space_id']))
        if capability_hash is not None and capability_hash != catalog['hash']:
            raise service.TrainingError('capability_changed', 409)
        result = None
        for key in {teaching_id, *(member['teaching_id'] for member in members)}:
            record = data['records'][key]
            saved = service._commit(data, {**record, 'desired_status': 'removed'}, record['revision'], 'group_' + uuid4().hex)
            if key == teaching_id:
                result = saved
        cursor = data['cursor']
    service._emit('training.updated', space_id=session['space_id'], unit_id=unit_id,
                  teaching_id=teaching_id, revision=result['revision'], cursor=cursor)
    return result


def _save_connections(request, session):
    """Atomically save independent event/action edges through the existing store.

    The board is a presentation group, never an alternate executor. Each member
    keeps its own exact record/revision and enters the original role Graph.
    """
    from uuid import uuid4
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.policy import conflicts
    from cloud.agents.common.training.models import Record

    card = service._target(request.unit_id, session['space_id'])
    catalog = catalog_for(card)
    if catalog['hash'] != request.capability_hash:
        raise service.TrainingError('capability_changed', 409)
    token = f"{session['session_id']}:{request.unit_id}:{request.save_id}"
    save_id = 'vsave_' + sha256(token.encode()).hexdigest()[:32]
    fingerprint = sha256(json.dumps(request.model_dump(), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    layout = validate_layout(request.layout.model_dump(exclude_none=True) if request.layout else None, card)
    if not layout:
        raise ValueError('board_layout_required')
    nodes = {node['id']: node for node in layout['nodes']}
    connections = request.model_dump()['connections']
    if len({row['id'] for row in connections}) != len(connections):
        raise ValueError('duplicate_board_connection')
    for row in connections:
        definition = validate_draft({'definition': row['definition'], 'capability_hash': request.capability_hash}, card)['definition']
        row['definition'] = definition
        if any(key not in nodes for key in [row['source'], row['target'], *row['via']]):
            raise ValueError('unknown_board_endpoint')
        start = nodes[row['source']]
        if not any(edge['state_field'] == start['field'] and edge['src'] == start['value']
                   for edge in catalog['transitions'] if edge['id'] in definition['steps'][0]['transition_ids']):
            raise ValueError('board_source_mismatch')
        end_id = row['completionTarget'] or row['target']
        end = nodes.get(end_id)
        spec = next(edge for edge in catalog['transitions'] if edge['id'] in definition['steps'][-1]['transition_ids'])
        if not end or (spec['state_field'], spec['completion_state']) != (end['field'], end['value']):
            raise ValueError('board_target_mismatch')
    with store.partition_lock(request.unit_id, space_id=session['space_id'], write=True) as data:
        if save_id in data['proposals']:
            raise service.TrainingError('save_request_changed', 409)
        receipt = data['board_saves'].get(save_id)
        if receipt:
            if receipt['fingerprint'] != fingerprint:
                raise service.TrainingError('save_request_changed', 409)
            return {**deepcopy(receipt['record']), 'board': {
                'layout': deepcopy(receipt['record']['layout']), 'edges': deepcopy(receipt['members'])}}
        pending = service._proposal(data, request.supersedes_proposal_id, session) if request.supersedes_proposal_id else None
        if pending and (pending['request']['teaching_id'], pending['request']['expected_revision']) != (request.teaching_id, request.expected_revision):
            raise service.TrainingError('proposal_base_mismatch', 409)
        parent = request.teaching_id or (pending['record']['teaching_id'] if pending else 'trn_' + uuid4().hex)
        current = data['records'].get(parent)
        if (request.operation == 'update' and (not current or current['revision'] != request.expected_revision)):
            raise service.TrainingError('revision_conflict', 409)
        if current and current['desired_status'] == 'removed':
            raise service.TrainingError('teaching_removed', 409)
        allowed = {parent, *(row['teaching_id'] for row in data['board_groups'].get(parent, []))}
        for row in connections:
            if row['teaching_id']:
                old = data['records'].get(row['teaching_id'])
                if row['teaching_id'] not in allowed or not old or old['revision'] != row['expected_revision']:
                    raise service.TrainingError('revision_conflict', 409)
        now = time.time()
        records, members, assigned = [], [], set()
        for index, row in enumerate(connections):
            key = parent if index == 0 else row['teaching_id'] or 'trn_' + uuid4().hex
            if key in assigned:
                raise ValueError('duplicate_board_record')
            assigned.add(key)
            old = data['records'].get(key)
            record = deepcopy(old) if old else {'schema_version': 2, 'teaching_id': key,
                'unit_id': request.unit_id, 'space_id': session['space_id'], 'revision': 1,
                'history': [], 'created_at': now, 'updated_at': now, 'desired_status': 'enabled'}
            record.update(name=request.name or (current or {}).get('name') or '新的教导',
                source_text='通过行为白板保存', definition=row['definition'], effect_text=None,
                layout=layout if index == 0 else None, capability_hash=request.capability_hash, loaded_revision=None)
            record = Record.model_validate(record).model_dump()
            others = [item for key, item in data['records'].items() if key not in allowed] + records
            found = conflicts(record['definition'], others)
            if found:
                raise service.TrainingError('training_conflict', 409, details=found)
            records.append(record)
            members.append({key: deepcopy(row[key]) for key in ('id', 'source', 'target', 'via', 'completionTarget')} | {'teaching_id': record['teaching_id']})
        for index, record in enumerate(records):
            old = data['records'].get(record['teaching_id'])
            records[index] = service._commit(data, record, old['revision'] if old else 0, save_id + '_' + str(index))
        for removed in allowed - assigned:
            old = data['records'].get(removed)
            if old and old['desired_status'] != 'removed':
                service._commit(data, {**old, 'desired_status': 'removed'}, old['revision'], save_id + '_remove_' + removed)
        data['board_groups'][parent] = members
        if pending:
            pending['superseded_by'] = save_id
        result = project_group(records[0], data)
        data['board_saves'][save_id] = {'fingerprint': fingerprint, 'record': records[0], 'members': result['board']['edges']}
        cursor = data['cursor']
    service._emit('training.updated', space_id=session['space_id'], unit_id=request.unit_id,
                  teaching_id=parent, revision=result['revision'], cursor=cursor)
    return result


def prepare_manual(value, card, context):
    if context.origin_kind != 'user_delegated':
        raise ValueError('direct_user_request_required')
    # Visitors retain the original per-tool permission checks. They can play
    # a basic transition, but cannot use this path to persist a configuration.
    draft = validate_draft(value, card, actor='admin')
    definition = deepcopy(draft['definition'])
    definition.update(trigger=None, situation=None, emotion=None,
                      cooldown_s=None, origins=['user_delegated'])
    definition = validate_definition(definition, catalog_for(card))
    digest = sha256(json.dumps(draft, sort_keys=True, ensure_ascii=False,
                               separators=(',', ':')).encode()).hexdigest()
    now = time.time()
    record = {'schema_version': 2, 'unit_id': card['unit_id'],
        'space_id': context.space_id, 'teaching_id': 'board_' + digest[:32],
        'revision': 1, 'definition': definition, 'name': draft['name'],
        'source_text': '手动执行行为白板', 'effect_text': None,
        'capability_hash': draft['capability_hash'], 'desired_status': 'enabled',
        'loaded_revision': None, 'created_at': now, 'updated_at': now, 'history': []}
    return {'unit_id': card['unit_id'], 'training_ref': record['teaching_id'],
        'training_revision': 1, 'training_overrides': {}, 'record': record,
        'steps': [step_parameters(record, catalog_for(card), index)
                  for index in range(len(definition['steps']))], 'transient': True}


def draft_context(value):
    return {'behavior_draft': value,
        'instruction': '这是用户当前编辑的未保存行为草案。根据本轮原话修改同一完整定义，'
        '通过原 propose_training 产生待确认提案；编辑不执行，不表示观察事件已发生。'
        '保留未要求修改的触发、动作顺序、条件和参数。'}
