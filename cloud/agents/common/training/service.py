"""Proposal/confirmation service owned by the API; no device execution here.

UserText and ExecutorContext are constructed by trusted API adapters, never from
model arguments. Loading does not grant execution: later executors must use the
store's partition lock and revalidate each reservation against the current definition.
"""
from copy import deepcopy
from dataclasses import dataclass
import time
from typing import Callable
from uuid import uuid4

from pydantic import TypeAdapter
from cloud.agents.common.training.catalog import catalog_for, capability_matches
from cloud.agents.common.training.models import (
    Identifier, LoadedRequest, ParameterEdit,
)
from cloud.agents.common.training.policy import (
    validate_definition, definition_transition_ids, step_parameters, evaluate,
)
from cloud.agents.common.training import store
from cloud.agents.common.training.graph_definition import (
    graph_transition, is_graph, iter_steps, project_transition,
)

_IDENTIFIER = TypeAdapter(Identifier)
_BOOT_ID = 'boot_' + uuid4().hex
_event_sink: Callable | None = None


class TrainingError(ValueError):
    def __init__(self, code: str, status_code: int = 422, *, details=None):
        super().__init__(code)
        self.code, self.status_code, self.details = code, status_code, details


@dataclass(frozen=True)
class UserText:
    session_id: str
    text: str
    run_id: str | None = None


@dataclass(frozen=True)
class ExecutorContext:
    executor_id: str
    space_id: str


def configure_events(sink: Callable) -> None:
    global _event_sink
    _event_sink = sink


def _emit(event, **context):
    if _event_sink:
        _event_sink(event, **context)


def _now():
    return time.time()


def _session(session, *, admin=False):
    if not isinstance(session, dict) or session.get('actor') not in ('admin', 'visitor'):
        raise TrainingError('authentication_required', 401)
    if session.get('expires_at', 0) <= _now():
        raise TrainingError('session_expired', 401)
    _IDENTIFIER.validate_python(session.get('session_id'))
    _IDENTIFIER.validate_python(session.get('space_id'))
    if admin and session['actor'] != 'admin':
        raise TrainingError('administrator_required', 403)


def _targets(space_id):
    from cloud.cards.registry import get_registry
    from cloud.space.registry import get_space_cards, get_space_registry
    registry = get_space_registry()
    if registry.get_space()['id'] != space_id:
        return {}
    cards = get_registry().get_all_cards()
    return {uid: card for uid, card in get_space_cards(cards, registry).items()
            if card.get('agent_type') != 'sensor'}


def _target(unit_id, space_id):
    _IDENTIFIER.validate_python(unit_id)
    card = _targets(space_id).get(unit_id)
    if card is None:
        raise TrainingError('device_not_in_space', 404)
    return card


def _check_catalog(record, catalog):
    if not capability_matches(record, catalog):
        raise TrainingError('capability_changed', 409)
    try:
        validate_definition(record['definition'], catalog)
    except ValueError as exc:
        raise TrainingError('invalid_definition', details=str(exc)) from exc


def configuration_reasons(record, catalog, *, origin_kind=None):
    """Describe current configuration limits without granting execution.

    A blocked record still exists. Read projections retain it; dispatch keeps
    using the authoritative checks on the complete, locked record.
    """
    reasons = []
    if record['desired_status'] != 'enabled':
        reasons.append({'code': record['desired_status']})
    if origin_kind is not None and origin_kind not in record['definition']['origins']:
        reasons.append({'code': 'training_origin_mismatch'})
    try:
        _check_catalog(record, catalog)
    except TrainingError as exc:
        reasons.append({'code': exc.code})
    return reasons


def _commit(data, record, expected_revision, proposal_id):
    try:
        return store.commit_locked(data, record, expected_revision=expected_revision, proposal_id=proposal_id)
    except store.StorageError:
        raise
    except ValueError as exc:
        code = str(exc)
        raise TrainingError(code, 409 if code == 'revision_conflict' else 422) from exc


def _condition_text(condition, catalog):
    field, value = condition['field'], condition['value']
    if field == 'requester_is_owner' and condition['op'] == 'eq':
        return '请求者是主人' if value else '请求者不是主人'
    spec = catalog['state_fields'].get(field, {})
    values = value if condition['op'] == 'in' else [value]
    labels = spec.get('labels', {})
    rendered = '或'.join(str(labels.get(item, item)) for item in values)
    return str(spec.get('label') or field) + '为' + rendered


def _explain(record, catalog):
    edges = {edge['id']: edge for edge in catalog['transitions']}
    definition = record['definition']
    scope = '可直接执行，也可由响应策略选择'
    summaries = []
    for index, step in enumerate(iter_steps(definition)):
        selected = [edges[key] for key in step['transition_ids'] if key in edges]
        label = '、'.join(dict.fromkeys(
            f"{edge.get('source_label', edge['src'])} → {edge.get('destination_label', edge['dst'])}"
            for edge in selected)) or '目标转换能力已变化'
        goal_text = None
        if step.get('goal_state') and selected:
            goal_text = '已经' + selected[0].get('destination_label', step['goal_state']) + '时跳过'
        summaries.append({'step_index': index, 'label': label,
                          'actionText': ' / '.join(dict.fromkeys(
                              catalog.get('presentation', {}).get('actions', {}).get(edge['action'], edge['action'])
                              for edge in selected)),
                          'transition_ids': list(step['transition_ids']),
                          'conditions': deepcopy(step['conditions']),
                          'conditionText': '，且'.join(_condition_text(item, catalog) for item in step['conditions']),
                          'defaults': deepcopy(step['defaults']),
                          'goal_state': step.get('goal_state'), 'goalText': goal_text})
    return {'transitionLabel': ('；' if is_graph(definition) else '，然后').join(step['label'] for step in summaries),
            'summaryText': record['name'],
            'changeText': ('删除这条规则：' + record['name'] if record['desired_status'] == 'removed'
                           else record.get('effect_text') or record['name']),
            'scopeText': scope,
            'transition_ids': definition_transition_ids(definition), 'stepSummaries': summaries}


def propose(request: dict, session: dict, *, source_kind='conversation', proposal_id=None) -> dict:
    from cloud.agents.common.training.authoring import propose as propose_bundle
    return propose_bundle(request, session, source_kind=source_kind, proposal_id=proposal_id)


def get_proposal(proposal_id: str, session: dict) -> dict:
    from cloud.agents.common.training.authoring import get_proposal as read_bundle
    return read_bundle(proposal_id, session)


def list_proposals(session: dict, *, unit_id: str | None = None) -> dict:
    from cloud.agents.common.training.authoring import list_proposals as list_bundles
    return list_bundles(session, unit_id=unit_id)


def cancel(proposal_id: str, session: dict) -> dict:
    from cloud.agents.common.training.authoring import cancel as cancel_bundle
    return cancel_bundle(proposal_id, session)


def confirm(proposal_id: str, expected_revision: int, session: dict, *, capability_hash: str | None = None) -> dict:
    from cloud.agents.common.training.authoring import confirm as confirm_bundle
    return confirm_bundle(proposal_id, expected_revision, session, capability_hash=capability_hash)


def _find_record(teaching_id, session):
    _IDENTIFIER.validate_python(teaching_id)
    for unit_id in _targets(session['space_id']):
        with store.partition_lock(unit_id, space_id=session['space_id']) as data:
            if teaching_id in data['records']:
                return unit_id
    raise TrainingError('teaching_not_found', 404)


def update_parameters(teaching_id: str, request: dict, session: dict) -> dict:
    """Edit saved action parameters, preserving behavior identity and guards."""
    _session(session, admin=True)
    patch = ParameterEdit.model_validate(request).model_dump(exclude_unset=True)
    unit_id = _find_record(teaching_id, session)
    catalog = catalog_for(_target(unit_id, session['space_id']))
    with store.partition_lock(unit_id, space_id=session['space_id']) as data:
        current = deepcopy(data['records'][teaching_id])
    if current['desired_status'] == 'removed':
        raise TrainingError('teaching_removed', 409)
    if current['revision'] != patch['expected_revision']:
        raise TrainingError('revision_conflict', 409)
    if (not capability_matches(current, catalog)
            or patch['capability_hash'] not in {current['capability_hash'], catalog['hash']}):
        raise TrainingError('capability_changed', 409)
    definition = deepcopy(current['definition'])
    if is_graph(definition):
        raise TrainingError('behavior_graph_requires_full_definition')

    def replace_existing(target, values):
        if not set(values) <= set(target):
            raise TrainingError('parameter_not_editable')
        for key, value in values.items():
            if type(value) not in (bool, str, int, float) or type(target[key]) not in (bool, str, int, float):
                raise TrainingError('parameter_not_editable')
            target[key] = value

    seen = set()
    edges = {edge['id']: edge for edge in catalog['transitions']}
    for edit in patch.get('steps', []):
        index = edit['step_index']
        if index in seen or index >= len(definition['steps']):
            raise TrainingError('training_step_invalid')
        seen.add(index)
        step = definition['steps'][index]
        if any(set(edit['params']) & set(edges.get(key, {}).get('fixed_params', []))
               for key in step['transition_ids']):
            raise TrainingError('parameter_not_editable')
        for key in step['transition_ids']:
            properties = edges.get(key, {}).get('params_schema', {}).get('properties', {})
            if any(properties.get(name, {}).get('readOnly') or 'const' in properties.get(name, {}) for name in edit['params']):
                raise TrainingError('parameter_not_editable')
        replace_existing(step['defaults'], edit['params'])
    # Reuse every existing capability, parameter, event and conflict validation.
    try:
        definition = validate_definition(definition, catalog)
    except ValueError as exc:
        raise TrainingError('invalid_parameter_value', details=str(exc)) from exc
    if definition == current['definition']:
        return {**current, **_explain(current, catalog)}
    # The explicit edit produces a new version against today's catalog. The
    # old immutable version and its original fingerprint remain in history.
    patch['capability_hash'] = catalog['hash']
    actions = []
    for step in definition['steps']:
        names = list(dict.fromkeys(catalog.get('presentation', {}).get('actions', {}).get(
            edges[key]['action'], edges[key]['action']) for key in step['transition_ids']))
        params = '，'.join(f'{key}={value}' for key, value in step['defaults'].items())
        actions.append(' / '.join(names) + (f'（{params}）' if params else ''))
    summary = '，然后'.join(actions)[:1200]
    trusted = {**session, 'training_source': UserText(session['session_id'], '调整行为参数：' + summary)}
    from cloud.agents.common.training.authoring import authored_definition
    preview = propose({'unit_id': unit_id, 'capability_hash': patch['capability_hash'], 'behaviors': [{
        'key': 'behavior', 'operation': 'update', 'teaching_id': teaching_id,
        'expected_revision': patch['expected_revision'], 'definition': authored_definition(definition),
        'name': current['name'], 'effect_text': summary}]}, trusted, source_kind='parameter_edit')
    saved = confirm(preview['proposal_id'], 0, session, capability_hash=patch['capability_hash'])['behaviors'][0]
    return {**saved, **_explain(saved, catalog)}


def remove_record(teaching_id: str, expected_revision: int, capability_hash: str, session: dict) -> dict:
    """Commit an explicit management deletion without a conversation proposal."""
    _session(session, admin=True)
    unit_id = _find_record(teaching_id, session)
    trusted = {**session, 'training_source': UserText(session['session_id'], '删除行为')}
    preview = propose({'unit_id': unit_id, 'capability_hash': capability_hash, 'behaviors': [{
        'key': 'behavior', 'operation': 'remove', 'teaching_id': teaching_id,
        'expected_revision': expected_revision}]}, trusted, source_kind='parameter_edit')
    return confirm(preview['proposal_id'], 0, session, capability_hash=capability_hash)['behaviors'][0]


def snapshot(unit_id: str, viewer: dict) -> dict:
    _session(viewer)
    card = _target(unit_id, viewer['space_id'])
    catalog = catalog_for(card)
    with store.partition_lock(unit_id, space_id=viewer['space_id']) as data:
        projected = []
        for current in data['records'].values():
            record = deepcopy(current)
            loaded = record['loaded_revision'] == record['revision'] and data['loaded_epoch'].get(record['teaching_id']) == _BOOT_ID
            if not loaded:
                record['loaded_revision'] = None
            reasons = configuration_reasons(record, catalog)
            if not loaded:
                reasons.append({'code': 'awaiting_load'})
            if not reasons:
                reasons.extend(_snapshot_execution_reasons(card, record, viewer, catalog))
            record.update(saved=True, load_status='loaded' if loaded else 'awaiting_load',
                          executable=not reasons, execution_reasons=reasons, **_explain(record, catalog))
            if viewer['actor'] != 'admin':
                record.pop('source_text')
                for old in record['history']:
                    old.pop('source_text')
            projected.append(record)
        from cloud.agents.common.training.authoring import preview
        proposals = [preview(proposal, data, catalog) for proposal in data['teaching_proposals'].values()
            if viewer['actor'] == 'admin' and proposal['session_id'] == viewer['session_id']
            and proposal['source_kind'] not in {'parameter_edit', 'visual_save'}
            and proposal['proposal_id'] not in data['teaching_receipts']
            and proposal.get('cancelled_at') is None and not proposal.get('superseded_by')
            and proposal['expires_at'] > _now()]
        from cloud.agents.common.training.responses.service import policy_projection
        policies = [policy_projection(row, data['records'], catalog)
                    for row in data['response_policies'].values() if row['desired_status'] != 'removed']
        return {'unit_id': unit_id, 'space_id': viewer['space_id'], 'catalog': catalog,
                'cursor': data['cursor'], 'records': projected, 'behaviors': projected,
                'policies': policies, 'proposals': proposals,
                'boards': deepcopy([row for row in data['workboards'].values()
                                    if row['desired_status'] != 'removed'])}


def acknowledge(unit_id: str, revisions: dict, service_context: ExecutorContext) -> dict:
    if not isinstance(service_context, ExecutorContext):
        raise TrainingError('internal_service_required', 403)
    _IDENTIFIER.validate_python(service_context.space_id)
    body = LoadedRequest.model_validate({'executor_id': service_context.executor_id, 'revisions': revisions}).model_dump()
    with store.partition_lock(unit_id, space_id=service_context.space_id, write=True) as data:
        card = _target(unit_id, service_context.space_id)
        expected_executor = 'go2' if card.get('agent_type') == 'robot' else 'lamp' if card.get('agent_type') == 'actuator' else None
        if body['executor_id'] != expected_executor:
            raise TrainingError('executor_target_mismatch', 403)
        catalog = catalog_for(card)
        for key, version in body['revisions'].items():
            record = data['records'].get(key)
            if record is None or version['revision'] != record['revision']:
                raise TrainingError('stale_loaded_revision', 409)
            if version['capability_hash'] != record['capability_hash']:
                raise TrainingError('capability_changed', 409)
            if record['desired_status'] == 'enabled':
                # Revocations retain their saved capability fingerprint. They
                # acknowledge removal, not execution against today's Card,
                # and must not reject the load of unrelated current rules.
                _check_catalog(record, catalog)
            record['loaded_revision'] = record['revision']
            data['loaded_epoch'][key] = _BOOT_ID
        data['cursor'] += 1
        cursor = data['cursor']
    _emit('training.loaded', space_id=service_context.space_id, unit_id=unit_id, cursor=cursor)
    return {'unit_id': unit_id, 'revisions': body['revisions'], 'cursor': cursor}


def teaching_baseline(record):
    """The first enable survives pause, edits, process restarts and revisions."""
    return next((version['updated_at'] for version in record.get('history', []) + [record]
                 if version['desired_status'] == 'enabled'), record['created_at'])


def resolve_training_step(record, catalog, step_index, current_state, overrides=None, *, graph_transition_id=None):
    """Resolve one confirmed step against the current authoritative snapshot."""
    _check_catalog(record, catalog)
    if is_graph(record['definition']):
        record = project_transition(record, graph_transition_id)
    if len(record['definition']['steps']) > 1 and overrides:
        raise TrainingError('ambiguous_overrides: specify a separate teaching revision for a multi-step parameter change')
    prepared = step_parameters(record, catalog, step_index, overrides)
    edges = [edge for edge in catalog['transitions'] if edge['id'] in prepared['transition_ids']]
    goal = prepared['goal_state']
    field = edges[0]['state_field']
    parent = edges[0].get('parent')
    if parent and current_state.get(parent['state_field']) != parent['state']:
        raise TrainingError('step_parent_state_unavailable')
    connected = current_state.get('connected', current_state.get('_connected', current_state.get('online'))) is True
    if field == 'body_state':
        fresh = current_state.get('body_telemetry_fresh') is True
    elif field == 'life_state':
        fresh = connected
    else:
        received = current_state.get('_received_at')
        fresh = type(received) in (int, float) and 0 <= time.time() - received <= 30
    if goal is not None and current_state.get(field) == goal:
        if not connected or not fresh:
            raise TrainingError('state_unknown')
        return {**prepared, 'transition_id': None, 'skip': True}
    matching = [edge for edge in edges if current_state.get(edge['state_field']) == edge['src']]
    if len(matching) != 1:
        raise TrainingError('source_state_unavailable' if not matching else 'transition_ambiguous')
    prepared = step_parameters(record, catalog, step_index, overrides, transition_id=matching[0]['id'])
    return {**prepared, 'transition_id': matching[0]['id'], 'skip': False}


def validate_training_ancestors(context, record, catalog, records):
    """Recheck every saved parent/call/version at the physical boundary."""
    ancestors = getattr(context, 'training_ancestors', None)
    if not ancestors:
        return record
    if not isinstance(ancestors, list) or len(ancestors) > 16:
        raise TrainingError('behavior_ancestry_invalid')
    indexed = dict(records) if isinstance(records, dict) else {row['teaching_id']: row for row in records}
    manual = getattr(context, 'manual_behavior', None)
    if manual and manual.get('transient') and manual.get('unit_id') == catalog['unit_id']:
        indexed[manual['record']['teaching_id']] = manual['record']
    from cloud.agents.common.run_index import FileRunIndex
    pointer = FileRunIndex().active_behavior(catalog['unit_id'], context.space_id)
    if pointer is None or pointer.get('graph_run_id') != context.training_graph_run_id:
        raise TrainingError('behavior_run_cancelled')
    seen, root = {record['teaching_id']}, None
    for position, ancestor in enumerate(ancestors):
        if not isinstance(ancestor, dict):
            raise TrainingError('behavior_ancestry_invalid')
        parent = indexed.get(ancestor.get('teaching_id'))
        if (parent is None or parent['teaching_id'] in seen
                or parent['revision'] != ancestor.get('revision')
                or parent['desired_status'] != 'enabled'
                or (parent['unit_id'], parent['space_id']) != (catalog['unit_id'], context.space_id)
                or context.origin_kind not in parent['definition']['origins']):
            raise TrainingError('behavior_ancestor_changed')
        _check_catalog(parent, catalog)
        child_id = (ancestors[position + 1].get('teaching_id') if position + 1 < len(ancestors)
                    else record['teaching_id'])
        edge = graph_transition(parent, ancestor.get('transition_id'))
        if (edge.get('behavior') or {}).get('teaching_id') != child_id:
            raise TrainingError('behavior_ancestry_invalid')
        seen.add(parent['teaching_id'])
        root = root or parent
    return root


def validate_response_application(context, record, catalog, policies, records, *, require_fresh=True):
    """Validate a server-selected policy against the caller's locked partition."""
    if context.response_policy_id is None and context.response_policy_revision is None:
        return None
    record = validate_training_ancestors(context, record, catalog, records)
    from cloud.agents.common.training.responses.service import validate_admission
    occurrence = getattr(context, 'training_graph_start_event', None) or context.trigger_event
    if (not context.response_policy_id or type(context.response_policy_revision) is not int
            or context.origin_kind != 'agent_autonomous' or context.trigger_ref is not None
            or context.training_overrides or context.manual_behavior is not None
            or not isinstance(occurrence, dict)
            or occurrence.get('simulation') is True
            or occurrence.get('goal_revision') != context.goal_revision
            or policies is None):
        raise TrainingError('response_authorization_invalid')
    return validate_admission(
        context.response_policy_id, context.response_policy_revision,
        record['teaching_id'], record['revision'], occurrence,
        catalog, policies, records, now=time.time(), require_fresh=require_fresh,
        entry_node=context.response_entry_node)


def _selected_application(records, card, catalog, current, action, params, context,
                          response_policies=None, *, navigation_continuation=False, navigation_started=False):
    if context.trigger_ref is not None or context.trigger_revision is not None:
        raise TrainingError('trigger_authorization_invalid')
    reference = context.training_ref
    if reference is None:
        if (context.training_revision is not None or context.trigger_revision is not None
                or context.response_policy_id is not None or context.response_policy_revision is not None):
            raise TrainingError('training_selection_invalid')
        return None, None
    if context.origin_kind == 'agent_autonomous' and (
            context.response_policy_id is None or context.response_policy_revision is None):
        raise TrainingError('response_policy_required')
    selected = next((row for row in records if row['teaching_id'] == reference), None)
    if (selected is None or selected['desired_status'] != 'enabled'
            or selected['unit_id'] != card['unit_id'] or selected['space_id'] != context.space_id
            or context.origin_kind not in selected['definition']['origins']):
        raise TrainingError('training_selection_invalid')
    revision = context.training_revision
    if type(revision) is not int or selected['revision'] != revision:
        raise TrainingError('training_revision_changed', 409)
    _check_catalog(selected, catalog)
    validate_training_ancestors(context, selected, catalog, records)
    original = selected
    behavior_edge = None
    completed_source = False
    if is_graph(selected['definition']):
        if not getattr(context, 'training_graph_run_id', None):
            raise TrainingError('behavior_run_required')
        from cloud.agents.common.run_index import FileRunIndex
        pointer = FileRunIndex().active_behavior(card['unit_id'], context.space_id)
        if pointer is None or pointer.get('graph_run_id') != context.training_graph_run_id:
            raise TrainingError('behavior_run_cancelled')
        try:
            behavior_edge = graph_transition(selected, getattr(context, 'training_transition_id', None))
            from cloud.agents.common.training.completion import execution_projection
            selected, completed_source = execution_projection(selected, catalog, context, current,
                                                               context.training_step_index)
        except ValueError as exc:
            raise TrainingError(str(exc)) from exc
    index = getattr(context, 'training_step_index', None)
    if type(index) is not int or not 0 <= index < len(selected['definition']['steps']):
        raise TrainingError('training_step_invalid')
    if behavior_edge is None:
        from cloud.agents.common.training.completion import execution_projection
        selected, _ = execution_projection(selected, catalog, context, current, index)
    if context.response_policy_id is not None or context.response_policy_revision is not None:
        try:
            policy = validate_response_application(
                context, original, catalog, response_policies, records,
                require_fresh=not (navigation_started or context.response_action_started
                                   or getattr(context, 'training_graph_started', False)))
            # Candidate conditions admit the whole chain. They are checked at
            # its first physical step, never imposed on all subsequent steps.
            if not (navigation_started or context.response_action_started or getattr(context, 'training_graph_started', False)):
                from cloud.agents.common.training.policy import evaluate_conditions
                root = validate_training_ancestors(context, original, catalog, records)
                from cloud.agents.common.training.responses.validation import selected_candidate
                candidate = selected_candidate(policy, root['teaching_id'], context.response_entry_node)
                reasons = evaluate_conditions(candidate['conditions'],
                    {'state': current, 'state_fresh': True, 'requester': context.requester}, now=time.time())
                if reasons:
                    raise TrainingError(reasons[0]['code'])
        except ValueError as exc:
            raise TrainingError(getattr(exc, 'code', str(exc))) from exc
    if behavior_edge is not None:
        if behavior_edge['trigger'] is not None:
            try:
                from cloud.agents.common.training.events import validate_trigger_event
                if behavior_edge['trigger']['event_id'] == 'user.request':
                    from cloud.agents.common.training.events import validate_user_request_context
                    occurrence = getattr(context, 'training_graph_event', None)
                    validate_user_request_context(occurrence, context, card['unit_id'])
                    if occurrence.get('requested_transition_id') not in (None, behavior_edge['id']):
                        raise ValueError('user_transition_request_mismatch')
                validate_trigger_event(behavior_edge['trigger'], getattr(context, 'training_graph_event', None),
                    catalog, now=time.time(), require_fresh=not (navigation_started or context.response_action_started))
            except ValueError as exc:
                raise TrainingError(str(exc)) from exc
        if index == 0 and not navigation_started:
            from cloud.agents.common.training.policy import evaluate_conditions
            source = next(node for node in original['definition']['graph']['nodes'] if node['id'] == behavior_edge['source'])
            if (current.get(source['field']) != source['value'] and not completed_source and not (
                    navigation_continuation and source['field'] == 'body_state' and source['value'] == 'standing')):
                raise TrainingError('source_state_unavailable')
            reasons = evaluate_conditions(behavior_edge['conditions'],
                {'state': current, 'state_fresh': True, 'requester': context.requester}, now=time.time())
            if reasons:
                raise TrainingError(reasons[0]['code'])
    overrides = context.training_overrides or {}
    if len(selected['definition']['steps']) > 1 and overrides:
        raise TrainingError('ambiguous_overrides')
    choices = [edge for edge in catalog['transitions']
               if edge['id'] in selected['definition']['steps'][index]['transition_ids']
               and (current.get(edge['state_field']) == edge['src'] or navigation_continuation
                    and edge['state_field'] == 'body_state' and edge['src'] == 'standing')]
    if len(choices) != 1:
        raise TrainingError('source_state_unavailable' if not choices else 'transition_ambiguous')
    prepared = step_parameters(selected, catalog, index, overrides, transition_id=choices[0]['id'])
    if prepared['action'] != action or prepared['params'] != params:
        raise TrainingError('training_parameters_changed')
    return selected, index


def evaluate_execution(card, current, action, params, context, records, completion_history, *,
                       state_fresh=True, response_policies=None):
    """Every device boundary enforces current matching step guards and defaults."""
    result = {'allowed': True, 'params': dict(params), 'reasons': [], 'training_refs': [], 'transition_id': None}
    if action == 'StopMove':
        return result
    catalog = catalog_for(card)
    navigation_continuation = False
    navigation_started = False
    if action == 'NAVIGATE':
        from cloud.go2.navigation.scope import current_navigation_goal, navigation_started as started
        original_goal = current_navigation_goal(context)
        navigation_started = started(context, params)
        navigation_continuation = (current.get('body_state') == 'moving'
                                   and original_goal is not None and original_goal == params)
    records = list(records)
    manual = getattr(context, 'manual_behavior', None)
    if manual and manual.get('transient') and manual.get('unit_id') == card['unit_id']:
        records.append(manual['record'])
    try:
        selected, selected_index = _selected_application(
            records, card, catalog, current, action, params, context, response_policies,
            navigation_continuation=navigation_continuation, navigation_started=navigation_started)
    except (TrainingError, ValueError) as exc:
        return {**result, 'allowed': False, 'reasons': [{'code': getattr(exc, 'code', str(exc))}]}
    if selected is not None:
        records = [selected if row['teaching_id'] == selected['teaching_id'] else row for row in records]
    action_edges = [edge for edge in catalog['transitions'] if edge['action'] == action
                    and all(params.get(key) == value for key, value in edge['selector_params'].items())]
    if selected is not None and action == 'send_message':
        # A robot may have both a life state and a body state at this instant.
        ids = selected['definition']['steps'][selected_index]['transition_ids']
        action_edges = [edge for edge in action_edges if edge['id'] in ids]
    current_edges = [edge for edge in action_edges if current.get(edge['state_field']) == edge['src']
                     or navigation_continuation and edge['state_field'] == 'body_state' and edge['src'] == 'standing']
    if len(current_edges) == 1 and not current_edges[0]['trainable'] and selected is None:
        return result
    candidates = [edge for edge in current_edges if edge['trainable']]
    applicable = []
    action_ids = {edge['id'] for edge in action_edges}
    for record in records:
        definition = record['definition']
        if record['desired_status'] != 'enabled' or context.origin_kind not in definition['origins']:
            continue
        is_selected = selected is not None and selected['teaching_id'] == record['teaching_id']
        if not is_selected:
            continue
        if action_ids.intersection(definition_transition_ids(definition)):
            applicable.append(record)
    if len(candidates) != 1:
        if applicable or selected is not None:
            result['reasons'].append({'code': 'transition_unknown' if not candidates else 'transition_ambiguous'})
        result['allowed'] = not result['reasons']
        return result
    edge = candidates[0]
    result['transition_id'] = edge['id']
    if selected is not None:
        ids = selected['definition']['steps'][selected_index]['transition_ids']
        if edge['id'] not in ids:
            result['reasons'].append({'code': 'training_transition_mismatch'})
    applicable = [record for record in applicable if edge['id'] in definition_transition_ids(record['definition'])]
    if applicable and not state_fresh:
        result['reasons'].append({'code': 'state_unknown'})
    defaults, selected_defaults = {}, {}
    for record in applicable:
        try:
            _check_catalog(record, catalog)
        except TrainingError as exc:
            result['reasons'].append({'code': exc.code})
            continue
        is_selected = selected is not None and selected['teaching_id'] == record['teaching_id']
        known, last = completion_history(record, edge['id']) if record['definition']['cooldown_s'] is not None else (True, None)
        checked = evaluate([dict(record, loaded_revision=record['revision'])],
            {'transition_id': edge['id'], 'origin': context.origin_kind, 'params': {},
             'trigger_ref': context.trigger_ref, 'training_ref': context.training_ref,
             'step_index': selected_index if is_selected else None,
             'trigger_situation_confirmed': context.trigger_situation_confirmed},
            {'state': current, 'state_fresh': state_fresh, 'requester': context.requester,
             'completion_history_known': known, 'last_completed_at': {edge['id']: last}}, now=time.time())
        result['reasons'].extend(checked['reasons'])
        result['training_refs'].extend(checked['teaching_refs'])
        if is_selected:
            selected_defaults.update(checked['params'])
        else:
            for key, value in checked['params'].items():
                if key in defaults and defaults[key] != value:
                    result['reasons'].append({'code': 'default_conflict', 'field': key})
                defaults[key] = value
    result['params'] = {**defaults, **selected_defaults, **params}
    result['allowed'] = not result['reasons']
    return result


def _send_loaded_ack(unit_id, revisions, context, executor_id):
    """Existing internal API is the sole writer, also from orchestrator workers."""
    import os
    import requests
    token = os.getenv('SSM_INTERNAL_SERVICE_TOKEN', '')
    if not token:
        return False
    response = requests.post(
        os.getenv('GO2_API_BASE', 'http://127.0.0.1:8082') + '/api/internal/training/' + unit_id + '/loaded',
        json={'executor_id': executor_id, 'revisions': revisions},
        headers={'X-SSM-Service-Token': token, 'X-SSM-Session-Id': 'training-' + executor_id,
                 'X-SSM-Actor': 'admin', 'X-SSM-Persist': 'true', 'X-SSM-Space-Id': context.space_id,
                 'X-SSM-Origin-Kind': 'user_delegated'}, timeout=2, proxies={'http': None, 'https': None})
    response.raise_for_status()
    return True


def load_runtime(card, context):
    """Validate a load and acknowledge through API, outside all dispatch locks."""
    catalog = catalog_for(card)
    with store.partition_lock(card['unit_id'], space_id=context.space_id) as data:
        revisions = {}
        for record in data['records'].values():
            if record['desired_status'] == 'enabled':
                try:
                    _check_catalog(record, catalog)
                except TrainingError:
                    continue
            revisions[record['teaching_id']] = {'revision': record['revision'], 'capability_hash': record['capability_hash']}
    if revisions:
        try:
            return _send_loaded_ack(card['unit_id'], revisions, context,
                                    'go2' if card.get('agent_type') == 'robot' else 'lamp')
        except Exception:
            # Failed ACKs leave behaviors unloaded. Later observations may
            # retry the load without weakening the execution guards.
            return False
    return True



def _snapshot_execution_reasons(card, record, viewer, catalog):
    """Snapshot eligibility describes the first step, never a dispatch grant."""
    definition = record['definition']
    origin = 'user_delegated' if 'user_delegated' in definition['origins'] else 'agent_autonomous'
    if card.get('agent_type') == 'robot':
        from cloud.go2.connection import go2
        current = go2.state_snapshot()
        connected = current.get('connected') is True
    else:
        import sys
        state = getattr(sys.modules.get('cloud.api.main'), '_esp32_state', None)
        entry = state.actuator_snapshot().get(card['unit_id'], {}) if state else {}
        current = {**(entry.get('state') or {}), 'connected': card.get('online') is True}
        current.setdefault('_received_at', entry.get('_received_at'))
        connected = current['connected']
    if not connected:
        return [{'code': 'device_offline'}]
    if is_graph(definition):
        entry = next(node for node in definition['graph']['nodes'] if node['id'] == definition['graph']['entry'])
        fresh = (current.get('body_telemetry_fresh') is True if entry['field'] == 'body_state' else
                 connected if entry['field'] == 'life_state' else
                 type(current.get('_received_at')) in (int, float) and 0 <= time.time()-current['_received_at'] <= 30)
        if not fresh:
            return [{'code': 'state_unknown'}]
        return [] if current.get(entry['field']) == entry['value'] else [{'code': 'source_state_unavailable'}]
    try:
        prepared = resolve_training_step(record, catalog, 0, current)
    except (TrainingError, ValueError) as exc:
        return [{'code': getattr(exc, 'code', str(exc))}]
    if prepared['skip']:
        return []
    edge = next(edge for edge in catalog['transitions'] if edge['id'] == prepared['transition_id'])
    field = edge['state_field']
    fresh = (connected if field == 'life_state' else
             current.get('body_telemetry_fresh') is True if field == 'body_state' else
             type(current.get('_received_at')) in (int, float) and 0 <= time.time()-current['_received_at'] <= 30)
    if not fresh:
        return [{'code': 'state_unknown'}]
    checked = evaluate([dict(record, loaded_revision=record['revision'])],
        {'transition_id': edge['id'], 'origin': origin, 'params': prepared['params'],
         'training_ref': record['teaching_id'], 'step_index': 0},
        {'state': current, 'state_fresh': fresh, 'requester': None}, now=time.time())
    reasons = checked['reasons']
    if origin == 'agent_autonomous':
        reasons.append({'code': 'autonomy_context_required'})
    return reasons


def clear_training(*, space_id='main', unit_ids=None):
    """API-owned maintenance used for the authorized clean schema cutover."""
    _IDENTIFIER.validate_python(space_id)
    units = store.partition_units(space_id=space_id) if unit_ids is None else list(unit_ids)
    results = []
    for unit_id in units:
        partition = store.clear_partition(unit_id, space_id=space_id)
        result = {'space_id': space_id, 'unit_id': unit_id, 'cursor': partition['cursor']}
        _emit('training.reset', **result)
        results.append(result)
    return results
