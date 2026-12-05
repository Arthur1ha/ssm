"""API-owned policy configuration using the existing teaching partition lock."""
from copy import deepcopy
import time
from uuid import uuid4

from cloud.agents.common.training import service as training, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.events import validate_trigger_event
from cloud.agents.common.training.responses.models import DeletePolicy, ResponsePolicy, SavePolicy
from cloud.agents.common.training.responses.validation import (
    ResponsePolicyError, match_policy, resolve_policy_references, triggers_overlap, validate_policy_definition,
)


def list_policies(unit_id, space_id='main'):
    with store.partition_lock(unit_id, space_id=space_id) as data:
        return [resolve_policy_references(policy, data['records'])
                for policy in data['response_policies'].values()]


def _check_version(current, expected):
    if (current is None and expected != 0) or (current is not None and current['revision'] != expected):
        raise ResponsePolicyError('revision_conflict', 409)
    if current is not None and current['desired_status'] == 'removed':
        raise ResponsePolicyError('response_policy_removed', 409)


def _commit(data, policy, current):
    history = deepcopy(current['history']) if current else []
    if current:
        history.append({key: deepcopy(value) for key, value in current.items() if key != 'history'})
    saved = ResponsePolicy.model_validate({**policy, 'history': history}).model_dump()
    data['response_policies'][saved['policy_id']] = saved
    data['cursor'] += 1
    return deepcopy(saved)


def _publish(policy, cursor):
    # Existing device-scoped SSE subscriptions already consume training.updated.
    training._emit('training.updated', unit_id=policy['unit_id'], space_id=policy['space_id'],
                   policy_id=policy['policy_id'], revision=policy['revision'], cursor=cursor)


def save(request, session):
    training._session(session, admin=True)
    args = SavePolicy.model_validate(request).model_dump()
    card = training._target(args['unit_id'], session['space_id'])
    catalog = catalog_for(card)
    if args['capability_hash'] != catalog['hash']:
        raise ResponsePolicyError('capability_changed', 409)
    policy_id = args['policy_id'] or 'rsp_' + uuid4().hex
    with store.partition_lock(args['unit_id'], space_id=session['space_id'], write=True) as data:
        current = data['response_policies'].get(policy_id)
        _check_version(current, args['expected_revision'])
        if current is None and len(data['response_policies']) >= 500:
            raise ResponsePolicyError('response_policy_limit', 409)
        definition = resolve_policy_references({**args, 'space_id': session['space_id']},
                                              data['records'])['definition']
        if args['desired_status'] == 'enabled':
            definition = validate_policy_definition(definition, data['records'], catalog)
            if definition['trigger']['event_id'] == 'system.timer':
                from cloud.agents.common.training.timers import timer_due
                due = timer_due({'definition': definition, 'updated_at': time.time()})
                if definition['trigger']['where']['kind'] == 'once' and due is None:
                    raise ResponsePolicyError('timer_time_must_be_future')
            found = [row['policy_id'] for row in data['response_policies'].values()
                     if row['policy_id'] != policy_id and row['desired_status'] == 'enabled'
                     and triggers_overlap(row['definition']['trigger'], definition['trigger'])]
            if found:
                raise ResponsePolicyError('response_policy_conflict', 409, details=found)
        now = time.time()
        saved = _commit(data, {
            'policy_id': policy_id, 'unit_id': args['unit_id'], 'space_id': session['space_id'],
            'revision': args['expected_revision'] + 1, 'name': args['name'], 'definition': definition,
            'desired_status': args['desired_status'], 'capability_hash': catalog['hash'],
            'created_at': current['created_at'] if current else now, 'updated_at': now,
        }, current)
        cursor = data['cursor']
    _publish(saved, cursor)
    return {'policy': saved, 'saved': True, 'cursor': cursor}


def remove(policy_id, request, session):
    training._session(session, admin=True)
    args = DeletePolicy.model_validate(request).model_dump()
    catalog = catalog_for(training._target(args['unit_id'], session['space_id']))
    if args['capability_hash'] != catalog['hash']:
        raise ResponsePolicyError('capability_changed', 409)
    with store.partition_lock(args['unit_id'], space_id=session['space_id'], write=True) as data:
        current = data['response_policies'].get(policy_id)
        if current is None:
            raise ResponsePolicyError('response_policy_not_found', 404)
        _check_version(current, args['expected_revision'])
        saved = _commit(data, {**current, 'revision': current['revision'] + 1,
                              'desired_status': 'removed', 'updated_at': time.time()}, current)
        cursor = data['cursor']
    _publish(saved, cursor)
    return {'policy': saved, 'saved': True, 'cursor': cursor}


def snapshot(unit_id, session):
    training._session(session)
    catalog = catalog_for(training._target(unit_id, session['space_id']))
    with store.partition_lock(unit_id, space_id=session['space_id']) as data:
        policies = []
        for current in data['response_policies'].values():
            if current['desired_status'] == 'removed':
                continue
            current = resolve_policy_references(current, data['records'])
            reasons = []
            try:
                if current['capability_hash'] != catalog['hash']:
                    raise ResponsePolicyError('capability_changed', 409)
                current['definition'] = validate_policy_definition(current['definition'], data['records'], catalog)
            except (ResponsePolicyError, ValueError) as exc:
                reasons.append({'code': getattr(exc, 'code', 'invalid_response_policy'),
                                'details': getattr(exc, 'details', str(exc))})
            policies.append({**deepcopy(current), 'valid': not reasons, 'validation_reasons': reasons})
        return {'unit_id': unit_id, 'space_id': session['space_id'], 'catalog': catalog,
                'policies': policies, 'cursor': data['cursor']}


def validate_admission(policy_id, policy_revision, teaching_id, teaching_revision,
                       event, catalog, policies, records, *, now, require_fresh=True):
    """Pure execution-boundary check against the caller's locked partition.

    The source occurrence is checked when admitted; subsequent steps retain
    provenance without requiring that original observation to remain current.
    No lock, filesystem read, model invocation or device call occurs here.
    """
    indexed_policies = policies if isinstance(policies, dict) else {p['policy_id']: p for p in policies}
    indexed_records = records if isinstance(records, dict) else {r['teaching_id']: r for r in records}
    policy = indexed_policies.get(policy_id)
    if (policy is None or policy['desired_status'] != 'enabled'
            or policy['unit_id'] != catalog['unit_id']):
        raise ResponsePolicyError('response_policy_unavailable', 409)
    if policy['revision'] != policy_revision:
        raise ResponsePolicyError('response_policy_revision_changed', 409)
    if policy['capability_hash'] != catalog['hash']:
        raise ResponsePolicyError('capability_changed', 409)
    candidate = next((row for row in policy['definition']['candidates']
                      if row['teaching_id'] == teaching_id), None)
    if candidate is None:
        raise ResponsePolicyError('response_candidate_not_selected', 409)
    record = indexed_records.get(teaching_id)
    if not record or record['space_id'] != policy['space_id']:
        raise ResponsePolicyError('candidate_unavailable', 409)
    # Future occurrences follow the latest behavior. This occurrence retains
    # its selected version, so an edit cannot resume or replay an old action.
    if record['revision'] != teaching_revision:
        raise ResponsePolicyError('candidate_revision_changed', 409, details=teaching_id)
    # Changes to unrelated candidates do not invalidate a behavior already
    # admitted. Every field of the selected reference is still checked.
    definition = {**policy['definition'], 'mode': 'agent', 'candidates': [candidate]}
    validate_policy_definition(definition, indexed_records, catalog)
    trigger = policy['definition']['trigger']
    try:
        validate_trigger_event(trigger, event, catalog, now=now, require_fresh=require_fresh,
                               record=policy if trigger['event_id'] == 'system.timer' else None)
    except ValueError as exc:
        raise ResponsePolicyError(str(exc), 409) from exc
    return resolve_policy_references(policy, indexed_records)


revalidate_admission = validate_admission
