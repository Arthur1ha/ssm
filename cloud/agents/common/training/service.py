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
    Identifier, LoadedRequest, ParameterEdit, Proposal, ProposalRequest, Record,
)
from cloud.agents.common.training.policy import (
    conflicts, validate_definition, definition_transition_ids, step_parameters, evaluate,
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


def _check_conflicts(record, data):
    if record['desired_status'] != 'enabled':
        return
    found = conflicts(record['definition'], [r for key, r in data['records'].items()
                                           if key != record['teaching_id']])
    if found:
        raise TrainingError('training_conflict', 409, details=found)


def _commit(data, record, expected_revision, proposal_id):
    trigger = record.get('definition', {}).get('trigger') or {}
    if record.get('desired_status') == 'enabled' and trigger.get('event_id') == 'system.timer':
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from cloud.agents.common.training.timers import normalize_timer
        rule = normalize_timer(trigger['where'])
        if rule['kind'] == 'once' and datetime.fromisoformat(rule['at']).replace(tzinfo=ZoneInfo(rule['timezone'])).timestamp() <= _now():
            raise TrainingError('timer_time_must_be_future')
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
    scope = '仅此事件触发的行为' if definition['trigger'] else '、'.join(
        {'user_delegated': '用户委托请求', 'agent_autonomous': '自主请求'}[origin]
        for origin in definition['origins'])
    if definition.get('emotion') is not None:
        labels = {'neutral': '平常', 'happy': '开心', 'curious': '好奇', 'confused': '困惑',
                  'surprised': '惊讶', 'angry': '生气', 'sad': '难过', 'relaxed': '放松'}
        scope = '表达' + labels[definition['emotion']] + '时 · ' + scope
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


def _preview(proposal, data, catalog):
    record = deepcopy(proposal['record'])
    reasons = []
    current = data['records'].get(record['teaching_id'])
    confirmed = proposal['proposal_id'] in data['confirmed_proposals']
    cancelled = proposal.get('cancelled_at') is not None
    superseded = bool(proposal.get('superseded_by'))
    expired = proposal['expires_at'] <= _now() and not confirmed
    if not confirmed:
        for inactive, code in ((cancelled, 'proposal_cancelled'), (superseded, 'proposal_superseded'), (expired, 'proposal_expired')):
            if inactive:
                reasons.append({'code': code})
        if not capability_matches(record, catalog):
            reasons.append({'code': 'capability_changed'})
        if (current['revision'] if current else 0) != proposal['request']['expected_revision']:
            reasons.append({'code': 'revision_conflict'})
    before = deepcopy(current)
    # Preview retains the exact base version even after this proposal commits.
    if current and current['revision'] > proposal['request']['expected_revision']:
        base = proposal['request']['expected_revision']
        before = deepcopy(current['history'][base - 1]) if base else None
    previous = data['proposals'].get(proposal['request'].get('supersedes_proposal_id'))
    if previous:
        before = deepcopy(previous['record'])
    if before:
        before.update(_explain(before, catalog))
    return {'proposal_id': proposal['proposal_id'], 'operation': proposal['request']['operation'],
            'source_kind': proposal.get('source_kind', 'conversation'),
            'unit_id': record['unit_id'], 'teaching_id': record['teaching_id'],
            'expected_revision': proposal['request']['expected_revision'],
            'capability_hash': record['capability_hash'], 'expires_at': proposal['expires_at'],
            'before': before, 'after': record, 'confirmation_allowed': not reasons,
            'beforeSummaryText': before['name'] if before else None,
            'afterSummaryText': record['name'],
            'source_text': record['source_text'], 'source_run_id': proposal.get('source_run_id'),
            'created_at': proposal['created_at'],
            'reasons': reasons, 'confirmed': confirmed, 'cancelled': cancelled,
            'superseded': superseded, 'superseded_by': proposal.get('superseded_by'), 'expired': expired,
            **_explain(record, catalog)}


def propose(request: dict, session: dict, *, source_kind='conversation', proposal_id=None) -> dict:
    _session(session, admin=True)
    parsed = ProposalRequest.model_validate(request)
    req = parsed.model_dump()
    source = session.get('training_source')
    if not isinstance(source, UserText) or source.session_id != session['session_id'] or not isinstance(source.text, str) or not source.text.strip() or len(source.text) > 4000:
        raise TrainingError('trusted_user_text_required')
    card = _target(req['unit_id'], session['space_id'])
    catalog = catalog_for(card)
    if req['capability_hash'] != catalog['hash']:
        raise TrainingError('capability_changed', 409)
    if (req['operation'] != 'remove' and req.get('definition') is not None
            and (req['definition'].get('trigger') or {}).get('event_id') == 'system.timer'):
        try:
            req['definition'] = validate_definition(req['definition'], catalog)
        except ValueError as exc:
            raise TrainingError('invalid_definition', details=str(exc)) from exc
    if req['layout'] is not None:
        from cloud.agents.common.training.board import validate_layout
        req['layout'] = validate_layout(req['layout'], card)
    now = _now()
    with store.partition_lock(req['unit_id'], space_id=session['space_id'], write=True) as data:
        if proposal_id in data['proposals']:
            existing = _proposal(data, proposal_id, session, active=False)
            if existing['request'] != req:
                raise TrainingError('save_request_changed', 409)
            return _preview(existing, data, catalog)
        previous = None
        if req['supersedes_proposal_id']:
            previous = _proposal(data, req['supersedes_proposal_id'], session)
            if req['supersedes_proposal_id'] in data['confirmed_proposals']:
                raise TrainingError('proposal_already_confirmed', 409)
            old = previous['request']
            if (req['teaching_id'], req['expected_revision']) != (old['teaching_id'], old['expected_revision']):
                raise TrainingError('proposal_base_mismatch', 409)
        current = data['records'].get(req['teaching_id'])
        if req['operation'] != 'create':
            if current is None:
                raise TrainingError('teaching_not_found', 404)
            if current['revision'] != req['expected_revision']:
                raise TrainingError('revision_conflict', 409)
            if current['desired_status'] == 'removed':
                raise TrainingError('teaching_removed', 409)
            if is_graph(req.get('definition')) and any(
                    current['teaching_id'] == parent or any(member['teaching_id'] == current['teaching_id'] for member in members)
                    for parent, members in data['board_groups'].items()):
                raise TrainingError('legacy_board_requires_new_behavior', 409)
            record = deepcopy(current)
            record.update(name=req['name'] or current['name'], source_text=source.text,
                          capability_hash=catalog['hash'], loaded_revision=None)
            if req['operation'] == 'remove':
                record['desired_status'] = 'removed'
            else:
                record['definition'] = req['definition']
                record['effect_text'] = req['effect_text']
                if 'layout' in parsed.model_fields_set:
                    record['layout'] = req['layout']
                elif previous:
                    record['layout'] = deepcopy(previous['record'].get('layout'))
        else:
            record = {'schema_version': 2, 'teaching_id': previous['record']['teaching_id'] if previous else 'trn_' + uuid4().hex,
                      'unit_id': req['unit_id'], 'space_id': session['space_id'], 'name': req['name'],
                      'effect_text': req['effect_text'],
                      'source_text': source.text, 'revision': 1, 'definition': req['definition'],
                      'layout': req['layout'] if 'layout' in parsed.model_fields_set or not previous
                                else deepcopy(previous['record'].get('layout')),
                      'desired_status': 'enabled', 'capability_hash': catalog['hash'],
                      'loaded_revision': None, 'history': [], 'created_at': now, 'updated_at': now}
        if req['operation'] != 'remove':
            _check_catalog(record, catalog)
        _check_conflicts(record, data)
        proposal = Proposal.model_validate({'proposal_id': proposal_id or 'prp_' + uuid4().hex,
            'source_kind': source_kind,
            'session_id': session['session_id'], 'source_run_id': source.run_id, 'request': req, 'record': record,
            'created_at': now, 'expires_at': now + 1800}).model_dump()
        # Expired drafts cannot execute, but retain them for a meaningful 410.
        # Bounded draft capacity refuses growth rather than silently evicting.
        pending = [p for key, p in data['proposals'].items()
                   if key not in data['confirmed_proposals'] and p['expires_at'] > now
                   and not p.get('cancelled_at') and not p.get('superseded_by')]
        if len(pending) >= 500:
            raise TrainingError('pending_proposal_limit')
        # Keep expired IDs as tombstones via the proposal itself, bounded by
        # a total cap. A maintenance/retention policy is intentionally deferred.
        if len(data['proposals']) >= 51000:
            raise TrainingError('proposal_storage_limit')
        data['proposals'][proposal['proposal_id']] = proposal
        if previous:
            previous['superseded_by'] = proposal['proposal_id']
        preview = _preview(proposal, data, catalog)
    if source_kind != 'visual_save':
        _emit('training.proposed', space_id=session['space_id'], unit_id=req['unit_id'],
              proposal_id=proposal['proposal_id'], session_id=session['session_id'])
    return preview


def _find_proposal(proposal_id, session):
    _IDENTIFIER.validate_python(proposal_id)
    for unit_id in _targets(session['space_id']):
        with store.partition_lock(unit_id, space_id=session['space_id']) as data:
            p = data['proposals'].get(proposal_id)
            if p and p['session_id'] == session['session_id']:
                return unit_id
    raise TrainingError('proposal_not_found', 404)


def _proposal(data, proposal_id, session, *, active=True):
    p = data['proposals'].get(proposal_id)
    if p is None or p['session_id'] != session['session_id']:
        raise TrainingError('proposal_not_found', 404)
    if active and proposal_id not in data['confirmed_proposals']:
        if p.get('cancelled_at') is not None:
            raise TrainingError('proposal_cancelled', 409)
        if p.get('superseded_by'):
            raise TrainingError('proposal_superseded', 409)
        if p['expires_at'] <= _now():
            raise TrainingError('proposal_expired', 410)
    return p


def get_proposal(proposal_id: str, session: dict) -> dict:
    _session(session, admin=True)
    unit_id = _find_proposal(proposal_id, session)
    with store.partition_lock(unit_id, space_id=session['space_id']) as data:
        return _preview(_proposal(data, proposal_id, session, active=False), data, catalog_for(_target(unit_id, session['space_id'])))


def list_proposals(session: dict, *, unit_id: str | None = None) -> dict:
    """Restore conversation cards, including drafts that can no longer commit."""
    _session(session, admin=True)
    cards = {unit_id: _target(unit_id, session['space_id'])} if unit_id else _targets(session['space_id'])
    previews = []
    for uid, card in cards.items():
        catalog = catalog_for(card)
        with store.partition_lock(uid, space_id=session['space_id']) as data:
            previews.extend(_preview(p, data, catalog) for p in data['proposals'].values()
                            if p['session_id'] == session['session_id'] and p.get('source_kind') not in {'parameter_edit', 'visual_save'})
    return {'proposals': sorted(previews, key=lambda p: (p['created_at'], p['proposal_id']))}


def cancel(proposal_id: str, session: dict) -> dict:
    _session(session, admin=True)
    unit_id = _find_proposal(proposal_id, session)
    with store.partition_lock(unit_id, space_id=session['space_id'], write=True) as data:
        proposal = _proposal(data, proposal_id, session, active=False)
        if proposal_id in data['confirmed_proposals']:
            raise TrainingError('proposal_already_confirmed', 409)
        if proposal.get('cancelled_at') is None:
            proposal['cancelled_at'] = _now()
        preview = _preview(proposal, data, catalog_for(_target(unit_id, session['space_id'])))
    _emit('training.updated', space_id=session['space_id'], unit_id=unit_id,
          proposal_id=proposal_id, session_id=session['session_id'])
    return preview


def confirm(proposal_id: str, expected_revision: int, session: dict, *, capability_hash: str | None = None) -> dict:
    _session(session, admin=True)
    unit_id = _find_proposal(proposal_id, session)
    with store.partition_lock(unit_id, space_id=session['space_id'], write=True) as data:
        proposal = _proposal(data, proposal_id, session)
        if type(expected_revision) is not int or expected_revision != proposal['request']['expected_revision']:
            raise TrainingError('revision_conflict', 409)
        record = proposal['record']
        if capability_hash is not None and capability_hash != record['capability_hash']:
            raise TrainingError('capability_changed', 409)
        # Authorization above still applies to retries. Return the original
        # committed result before rechecking changing capabilities or revision.
        if proposal_id in data['confirmed_proposals']:
            return deepcopy(data['confirmed_proposals'][proposal_id])
        catalog = catalog_for(_target(unit_id, session['space_id']))
        if not capability_matches(record, catalog):
            raise TrainingError('capability_changed', 409)
        if proposal['request']['operation'] != 'remove':
            _check_catalog(record, catalog)
        _check_conflicts(record, data)
        result = _commit(data, record, expected_revision, proposal_id)
        cursor = data['cursor']
    _emit('training.updated', space_id=session['space_id'], unit_id=unit_id,
          teaching_id=result['teaching_id'], revision=result['revision'], cursor=cursor)
    return result


def _find_record(teaching_id, session):
    _IDENTIFIER.validate_python(teaching_id)
    for unit_id in _targets(session['space_id']):
        with store.partition_lock(unit_id, space_id=session['space_id']) as data:
            if teaching_id in data['records']:
                return unit_id
    raise TrainingError('teaching_not_found', 404)


def update_parameters(teaching_id: str, request: dict, session: dict) -> dict:
    """Confirm an explicit form edit through the existing proposal/version boundary.

    Action selection, guards and execution order are server-owned copies of the
    saved definition. Visual target edits use the server's observation mapping;
    the browser cannot select an event ID or dispatch a device action.
    """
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

    if 'event_target' in patch:
        # A visible target is an editable semantic parameter. Identity evidence
        # must retain its dedicated positive observation; an object detector can
        # never establish that a person is the owner or a stranger.
        visual_targets = {
            '主人': ('vision.owner_recognized', 'recognized'),
            '陌生人': ('vision.stranger_recognized', 'recognized'),
            '人': ('vision.person_presence', 'detected'),
        }
        positive_fields = {event_id: field for event_id, field in visual_targets.values()}
        positive_fields['vision.target_presence'] = 'detected'
        trigger = definition.get('trigger') or {}
        event_id = trigger.get('event_id')
        positive = positive_fields.get(event_id)
        allowed_fields = {'target', 'detected'} if event_id == 'vision.target_presence' else {positive}
        if (not positive or trigger.get('where', {}).get(positive) is not True
                or set(trigger.get('where', {})) != allowed_fields):
            raise TrainingError('parameter_not_editable')
        target = patch['event_target']
        if target in visual_targets:
            next_event, field = visual_targets[target]
            where = {field: True}
        else:
            next_event = 'vision.target_presence'
            where = {'target': target, 'detected': True}
        definition['trigger'] = {'event_id': next_event, 'where': where}

    def replace_existing(target, values):
        if not set(values) <= set(target):
            raise TrainingError('parameter_not_editable')
        for key, value in values.items():
            if type(value) not in (bool, str, int, float) or type(target[key]) not in (bool, str, int, float):
                raise TrainingError('parameter_not_editable')
            target[key] = value

    event_params = patch.get('event_params', {})
    if event_params:
        if not definition.get('trigger'):
            raise TrainingError('parameter_not_editable')
        event = next((item for item in catalog['events'] if item['id'] == definition['trigger']['event_id']), {})
        properties = event.get('params_schema', {}).get('properties', {})
        if any(properties.get(key, {}).get('readOnly') or 'const' in properties.get(key, {}) for key in event_params):
            raise TrainingError('parameter_not_editable')
        replace_existing(definition['trigger']['where'], event_params)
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
    for key in ('emotion', 'cooldown_s'):
        if key in patch:
            # Clearing an existing interval is an explicit parameter edit,
            # not a new rule or an inferred default. Emotion remains required
            # for an existing emotion mapping.
            if definition.get(key) is None or (patch[key] is None and key != 'cooldown_s'):
                raise TrainingError('parameter_not_editable')
            definition[key] = patch[key]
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
    trigger = definition.get('trigger')
    if trigger:
        event = next(item for item in catalog['events'] if item['id'] == trigger['event_id'])
        cause = (event.get('name') or event['id']) + '（' + '，'.join(
            f'{key}={value}' for key, value in trigger['where'].items()) + '）'
    elif definition.get('emotion') is not None:
        cause = '表达情绪（' + definition['emotion'] + '）'
    else:
        cause = definition.get('situation') or '按原规则'
    summary = (cause + ' → ' + '，然后'.join(actions))[:1200]
    trusted = {**session, 'training_source': UserText(session['session_id'], '调整规则参数：' + summary)}
    preview = propose({'unit_id': unit_id, 'operation': 'update', 'teaching_id': teaching_id,
        'expected_revision': patch['expected_revision'], 'capability_hash': patch['capability_hash'],
        'definition': definition, 'name': summary[:120], 'effect_text': summary}, trusted,
        source_kind='parameter_edit')
    saved = confirm(preview['proposal_id'], patch['expected_revision'], session,
                    capability_hash=patch['capability_hash'])
    return {**saved, **_explain(saved, catalog)}


def remove_record(teaching_id: str, expected_revision: int, capability_hash: str, session: dict) -> dict:
    """Commit an explicit management deletion without a conversation proposal."""
    _session(session, admin=True)
    unit_id = _find_record(teaching_id, session)
    from cloud.agents.common.training.board import remove_group
    grouped = remove_group(unit_id, teaching_id, expected_revision, session, capability_hash)
    if grouped is not None:
        return grouped
    trusted = {**session, 'training_source': UserText(session['session_id'], '删除自定义事件')}
    preview = propose({'unit_id': unit_id, 'operation': 'remove', 'teaching_id': teaching_id,
        'expected_revision': expected_revision, 'capability_hash': capability_hash}, trusted,
        source_kind='parameter_edit')
    return confirm(preview['proposal_id'], expected_revision, session, capability_hash=capability_hash)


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
            reasons = []
            if record['desired_status'] != 'enabled':
                reasons.append({'code': record['desired_status']})
            if not capability_matches(record, catalog):
                reasons.append({'code': 'capability_changed'})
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
        from cloud.agents.common.training.board import project_group
        parents = {member['teaching_id']: key for key, members in data['board_groups'].items()
                   for member in members if member['teaching_id'] != key}
        projected = [{**row, 'board_parent_id': parents[row['teaching_id']]}
                     if row['teaching_id'] in parents else project_group(row, data) for row in projected]
        return {'unit_id': unit_id, 'space_id': viewer['space_id'], 'catalog': catalog,
                'cursor': data['cursor'], 'records': projected,
                'proposals': [_preview(p, data, catalog) for p in data['proposals'].values()
                              if viewer['actor'] == 'admin' and p['session_id'] == viewer['session_id']
                              and p.get('source_kind') not in {'parameter_edit', 'visual_save'}
                              and p['proposal_id'] not in data['confirmed_proposals']
                              and p.get('cancelled_at') is None and not p.get('superseded_by')
                              and p['expires_at'] > _now()]}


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
    elif field in {'life_state', 'activity_state'}:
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


def validate_response_application(context, record, catalog, policies, records, *, require_fresh=True):
    """Validate a server-selected policy against the caller's locked partition."""
    if context.response_policy_id is None and context.response_policy_revision is None:
        return None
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
        catalog, policies, records, now=time.time(), require_fresh=require_fresh)


def _selected_application(records, card, catalog, current, action, params, context,
                          response_policies=None):
    reference = context.training_ref or context.trigger_ref
    if reference is None:
        if (context.training_revision is not None or context.trigger_revision is not None
                or context.response_policy_id is not None or context.response_policy_revision is not None):
            raise TrainingError('training_selection_invalid')
        return None, None
    selected = next((row for row in records if row['teaching_id'] == reference), None)
    if (selected is None or selected['desired_status'] != 'enabled'
            or selected['unit_id'] != card['unit_id'] or selected['space_id'] != context.space_id
            or context.origin_kind not in selected['definition']['origins']
            or (context.training_ref and context.trigger_ref and context.training_ref != context.trigger_ref)):
        raise TrainingError('training_selection_invalid')
    revision = context.training_revision if context.training_ref else context.trigger_revision
    if type(revision) is not int or selected['revision'] != revision:
        raise TrainingError('training_revision_changed', 409)
    _check_catalog(selected, catalog)
    original = selected
    behavior_edge = None
    if is_graph(selected['definition']):
        if not getattr(context, 'training_graph_run_id', None):
            raise TrainingError('behavior_run_required')
        from cloud.agents.common.run_index import FileRunIndex
        pointer = FileRunIndex().active_behavior(card['unit_id'], context.space_id)
        if pointer is None or pointer.get('graph_run_id') != context.training_graph_run_id:
            raise TrainingError('behavior_run_cancelled')
        try:
            behavior_edge = graph_transition(selected, getattr(context, 'training_transition_id', None))
            selected = project_transition(selected, behavior_edge['id'])
        except ValueError as exc:
            raise TrainingError(str(exc)) from exc
    index = (getattr(context, 'training_step_index', None) if context.training_ref
             else getattr(context, 'trigger_step_index', None))
    if type(index) is not int or not 0 <= index < len(selected['definition']['steps']):
        raise TrainingError('training_step_invalid')
    if context.response_policy_id is not None or context.response_policy_revision is not None:
        try:
            policy = validate_response_application(
                context, original, catalog, response_policies, records,
                require_fresh=not (context.response_action_started or getattr(context, 'training_graph_started', False)))
            # Candidate conditions admit the whole chain. They are checked at
            # its first physical step, never imposed on all subsequent steps.
            if not (context.response_action_started or getattr(context, 'training_graph_started', False)):
                from cloud.agents.common.training.policy import evaluate_conditions
                candidate = next(row for row in policy['definition']['candidates']
                                 if row['teaching_id'] == reference)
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
                validate_trigger_event(behavior_edge['trigger'], getattr(context, 'training_graph_event', None),
                    catalog, now=time.time(), require_fresh=not context.response_action_started)
            except ValueError as exc:
                raise TrainingError(str(exc)) from exc
        if index == 0:
            from cloud.agents.common.training.policy import evaluate_conditions
            source = next(node for node in original['definition']['graph']['nodes'] if node['id'] == behavior_edge['source'])
            if current.get(source['field']) != source['value']:
                raise TrainingError('source_state_unavailable')
            reasons = evaluate_conditions(behavior_edge['conditions'],
                {'state': current, 'state_fresh': True, 'requester': context.requester}, now=time.time())
            if reasons:
                raise TrainingError(reasons[0]['code'])
    if selected['definition']['trigger']:
        if (context.trigger_ref != reference or context.origin_kind != 'agent_autonomous'
                or context.trigger_revision != selected['revision']
                or getattr(context, 'trigger_step_index', None) != index
                or (context.trigger_observation_id is not None and
                    context.trigger_observation_id != selected['definition']['trigger']['event_id'])):
            raise TrainingError('trigger_authorization_invalid')
        from cloud.agents.common.training.events import SHARED_EVENT_IDS, validate_trigger_event
        if selected['definition']['trigger']['event_id'] in SHARED_EVENT_IDS:
            try:
                validate_trigger_event(selected['definition']['trigger'], context.trigger_event, catalog,
                    now=time.time(), require_fresh=not context.trigger_event_admitted, record=selected)
            except ValueError as exc:
                raise TrainingError(str(exc)) from exc
    elif context.trigger_ref:
        raise TrainingError('trigger_authorization_invalid')
    overrides = context.training_overrides or {}
    if len(selected['definition']['steps']) > 1 and overrides:
        raise TrainingError('ambiguous_overrides')
    choices = [edge for edge in catalog['transitions']
               if edge['id'] in selected['definition']['steps'][index]['transition_ids']
               and current.get(edge['state_field']) == edge['src']]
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
    records = list(records)
    manual = getattr(context, 'manual_behavior', None)
    if manual and manual.get('transient') and manual.get('unit_id') == card['unit_id']:
        records.append(manual['record'])
    try:
        selected, selected_index = _selected_application(
            records, card, catalog, current, action, params, context, response_policies)
    except (TrainingError, ValueError) as exc:
        return {**result, 'allowed': False, 'reasons': [{'code': getattr(exc, 'code', str(exc))}]}
    if selected is not None:
        records = [selected if row['teaching_id'] == selected['teaching_id'] else row for row in records]
    action_edges = [edge for edge in catalog['transitions'] if edge['action'] == action
                    and all(params.get(key) == value for key, value in edge['selector_params'].items())]
    current_edges = [edge for edge in action_edges if current.get(edge['state_field']) == edge['src']]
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
        if definition.get('reusable') and not is_selected:
            continue
        if definition['trigger'] and context.trigger_ref != record['teaching_id']:
            continue
        if (definition.get('situation') or definition.get('emotion') is not None) and not is_selected:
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
        if context.trigger_ref and edge['id'] != context.trigger_transition_id:
            result['reasons'].append({'code': 'trigger_authorization_invalid'})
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
            # Failed ACKs leave event rules unloaded. Later observations may
            # retry the load without weakening the execution guards.
            return False
    return True



def _snapshot_execution_reasons(card, record, viewer, catalog):
    """Snapshot eligibility describes the first step, never a dispatch grant."""
    from cloud.agents.common.effects import FileEffectLedger
    definition = record['definition']
    origin = 'user_delegated' if 'user_delegated' in definition['origins'] else 'agent_autonomous'
    if card.get('agent_type') == 'robot':
        from cloud.go2.connection import go2
        current = go2.state_snapshot()
        connected = current.get('connected') is True
        ledger = FileEffectLedger()
        def history(edge_id):
            return ledger.completion_history(unit_id=card['unit_id'], transition_id=edge_id,
                teaching_id=record['teaching_id'], since=teaching_baseline(record),
                origin_kind=origin, trigger_ref=record['teaching_id'] if definition['trigger'] else None)
    else:
        import sys
        state = getattr(sys.modules.get('cloud.api.main'), '_esp32_state', None)
        entry = state.actuator_snapshot().get(card['unit_id'], {}) if state else {}
        current = {**(entry.get('state') or {}), 'connected': card.get('online') is True}
        current.setdefault('_received_at', entry.get('_received_at'))
        connected = current['connected']
        from cloud.esp32.physical_tasks import completion_history
        def history(edge_id):
            return completion_history(unit_id=card['unit_id'], transition_id=edge_id,
                teaching_id=record['teaching_id'], since=teaching_baseline(record),
                origin_kind=origin, trigger_ref=record['teaching_id'] if definition['trigger'] else None)
    if not connected:
        return [{'code': 'device_offline'}]
    if is_graph(definition):
        entry = next(node for node in definition['graph']['nodes'] if node['id'] == definition['graph']['entry'])
        fresh = (current.get('body_telemetry_fresh') is True if entry['field'] == 'body_state' else
                 connected if entry['field'] in {'activity_state', 'life_state'} else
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
    fresh = (connected if field in {'activity_state', 'life_state'} else
             current.get('body_telemetry_fresh') is True if field == 'body_state' else
             type(current.get('_received_at')) in (int, float) and 0 <= time.time()-current['_received_at'] <= 30)
    if not fresh:
        return [{'code': 'state_unknown'}]
    known, last = history(edge['id']) if definition['cooldown_s'] is not None else (True, None)
    checked = evaluate([dict(record, loaded_revision=record['revision'])],
        {'transition_id': edge['id'], 'origin': origin, 'params': prepared['params'],
         'trigger_ref': record['teaching_id'] if definition['trigger'] else None,
         'training_ref': record['teaching_id'], 'step_index': 0},
        {'state': current, 'state_fresh': fresh, 'requester': None,
         'completion_history_known': known, 'last_completed_at': {edge['id']: last}}, now=time.time())
    reasons = checked['reasons']
    if definition['trigger']:
        reasons.append({'code': 'fresh_trigger_required'})
    elif origin == 'agent_autonomous':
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
