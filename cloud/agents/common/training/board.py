"""Visual authoring and exact saved execution through the existing role Graphs.

Editing never executes. Play resolves the persisted identity and version; it
does not save editor input or invent an observation of its event.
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


def validate_graph_layout(layout, definition, catalog):
    """Layout may explain a declared running state, never alter execution."""
    if not layout:
        return
    graph = definition['graph']
    nodes = {node['id']: node for node in graph['nodes']}
    placed = {node['id']: node for node in layout['nodes']}
    edges = {edge['id']: edge for edge in graph['transitions']}
    transitions = {edge['id']: edge for edge in catalog['transitions']}
    execution_nodes = set()
    for display in layout['edges']:
        target_id = display.get('executionTarget')
        if target_id is None:
            continue
        edge, target = edges.get(display['id']), placed.get(target_id)
        if edge is None or target is None or edge.get('behavior') or not edge.get('steps'):
            raise ValueError('invalid_behavior_execution_layout')
        last = [transitions[key] for key in edge['steps'][-1]['transition_ids']]
        if any((spec['state_field'], spec['dst']) != (target['field'], target['value'])
               or spec['dst'] == spec.get('completion_state', spec['dst']) for spec in last):
            raise ValueError('behavior_execution_layout_state_mismatch')
        execution_nodes.add(target_id)
    for node in layout['nodes']:
        expected = nodes.get(node['id'])
        if expected is None:
            if node['id'] not in execution_nodes:
                raise ValueError('behavior_layout_state_mismatch')
        elif (node['field'], node['value']) != (expected['field'], expected['value']):
            raise ValueError('behavior_layout_state_mismatch')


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
    selected = draft.get('user_transition_id')
    graph = draft['definition'].get('graph')
    if draft.get('resume_graph_run_id') and not selected:
        raise ValueError('manual_continuation_requires_transition')
    if selected:
        edge = next((edge for edge in (graph or {}).get('transitions', []) if edge['id'] == selected), None)
        if not edge or (edge.get('trigger') or {}).get('event_id') != 'user.request':
            raise ValueError('user_transition_requires_user_request')
    draft['layout'] = validate_layout(draft.get('layout'), card)
    # A visual definition is complete before it can enter a proposal or run.
    if is_graph(draft['definition']):
        for edge in draft['definition']['graph']['transitions']:
            if edge.get('behavior') is not None:
                continue
            projected = project_transition({'definition': draft['definition']}, edge['id'])
            for index in range(len(projected['definition']['steps'])):
                step_parameters(projected, catalog, index)
        validate_graph_layout(draft['layout'], draft['definition'], catalog)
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


def saved_run(value, card, *, space_id='main'):
    """Resolve only the enabled, exact saved version in the trusted partition."""
    from cloud.agents.common.training import store
    from cloud.agents.common.training.catalog import capability_matches
    from cloud.agents.common.training.models import SavedBehaviorRun
    request = SavedBehaviorRun.model_validate(value).model_dump(exclude_none=True)
    record = next((row for row in store.list_records(card['unit_id'], space_id=space_id)
                   if row['teaching_id'] == request['teaching_id']), None)
    if record is None or record['desired_status'] != 'enabled':
        raise ValueError('training_not_enabled')
    if record['revision'] != request['revision']:
        raise ValueError('training_revision_changed')
    catalog = catalog_for(card)
    if not capability_matches(record, catalog):
        raise ValueError('capability_changed')
    if 'user_delegated' not in record['definition']['origins']:
        raise ValueError('training_origin_mismatch')
    selected = request.get('user_transition_id')
    if request.get('resume_graph_run_id') and not selected:
        raise ValueError('manual_continuation_requires_transition')
    if selected:
        edge = next((edge for edge in (record['definition'].get('graph') or {}).get('transitions', [])
                     if edge['id'] == selected), None)
        if not edge or (edge.get('trigger') or {}).get('event_id') != 'user.request':
            raise ValueError('user_transition_requires_user_request')
    return request, record, catalog


def saved_continuation(value, card, session):
    request, record, _ = saved_run(value, card, space_id=session.get('space_id', 'main'))
    if not request.get('resume_graph_run_id'):
        return None
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.common.training.graph_runtime import _head
    from cloud.space.user_goals import get_goal_registry
    state = _head(FileRunIndex().active_behavior(card['unit_id'], session.get('space_id', 'main')))
    saved = (state or {}).get('context', {})
    if (not state or state.get('done') or not state.get('waiting') or state.get('frames')
            or state['run_id'] != request['resume_graph_run_id']
            or state['reference'] != record['teaching_id'] or state['revision'] != record['revision']
            or saved.get('origin_kind') != 'user_delegated'
            or saved.get('session_id') != session['session_id'] or saved.get('actor') != session['actor']
            or not get_goal_registry().is_current(saved.get('goal_revision', 0))
            or saved.get('expires_at', 0) <= time.time()):
        raise ValueError('saved_behavior_continuation_changed')
    edge = next(edge for edge in record['definition']['graph']['transitions']
                if edge['id'] == request['user_transition_id'])
    if edge['source'] != state['node']:
        raise ValueError('user_transition_not_waiting')
    return state


def prepare_saved(value, card, context, *, request_id=None):
    if context.origin_kind != 'user_delegated':
        raise ValueError('direct_user_request_required')
    request, record, catalog = saved_run(value, card, space_id=context.space_id)
    prepared = {'unit_id': card['unit_id'], 'catalog': catalog, 'record': record,
        'training_ref': record['teaching_id'], 'training_revision': record['revision'],
        'training_overrides': {}, 'steps': record['definition']['steps']}
    if not is_graph(record['definition']):
        return prepared
    token = str(request_id or context.goal_revision or record['teaching_id'])
    now = time.time()
    occurrence = {'id': 'user.request', 'event_id': 'user_' + sha256(
        (context.session_id + '\0' + token).encode()).hexdigest(),
        'session_id': context.session_id, 'target_unit_id': card['unit_id'],
        'goal_revision': context.goal_revision, 'ts': now,
        'deadline': min(float(context.expires_at or now + 300), now + 300), 'values': {},
        **({'requested_transition_id': request['user_transition_id']} if request.get('user_transition_id') else {})}
    if request.get('resume_graph_run_id'):
        state = saved_continuation(request, card, {'session_id': context.session_id,
            'actor': context.actor, 'space_id': context.space_id})
        if state['context']['goal_revision'] != context.goal_revision:
            raise ValueError('saved_behavior_continuation_changed')
        from cloud.agents.common.training.graph_runtime import prepare_event_resume
        resumed, trusted, original_run_id = prepare_event_resume(
            {'state': state, 'event': occurrence, 'resume_depth': 0}, context)
        resumed.update(execution_context=trusted, graph_execution_run_id=original_run_id)
        return resumed
    prepared['trigger_event'] = occurrence
    if request.get('user_transition_id'):
        prepared['saved_user_transition_id'] = request['user_transition_id']
    return prepared


def _manual_identity(draft):
    # Requests select a transition in the same immutable graph; the selection
    # and a continuation token do not create a different behavior identity.
    content = {key: value for key, value in draft.items()
               if key not in {'user_transition_id', 'resume_graph_run_id'}}
    return 'board_' + sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                      separators=(',', ':')).encode()).hexdigest()[:32]


def manual_continuation(value, card, session):
    """Resolve an explicit continuation from the server's original checkpoint."""
    if not value.get('resume_graph_run_id'):
        return None
    from cloud.agents.common.run_index import FileRunIndex
    from cloud.agents.common.training.graph_runtime import _head
    from cloud.space.user_goals import get_goal_registry
    draft = validate_draft(value, card, actor='admin')
    pointer = FileRunIndex().active_behavior(card['unit_id'], session.get('space_id', 'main'))
    state = _head(pointer)
    saved = (state or {}).get('context', {})
    root = state['frames'][0]['prepared'] if state and state.get('frames') else (state or {}).get('prepared', {})
    if (not state or state.get('done') or not state.get('waiting')
            or state['run_id'] != draft['resume_graph_run_id']
            or not draft.get('user_transition_id') or state.get('frames')
            or saved.get('origin_kind') != 'user_delegated'
            or saved.get('session_id') != session['session_id']
            or saved.get('actor') != session['actor']
            or root.get('training_ref') != _manual_identity(draft)
            or not get_goal_registry().is_current(saved.get('goal_revision', 0))
            or saved.get('expires_at', 0) <= time.time()):
        raise ValueError('manual_behavior_continuation_changed')
    edge = next((edge for edge in root['record']['definition']['graph']['transitions']
                 if edge['id'] == draft['user_transition_id']), None)
    if (not edge or edge['source'] != state['node']
            or (edge.get('trigger') or {}).get('event_id') != 'user.request'):
        raise ValueError('user_transition_not_waiting')
    return state


def prepare_manual(value, card, context, *, request_id=None):
    if context.origin_kind != 'user_delegated':
        raise ValueError('direct_user_request_required')
    # Visitors retain the original per-tool permission checks. They can play
    # a basic transition, but cannot use this path to persist a configuration.
    draft = validate_draft(value, card, actor='admin')
    definition = deepcopy(draft['definition'])
    definition.update(reusable=True, origins=['user_delegated'])
    definition = validate_definition(definition, catalog_for(card))
    identity = _manual_identity(draft)
    now = time.time()
    record = {'schema_version': 2, 'unit_id': card['unit_id'],
        'space_id': context.space_id, 'teaching_id': identity,
        'revision': 1, 'definition': definition, 'name': draft['name'],
        'source_text': '手动执行行为白板', 'effect_text': None,
        'capability_hash': draft['capability_hash'], 'desired_status': 'enabled',
        'loaded_revision': None, 'created_at': now, 'updated_at': now, 'history': []}
    prepared = {'unit_id': card['unit_id'], 'catalog': catalog_for(card), 'training_ref': record['teaching_id'],
        'training_revision': 1, 'training_overrides': {}, 'record': record,
        'steps': [step_parameters(record, catalog_for(card), index)
                  for index in range(len(definition['steps']))], 'transient': True}
    if not is_graph(definition):
        if draft.get('user_transition_id') or draft.get('resume_graph_run_id'):
            raise ValueError('user_transition_requires_graph')
        return prepared
    selected = draft.get('user_transition_id')
    edge = next((edge for edge in definition['graph']['transitions'] if edge['id'] == selected), None)
    if selected and (not edge or (edge.get('trigger') or {}).get('event_id') != 'user.request'):
        raise ValueError('user_transition_requires_user_request')
    token = str(request_id or context.goal_revision or identity)
    now = time.time()
    occurrence = {'id': 'user.request', 'event_id': 'user_' + sha256(
        (context.session_id + '\0' + token).encode()).hexdigest(),
        'session_id': context.session_id, 'target_unit_id': card['unit_id'],
        'goal_revision': context.goal_revision, 'ts': now,
        'deadline': min(float(context.expires_at or now + 300), now + 300),
        'values': {}, **({'requested_transition_id': selected} if selected else {})}
    if draft.get('resume_graph_run_id'):
        state = manual_continuation(draft, card, {'session_id': context.session_id,
            'actor': context.actor, 'space_id': context.space_id})
        if state['context']['goal_revision'] != context.goal_revision:
            raise ValueError('manual_behavior_continuation_changed')
        from cloud.agents.common.training.graph_runtime import prepare_event_resume
        resumed, trusted, original_run_id = prepare_event_resume(
            {'state': state, 'event': occurrence, 'resume_depth': 0}, context)
        resumed.update(execution_context=trusted, graph_execution_run_id=original_run_id)
        return resumed
    prepared['trigger_event'] = occurrence
    if edge:
        prepared['manual_entry_node'] = edge['source']
    return prepared


def draft_context(value):
    return {'behavior_draft': value,
        'instruction': '这是用户当前编辑的未保存行为草案，仅作指代上下文，不决定本轮目标。'
        '只有本轮原话要求修改它时，才修改同一完整定义，通过原 propose_training 产生待确认提案，'
        '保留未要求修改的触发、动作顺序、条件和参数。独立新要求创建新对象；'
        '提到其他已有行为时查询对应行为，不因打开此草案而并入本草案。'
        '编辑不执行，不表示观察事件已发生。'}
