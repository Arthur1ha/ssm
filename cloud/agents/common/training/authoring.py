"""One authenticated proposal and atomic confirmation for behaviors and policies.

This is configuration authoring, not another agent or execution runtime. A
proposal reserves identities only; confirmation validates the entire change
against one locked partition before publishing any configuration.
"""
from copy import deepcopy
from uuid import uuid4

from cloud.agents.common.training import store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import (
    CALLABLE_BEHAVIOR_ORIGINS, Definition, Record, TeachingProposalRequest,
)
from cloud.agents.common.training.responses import service as responses
from cloud.agents.common.training.responses.models import ResponsePolicy
from cloud.agents.common.training.responses.validation import (
    ResponsePolicyError, resolve_policy_references, triggers_overlap, validate_policy_definition,
)


def _training():
    from cloud.agents.common.training import service
    return service


def behavior_definition(value, catalog):
    """Derive internal execution properties from a pure authored definition."""
    from cloud.agents.common.training.models import AuthorBehaviorDefinition
    authored = AuthorBehaviorDefinition.model_validate(value).model_dump()
    definition = Definition.model_validate({**authored, 'reusable': True,
        'origins': list(CALLABLE_BEHAVIOR_ORIGINS)}).model_dump()
    from cloud.agents.common.training.policy import validate_definition
    try:
        return validate_definition(definition, catalog)
    except ValueError as exc:
        raise _training().TrainingError('invalid_definition', details=str(exc)) from exc


def authored_definition(value):
    return {key: deepcopy(value[key]) for key in ('steps', 'graph', 'origins') if key in value}


def _check_version(current, expected, *, removed_code):
    training = _training()
    if (current['revision'] if current else 0) != expected:
        raise training.TrainingError('revision_conflict', 409)
    if current and current['desired_status'] == 'removed':
        raise training.TrainingError(removed_code, 409)


def _next_record(current, edit, unit_id, space_id, capability_hash, source, now, identity):
    training = _training()
    _check_version(current, edit['expected_revision'], removed_code='teaching_removed')
    if edit['operation'] != 'create' and current is None:
        raise training.TrainingError('teaching_not_found', 404)
    if current and (current['unit_id'], current['space_id']) != (unit_id, space_id):
        raise training.TrainingError('training_target_mismatch')
    history = deepcopy(current['history']) if current else []
    if current:
        history.append({key: deepcopy(value) for key, value in current.items() if key != 'history'})
    record = deepcopy(current) if current else {
        'schema_version': 2, 'teaching_id': identity, 'unit_id': unit_id, 'space_id': space_id,
        'created_at': now, 'desired_status': 'enabled',
    }
    record.update(revision=edit['expected_revision'] + 1, history=history, updated_at=now,
                  loaded_revision=None, capability_hash=capability_hash, source_text=source)
    if edit['operation'] == 'remove':
        record['desired_status'] = 'removed'
    else:
        record.update(name=edit['name'], effect_text=edit['effect_text'],
                      definition=deepcopy(edit['definition']),
                      layout=deepcopy(edit['layout'] if edit['layout'] is not None else
                                      current.get('layout') if current else None))
    return record


def _next_policy(current, edit, unit_id, space_id, capability_hash, now, identity):
    training = _training()
    _check_version(current, edit['expected_revision'], removed_code='response_policy_removed')
    if edit['operation'] != 'create' and current is None:
        raise training.TrainingError('response_policy_not_found', 404)
    history = deepcopy(current['history']) if current else []
    if current:
        history.append({key: deepcopy(value) for key, value in current.items() if key != 'history'})
    record = deepcopy(current) if current else {
        'schema_version': 1, 'policy_id': identity, 'unit_id': unit_id, 'space_id': space_id,
        'created_at': now,
    }
    record.update(revision=edit['expected_revision'] + 1, history=history, updated_at=now,
                  capability_hash=capability_hash,
                  desired_status='removed' if edit['operation'] == 'remove' else edit['desired_status'])
    if edit['operation'] != 'remove':
        record.update(name=edit['name'], definition=deepcopy(edit['definition']))
    return record


def _check_timer_at_commit(policy, now):
    if policy['desired_status'] == 'enabled' and policy['definition']['trigger']['event_id'] == 'system.timer':
        from cloud.agents.common.training.timers import timer_due
        if policy['definition']['trigger']['where']['kind'] == 'once' and timer_due(policy, after=now) is None:
            raise _training().TrainingError('timer_time_must_be_future')


def _plan(request, data, catalog, source, now, identities=None, *, library=True):
    training = _training()
    if request['capability_hash'] != catalog['hash']:
        raise training.TrainingError('capability_changed', 409)
    staged = deepcopy(data['records'])
    behavior_rows, policy_rows, references = [], [], {}
    identities = identities or {'behaviors': {}, 'policies': []}
    for edit in request['behaviors']:
        current = data['records'].get(edit['teaching_id']) if edit['teaching_id'] else None
        identity = edit['teaching_id'] or identities['behaviors'].get(edit['key']) or 'bhv_' + uuid4().hex
        normalized = deepcopy(edit)
        if edit['operation'] != 'remove':
            if not edit['name'].strip():
                raise training.TrainingError('behavior_name_required')
            normalized['definition'] = behavior_definition(edit['definition'], catalog)
            from cloud.agents.common.training.board import validate_layout, validate_graph_layout
            layout = edit['layout'] if edit['layout'] is not None else current.get('layout') if current else None
            normalized['layout'] = validate_layout(layout, training._target(request['unit_id'], data['space_id']))
            if normalized['definition']['graph']:
                validate_graph_layout(normalized['layout'], normalized['definition'], catalog)
        after = Record.model_validate(_next_record(current, normalized, request['unit_id'], data['space_id'],
            catalog['hash'], source, now, identity)).model_dump()
        staged[identity] = after
        references[edit['key']] = after
        behavior_rows.append({'key': edit['key'], 'operation': edit['operation'],
            'expected_revision': edit['expected_revision'], 'before': deepcopy(current), 'after': after})
    if len(staged) > 500:
        raise training.TrainingError('device_record_limit', 409)
    from cloud.agents.common.training.graph_definition import validate_behavior_references
    for row in behavior_rows:
        if row['after']['desired_status'] == 'enabled':
            validate_behavior_references(row['after'], staged, catalog)
            if library:
                from cloud.agents.common.training.graph_definition import action_count
                owned = {board.get('behavior_id') for board in data['workboards'].values()}
                if row['after']['teaching_id'] in owned:
                    raise training.TrainingError('board_root_requires_board_edit')
                if action_count(row['after']['definition'], staged) < 2:
                    raise training.TrainingError('single_action_requires_board', details=(
                        '单个原生动作直接编排在白板转换中；行为库只保存多动作流程。'))
    staged_policies = deepcopy(data['response_policies'])
    for position, edit in enumerate(request['policies']):
        current = data['response_policies'].get(edit['policy_id']) if edit['policy_id'] else None
        if any(edit['policy_id'] in row.get('entry_policy_ids', []) for row in data['records'].values()):
            raise training.TrainingError('graph_policy_requires_graph_edit', 409)
        identity = (edit['policy_id'] or (identities['policies'][position] if position < len(identities['policies']) else None)
                    or 'rsp_' + uuid4().hex)
        normalized = deepcopy(edit)
        if edit['operation'] != 'remove':
            if not edit['name'].strip():
                raise training.TrainingError('response_policy_name_required')
            candidates = []
            for candidate in edit['definition']['candidates']:
                candidate = deepcopy(candidate)
                key = candidate.pop('behavior_key')
                if key is not None:
                    record = references.get(key)
                    if not record or record['desired_status'] != 'enabled':
                        raise training.TrainingError('candidate_behavior_key_unavailable')
                    candidate.update(teaching_id=record['teaching_id'], revision=record['revision'])
                candidates.append(candidate)
            normalized['definition']['candidates'] = candidates
            if any(staged.get(candidate['teaching_id'], {}).get('definition', {}).get('graph')
                   for candidate in candidates):
                raise training.TrainingError('graph_policy_requires_graph_edit', 422)
            # References resolve to the latest staged behavior. Disabled
            # policies grant no permission until explicitly enabled.
            try:
                normalized['definition'] = validate_policy_definition(normalized['definition'], staged, catalog)
            except ResponsePolicyError as exc:
                raise training.TrainingError(exc.code, exc.status_code, details=exc.details) from exc
        after = ResponsePolicy.model_validate(_next_policy(current, normalized, request['unit_id'], data['space_id'],
            catalog['hash'], now, identity)).model_dump()
        _check_timer_at_commit(after, now)
        staged_policies[identity] = after
        policy_rows.append({'operation': edit['operation'], 'expected_revision': edit['expected_revision'],
                            'before': resolve_policy_references(current, data['records']) if current else None,
                            'after': after})
    if len(staged_policies) > 500:
        raise training.TrainingError('response_policy_limit', 409)
    return behavior_rows, policy_rows


def _identities(proposal):
    return {'behaviors': {row['key']: row['after']['teaching_id'] for row in proposal['behaviors']
                         if not row.get('board_id')},
            'policies': [row['after']['policy_id'] for row in proposal['policies']
                         if not row.get('board_id') and not row.get('graph_owner_id')],
            'boards': [{'board_id': row['after']['board_id'], 'behavior_id': row['after']['behavior_id'],
                        'policies': row['after']['policy_ids']} for row in proposal.get('boards', [])]}


def _plan_bundle(request, data, catalog, source, now, proposal_id, identities=None):
    """Use the same board transaction for conversation previews and confirmation."""
    training = _training()
    behaviors, policies = _plan(request, data, catalog, source, now, identities)
    working = deepcopy(data)
    for index, row in enumerate(behaviors):
        row['after'] = training._commit(working, row['after'], row['expected_revision'],
                                        proposal_id + '_b' + str(index))
    now = training._now()
    for row in policies:
        row['after']['updated_at'] = now
        if row['before'] is None:
            row['after']['created_at'] = now
        _check_timer_at_commit(row['after'], now)
        row['after'] = responses._commit(working, row['after'],
            working['response_policies'].get(row['after']['policy_id']))
    from cloud.agents.common.training.entry_compiler import sync_entries
    board_policies = {key for board in working['workboards'].values()
                      if board['desired_status'] != 'removed' for key in board['policy_ids']}
    for row in behaviors:
        record = row['after']
        if not record['definition'].get('graph') and not record.get('entry_policy_ids'):
            continue
        legacy = [policy['policy_id'] for policy in working['response_policies'].values()
                  if policy['desired_status'] != 'removed' and policy['policy_id'] not in board_policies
                  and policy['definition']['candidates']
                  and all(candidate['teaching_id'] == record['teaching_id']
                          for candidate in policy['definition']['candidates'])]
        before_policies = deepcopy(working['response_policies'])
        edit = next(edit for edit in request['behaviors'] if edit['key'] == row['key'])
        settings = edit.get('entry_settings', [])
        if edit['operation'] == 'remove':
            # Deleting the exact root explicitly revokes its unshared legacy
            # listeners. Their current versions are read under this same lock.
            settings = [{'policy_id': key, 'expected_revision': working['response_policies'][key]['revision'],
                         'desired_status': working['response_policies'][key]['desired_status']}
                        for key in legacy]
        saved, removed = sync_entries(record, working, catalog, existing_ids=legacy,
            settings=settings, response_enabled=edit.get('response_enabled'))
        row['after'] = deepcopy(working['records'][record['teaching_id']])
        for policy in [*saved, *removed]:
            before = before_policies.get(policy['policy_id'])
            policies.append({'graph_owner_id': record['teaching_id'],
                'operation': 'remove' if policy['desired_status'] == 'removed' else 'update' if before else 'create',
                'expected_revision': before['revision'] if before else 0, 'before': before, 'after': policy})
    boards = []
    from cloud.agents.common.training.workboards import stage_save
    reserved = (identities or {}).get('boards', [])
    for index, edit in enumerate(request.get('boards', [])):
        before = deepcopy(working)
        edit = deepcopy(edit)
        definition = (edit.get('behavior') or {}).get('definition') or {}
        for edge in (definition.get('graph') or {}).get('transitions', []):
            call = edge.get('behavior') or {}
            key = call.pop('behavior_key', None)
            if key is not None:
                referenced = next((row['after'] for row in behaviors if not row.get('board_id')
                                   and row.get('key') == key and row['operation'] != 'remove'), None)
                if referenced is None:
                    raise training.TrainingError('candidate_behavior_key_unavailable')
                call['teaching_id'] = referenced['teaching_id']
        working, receipt = stage_save({**edit, 'unit_id': request['unit_id'],
            'capability_hash': request['capability_hash']}, working, catalog,
            identities=reserved[index] if index < len(reserved) else None)
        board = receipt['board']
        boards.append({'operation': 'update' if edit['board_id'] else 'create',
            'expected_revision': edit['expected_revision'],
            'before': before['workboards'].get(board['board_id']), 'after': board})
        for kind, identity, records, changed in (
            ('behaviors', 'teaching_id', before['records'], [receipt['behavior']] if receipt.get('behavior') else []),
            ('policies', 'policy_id', before['response_policies'],
             [*receipt.get('policies', []), *receipt.get('removed_policies', [])]),
        ):
            rows = behaviors if kind == 'behaviors' else policies
            for record in changed:
                old = records.get(record[identity])
                if any(row['after'][identity] == record[identity] for row in rows):
                    raise training.TrainingError('duplicate_teaching_change')
                rows.append({'board_id': board['board_id'],
                    **({'key': 'board_root_' + str(index)} if kind == 'behaviors' else {}),
                    'operation': 'remove' if record['desired_status'] == 'removed' else 'update' if old else 'create',
                    'expected_revision': old['revision'] if old else 0, 'before': old, 'after': record})
    for row in policies:
        _check_timer_at_commit(row['after'], training._now())
        responses.validate_conflicts(row['after'], working)
    return working, behaviors, policies, boards


def _revision_identities(previous, request):
    """A revision edits one complete draft, retaining its untouched targets."""
    training = _training()
    old = previous['request']
    new_behaviors = {row['key']: row for row in request['behaviors']}
    for row in old['behaviors']:
        replacement = new_behaviors.get(row['key'])
        if replacement is None:
            raise training.TrainingError('teaching_bundle_incomplete', details=row['key'])
        if any(replacement[key] != row[key] for key in ('teaching_id', 'expected_revision')):
            raise training.TrainingError('proposal_base_mismatch', 409)
        if (replacement['operation'] == 'create') != (row['operation'] == 'create'):
            raise training.TrainingError('proposal_base_mismatch', 409)
    if len(request['policies']) < len(old['policies']):
        raise training.TrainingError('teaching_bundle_incomplete')
    for row, replacement in zip(old['policies'], request['policies']):
        if any(replacement[key] != row[key] for key in ('policy_id', 'expected_revision')):
            raise training.TrainingError('proposal_base_mismatch', 409)
        if (replacement['operation'] == 'create') != (row['operation'] == 'create'):
            raise training.TrainingError('proposal_base_mismatch', 409)
    if len(old.get('boards', [])) != len(request['boards']):
        raise training.TrainingError('teaching_bundle_incomplete')
    for row, replacement in zip(old.get('boards', []), request['boards']):
        if any(row[key] != replacement[key] for key in ('board_id', 'expected_revision')):
            raise training.TrainingError('proposal_base_mismatch', 409)
        if any((row.get('behavior') or {}).get(key) != (replacement.get('behavior') or {}).get(key)
               for key in ('teaching_id', 'expected_revision')):
            raise training.TrainingError('proposal_base_mismatch', 409)
    return _identities(previous)


def _find(proposal_id, session):
    training = _training()
    training._IDENTIFIER.validate_python(proposal_id)
    for unit_id in training._targets(session['space_id']):
        with store.partition_lock(unit_id, space_id=session['space_id']) as data:
            proposal = data['teaching_proposals'].get(proposal_id)
            if proposal and proposal['session_id'] == session['session_id']:
                return unit_id
    raise training.TrainingError('proposal_not_found', 404)


def _proposal(data, proposal_id, session, *, active=False):
    training = _training()
    proposal = data['teaching_proposals'].get(proposal_id)
    if not proposal or proposal['session_id'] != session['session_id']:
        raise training.TrainingError('proposal_not_found', 404)
    if active and proposal_id not in data['teaching_receipts']:
        for inactive, code, status in (
                (proposal.get('cancelled_at'), 'proposal_cancelled', 409),
                (proposal.get('superseded_by'), 'proposal_superseded', 409),
                (proposal['expires_at'] <= training._now(), 'proposal_expired', 410)):
            if inactive:
                raise training.TrainingError(code, status)
    return proposal


def preview(proposal, data, catalog):
    training = _training()
    confirmed = proposal['proposal_id'] in data['teaching_receipts']
    cancelled, superseded = bool(proposal.get('cancelled_at')), bool(proposal.get('superseded_by'))
    expired = proposal['expires_at'] <= training._now() and not confirmed
    reasons = []
    policies = deepcopy(proposal['policies'])
    if not confirmed:
        for inactive, code in ((cancelled, 'proposal_cancelled'), (superseded, 'proposal_superseded'),
                               (expired, 'proposal_expired')):
            if inactive:
                reasons.append({'code': code})
        if not reasons:
            try:
                _, _, policies, _ = _plan_bundle(proposal['request'], data, catalog, proposal['source_text'],
                    training._now(), proposal['proposal_id'], _identities(proposal))
            except (training.TrainingError, ResponsePolicyError, ValueError) as exc:
                reasons.append({'code': getattr(exc, 'code', 'invalid_training_request'),
                                'details': getattr(exc, 'details', str(exc))})
    behaviors = deepcopy(proposal['behaviors'])
    for row in behaviors:
        for side in ('before', 'after'):
            if row[side]:
                row[side].update(training._explain(row[side], catalog))
    boards = deepcopy(proposal.get('boards', []))
    names = [row['after']['name'] for row in [*behaviors, *policies, *boards]
             if not row.get('board_id') and not row.get('graph_owner_id')]
    status = ('confirmed' if confirmed else 'cancelled' if cancelled else 'superseded' if superseded
              else 'expired' if expired else 'blocked' if reasons else 'pending')
    return {key: deepcopy(proposal[key]) for key in (
        'proposal_id', 'unit_id', 'capability_hash', 'source_kind', 'source_text', 'source_run_id',
        'created_at', 'expires_at', 'request')} | {
        'expected_revision': 0, 'behaviors': behaviors, 'policies': policies, 'boards': boards,
        'confirmation_allowed': not reasons and not confirmed, 'reasons': reasons,
        'confirmed': confirmed, 'cancelled': cancelled, 'superseded': superseded,
        'superseded_by': proposal.get('superseded_by'), 'expired': expired, 'status': status,
        'summaryText': '；'.join(names), 'changeText': '；'.join(names),
        'saved': confirmed, 'executed': False,
    }


def propose(value, session, *, source_kind='conversation', proposal_id=None):
    training = _training()
    training._session(session, admin=True)
    request = TeachingProposalRequest.model_validate(value).model_dump()
    source = session.get('training_source')
    if (not isinstance(source, training.UserText) or source.session_id != session['session_id']
            or not isinstance(source.text, str) or not source.text.strip() or len(source.text) > 4000):
        raise training.TrainingError('trusted_user_text_required')
    catalog = catalog_for(training._target(request['unit_id'], session['space_id']))
    with store.partition_lock(request['unit_id'], space_id=session['space_id'], write=True) as data:
        if proposal_id in data['teaching_proposals']:
            old = _proposal(data, proposal_id, session)
            if old['request'] != request:
                raise training.TrainingError('save_request_changed', 409)
            return preview(old, data, catalog)
        previous = (_proposal(data, request['supersedes_proposal_id'], session, active=True)
                    if request['supersedes_proposal_id'] else None)
        if previous and previous['proposal_id'] in data['teaching_receipts']:
            raise training.TrainingError('proposal_already_confirmed', 409)
        now = training._now()
        identities = _revision_identities(previous, request) if previous else None
        proposal_id = proposal_id or 'tpr_' + uuid4().hex
        _, behaviors, policies, boards = _plan_bundle(request, data, catalog, source.text, now,
                                                     proposal_id, identities)
        if len(data['teaching_proposals']) >= 51000:
            raise training.TrainingError('proposal_storage_limit')
        pending = sum(1 for old in data['teaching_proposals'].values()
            if old['expires_at'] > now and not old.get('cancelled_at') and not old.get('superseded_by')
            and old['proposal_id'] not in data['teaching_receipts'])
        if pending >= 500:
            raise training.TrainingError('pending_proposal_limit')
        proposal = {'schema_version': 3, 'proposal_id': proposal_id,
            'unit_id': request['unit_id'], 'capability_hash': catalog['hash'],
            'session_id': session['session_id'], 'source_text': source.text, 'source_run_id': source.run_id,
            'source_kind': source_kind, 'request': request, 'behaviors': behaviors, 'policies': policies, 'boards': boards,
            'created_at': now, 'expires_at': now + 1800, 'cancelled_at': None, 'superseded_by': None}
        data['teaching_proposals'][proposal['proposal_id']] = proposal
        if previous:
            previous['superseded_by'] = proposal['proposal_id']
        result = preview(proposal, data, catalog)
    if source_kind != 'visual_save':
        training._emit('training.proposed', space_id=session['space_id'], unit_id=request['unit_id'],
                       proposal_id=proposal['proposal_id'], session_id=session['session_id'])
    return result


def get_proposal(proposal_id, session):
    training = _training()
    training._session(session, admin=True)
    unit_id = _find(proposal_id, session)
    catalog = catalog_for(training._target(unit_id, session['space_id']))
    with store.partition_lock(unit_id, space_id=session['space_id']) as data:
        return preview(_proposal(data, proposal_id, session), data, catalog)


def list_proposals(session, *, unit_id=None):
    training = _training()
    training._session(session, admin=True)
    cards = {unit_id: training._target(unit_id, session['space_id'])} if unit_id else training._targets(session['space_id'])
    result = []
    for uid, card in cards.items():
        catalog = catalog_for(card)
        with store.partition_lock(uid, space_id=session['space_id']) as data:
            result.extend(preview(proposal, data, catalog) for proposal in data['teaching_proposals'].values()
                if proposal['session_id'] == session['session_id']
                and proposal['source_kind'] not in {'parameter_edit', 'visual_save'})
    return {'proposals': sorted(result, key=lambda row: (row['created_at'], row['proposal_id']))}


def cancel(proposal_id, session):
    training = _training()
    training._session(session, admin=True)
    unit_id = _find(proposal_id, session)
    catalog = catalog_for(training._target(unit_id, session['space_id']))
    with store.partition_lock(unit_id, space_id=session['space_id'], write=True) as data:
        proposal = _proposal(data, proposal_id, session)
        if proposal_id in data['teaching_receipts']:
            raise training.TrainingError('proposal_already_confirmed', 409)
        if proposal['cancelled_at'] is None:
            proposal['cancelled_at'] = training._now()
        result = preview(proposal, data, catalog)
    training._emit('training.updated', space_id=session['space_id'], unit_id=unit_id,
                   proposal_id=proposal_id, session_id=session['session_id'])
    return result


def confirm(proposal_id, expected_revision, session, *, capability_hash=None):
    training = _training()
    training._session(session, admin=True)
    if type(expected_revision) is not int or expected_revision != 0:
        raise training.TrainingError('revision_conflict', 409)
    unit_id = _find(proposal_id, session)
    with store.partition_lock(unit_id, space_id=session['space_id'], write=True) as data:
        proposal = _proposal(data, proposal_id, session, active=True)
        if capability_hash is not None and capability_hash != proposal['capability_hash']:
            raise training.TrainingError('capability_changed', 409)
        if proposal_id in data['teaching_receipts']:
            return deepcopy(data['teaching_receipts'][proposal_id])
        catalog = catalog_for(training._target(unit_id, session['space_id']))
        working, behaviors, policies, boards = _plan_bundle(
            proposal['request'], data, catalog, proposal['source_text'], training._now(),
            proposal_id, _identities(proposal))
        saved_behaviors = [row['after'] for row in behaviors]
        saved_policies = [row['after'] for row in policies]
        result = {'proposal_id': proposal_id, 'saved': True, 'executed': False,
                  'behaviors': saved_behaviors, 'policies': saved_policies,
                  'boards': [row['after'] for row in boards], 'cursor': working['cursor']}
        working['teaching_receipts'][proposal_id] = deepcopy(result)
        from cloud.agents.common.training.models import Partition
        validated = Partition.model_validate(working).model_dump()
        data.clear()
        data.update(validated)
    training._emit('training.updated', space_id=session['space_id'], unit_id=unit_id,
                   proposal_id=proposal_id, cursor=result['cursor'])
    return result
