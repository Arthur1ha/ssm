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
    from cloud.agents.common.training.authoring import behavior_definition, authored_definition
    definition = draft['definition']
    if any(definition.get(key) is not None for key in ('trigger', 'situation', 'emotion', 'cooldown_s')):
        raise ValueError('behavior_start_requires_response_policy')
    draft['definition'] = behavior_definition(authored_definition(definition), catalog)
    draft['layout'] = validate_layout(draft.get('layout'), card)
    # A visual definition is complete before it can enter a proposal or run.
    if is_graph(draft['definition']):
        for edge in draft['definition']['graph']['transitions']:
            if edge.get('behavior') is not None:
                continue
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
    """An explicit visual Save confirms a one-behavior teaching bundle."""
    from cloud.agents.common.training import service
    from cloud.agents.common.training.models import VisualBehaviorSaveRequest

    service._session(session, admin=True)
    request = VisualBehaviorSaveRequest.model_validate(value)
    body = request.model_dump(exclude={'save_id', 'unit_id', 'capability_hash'})
    body['key'] = 'behavior'
    token = f"{session['session_id']}:{request.unit_id}:{request.save_id}"
    proposal_id = 'vsave_' + sha256(token.encode()).hexdigest()[:32]
    trusted = {**session, 'training_source': service.UserText(
        session['session_id'], '通过行为白板保存：' + request.name)}
    service.propose({'unit_id': request.unit_id, 'capability_hash': request.capability_hash,
        'behaviors': [body]}, trusted, source_kind='visual_save', proposal_id=proposal_id)
    return service.confirm(proposal_id, 0, session, capability_hash=request.capability_hash)['behaviors'][0]


def prepare_manual(value, card, context):
    if context.origin_kind != 'user_delegated':
        raise ValueError('direct_user_request_required')
    # Visitors retain the original per-tool permission checks. They can play
    # a basic transition, but cannot use this path to persist a configuration.
    draft = validate_draft(value, card, actor='admin')
    definition = deepcopy(draft['definition'])
    definition.update(reusable=True, origins=['user_delegated'])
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
        'instruction': '这是用户当前编辑的未保存行为草案，仅作指代上下文，不决定本轮目标。'
        '只有本轮原话要求修改它时，才修改同一完整定义，通过原 propose_training 产生待确认提案，'
        '保留未要求修改的触发、动作顺序、条件和参数。独立新要求创建新对象；'
        '提到其他已有行为时查询对应行为，不因打开此草案而并入本草案。'
        '编辑不执行，不表示观察事件已发生。'}
