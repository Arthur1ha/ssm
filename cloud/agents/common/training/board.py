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
    for index in range(len(draft['definition']['steps'])):
        step_parameters({'definition': draft['definition']}, catalog, index)
    return draft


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
