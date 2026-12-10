"""Model authoring creates one reviewable behavior/policy proposal without effects."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest
from pydantic import ValidationError

from cloud.agents.common.training import service, store, tools
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.models import DraftResponseDefinition
from cloud.agents.common.training.responses.models import ResponseDefinition
from cloud.esp32.capability_chain_checks import card as lamp_card


@pytest.fixture
def teaching_api(monkeypatch, tmp_path):
    monkeypatch.setenv('SSM_TRAINING_DIR', str(tmp_path / 'training'))
    card = lamp_card()
    unit_id = card['unit_id']
    catalog = catalog_for(card)
    monkeypatch.setattr(service, '_targets', lambda space: {unit_id: card} if space == 'main' else {})
    monkeypatch.setattr(service, '_emit', lambda *_a, **_k: None)
    session = {'session_id': 'projection-session', 'space_id': 'main', 'actor': 'admin',
               'expires_at': time.time() + 300,
               'training_source': service.UserText('projection-session', '教会灯一个行为和响应策略')}
    definition = {'steps': [{'transition_ids': [edge['id'] for edge in catalog['transitions']
        if edge['action'] == 'SET_STEADY'], 'defaults': {'r': 160, 'g': 50, 'b': 255, 'brightness': 20}}],
        'origins': ['user_delegated', 'agent_autonomous']}
    definition['steps'].append({'transition_ids': [edge['id'] for edge in catalog['transitions']
        if edge['action'] == 'TURN_OFF'], 'defaults': {}})
    requests = []
    def edit(name='紫色常亮'):
        return {'key': 'purple', 'operation': 'create', 'expected_revision': 0,
                'name': name, 'definition': deepcopy(definition)}
    def request(name='紫色常亮'):
        return {'unit_id': unit_id, 'behaviors': [edit(name)], 'policies': []}
    def draft(name='紫色常亮'):
        return service.propose({**request(name), 'capability_hash': catalog['hash']}, session)
    def save(name='紫色常亮'):
        pending = draft(name)
        return service.confirm(pending['proposal_id'], 0, session)['behaviors'][0]
    async def api(path, payload, context, *, method):
        requests.append((method, path, deepcopy(payload)))
        if method == 'GET':
            assert path == '/api/training?unit_id=' + unit_id and payload is None
            return service.snapshot(unit_id, session)
        assert method == 'POST' and path == '/api/training/proposals'
        return service.propose(payload, session)
    return SimpleNamespace(unit_id=unit_id, catalog=catalog, definition=definition, session=session,
                           requests=requests, api=api, edit=edit, request=request, draft=draft, save=save)


def policy(candidate, *, mode='fixed', name='听到声音响应'):
    return {'operation': 'create', 'expected_revision': 0, 'name': name,
        'definition': {'trigger': {'event_id': 'sensor.sound_detected', 'where': {'detected': True}},
                       'mode': mode, 'candidates': [candidate], 'instructions': ''}}


@pytest.mark.asyncio
async def test_source_query_uses_its_owner_while_edit_selection_remains_enforced(teaching_api):
    env = teaching_api
    saved = env.save()
    context = {'selection': {'unit_id': 'go2', 'teaching_id': 'selected-dog-behavior'}}
    view = await tools.list_training({'unit_id': env.unit_id,
        'teaching_id': saved['teaching_id'], 'details': True}, context, env.api)
    assert view['unit_id'] == env.unit_id
    assert view['behaviors'][0]['unit_id'] == env.unit_id
    assert view['behaviors'][0]['teaching_id'] == saved['teaching_id']
    with pytest.raises(ValueError, match='selection_unit_mismatch'):
        await tools.propose_training(env.request(), context, env.api)
    with pytest.raises(ValueError, match='selection_unit_mismatch'):
        await tools.prepare_training_application({'unit_id': env.unit_id,
            'teaching_id': saved['teaching_id'], 'revision': saved['revision']}, context, env.api)


def _robot_board_repairs():
    from cloud.go2.card import _build_go2_card
    catalog = catalog_for(_build_go2_card())
    split = {'unit_id': 'go2', 'boards': []}
    for action, event, where in (('Sit', 'vision.body_posture', {'posture': 'crouching'}),
                                 ('Hello', 'vision.hand_gesture', {'gesture': 'Open_Palm'})):
        edge = next(row for row in catalog['transitions'] if row['action'] == action and row['src'] == 'standing')
        target = edge['completion_state']
        graph = {'entry': 'standing', 'entries': [], 'terminals': [target],
            'nodes': [{'id': value, 'field': 'body_state', 'value': value}
                      for value in dict.fromkeys(['standing', target])],
            'transitions': [{'id': action, 'source': 'standing', 'target': target,
                'trigger': {'event_id': event, 'where': where},
                'completion': 'finish', 'steps': [{'transition_ids': [edge['id']], 'defaults': {}, 'conditions': []}]}]}
        split['boards'].append({'expected_revision': 0, 'name': action,
            'behavior': {'expected_revision': 0, 'name': action,
                'definition': {'graph': graph, 'origins': ['user_delegated', 'agent_autonomous']}}})
    merged = deepcopy(split)
    merged['boards'] = [merged['boards'][0]]
    board = merged['boards'][0]
    graph = board['behavior']['definition']['graph']
    graph['terminals'] = []
    for old in split['boards'][1:]:
        graph['transitions'].extend(deepcopy(old['behavior']['definition']['graph']['transitions']))
    return catalog, split, merged


def test_rejected_new_boards_can_merge_and_fix_invalid_endpoints_without_losing_event_actions():
    catalog, original, repaired = _robot_board_repairs()
    attempts = [{'tool': 'propose_training', 'params': original,
        'result': {'result': 'rejected', 'error': 'invalid_behavior_entry_or_terminal'}}]
    tools._preserve_event_request(repaired, attempts, catalog)
    # Fixing a generated node whose state contradicts the Card is legal too.
    malformed = deepcopy(original)
    malformed['boards'][0]['behavior']['definition']['graph']['nodes'][0]['value'] = 'sitting'
    tools._preserve_event_request(repaired, [{**attempts[0], 'params': malformed}], catalog)
    for change in ('event', 'action', 'condition', 'extra', 'finish'):
        wrong = deepcopy(repaired)
        graph = wrong['boards'][0]['behavior']['definition']['graph']
        if change == 'event':
            graph['transitions'][0]['trigger'], graph['transitions'][1]['trigger'] = (
                graph['transitions'][1]['trigger'], graph['transitions'][0]['trigger'])
        elif change == 'action':
            graph['transitions'][0]['steps'] = []
        elif change == 'condition':
            guarded = deepcopy(original)
            guarded['boards'][0]['behavior']['definition']['graph']['transitions'][0]['conditions'] = [
                {'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
            with pytest.raises(ValueError, match='training_board_intent_changed_on_retry'):
                tools._preserve_event_request(wrong, [{**attempts[0], 'params': guarded}], catalog)
            continue
        elif change == 'extra':
            extra = deepcopy(graph['transitions'][0])
            extra.update(id='another-response', trigger={
                'event_id': 'vision.person_presence', 'where': {'detected': True}})
            graph['transitions'].append(extra)
        else:
            graph['transitions'][0]['completion'] = 'continue'
        with pytest.raises(ValueError, match='training_board_intent_changed_on_retry'):
            tools._preserve_event_request(wrong, attempts, catalog)


def test_new_board_reorganization_retains_internal_waits_and_existing_or_pending_identities():
    catalog, original, repaired = _robot_board_repairs()
    original = deepcopy(repaired)
    graph = original['boards'][0]['behavior']['definition']['graph']
    # A seated stage waits for another event, rather than starting a second task.
    rise = next(row for row in catalog['transitions'] if row['action'] == 'RiseSit' and row['src'] == 'sitting')
    graph['transitions'][0]['completion'] = 'continue'
    graph['transitions'].append({'id': 'rise', 'source': 'sitting', 'target': 'standing', 'completion': 'finish',
        'trigger': {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Closed_Fist'}},
        'steps': [{'transition_ids': [rise['id']], 'conditions': [], 'defaults': {}}]})
    attempt = {'tool': 'propose_training', 'params': original, 'result': {'result': 'rejected'}}
    tools._preserve_event_request(deepcopy(original), [attempt], catalog)
    wrong = deepcopy(original)
    wrong['boards'][0]['behavior']['definition']['graph']['transitions'][-1]['trigger'] = None
    with pytest.raises(ValueError, match='training_board_intent_changed_on_retry'):
        tools._preserve_event_request(wrong, [attempt], catalog)
    for status in ('ok', 'unknown'):
        with pytest.raises(ValueError, match='training_components_changed_on_retry'):
            tools._preserve_event_request(repaired, [
                {'tool': 'propose_training', 'params': _robot_board_repairs()[1], 'result': {'result': status}}], catalog)
    saved = _robot_board_repairs()[1]
    saved['boards'][0]['board_id'] = 'existing-board'
    saved['boards'][0]['expected_revision'] = 3
    with pytest.raises(ValueError, match='training_components_changed_on_retry'):
        tools._preserve_event_request(repaired, [{**attempt, 'params': saved}], catalog)


def test_repair_cannot_promote_a_later_wait_at_the_same_physical_state_to_startup():
    catalog, split, _ = _robot_board_repairs()
    original = {'unit_id': 'go2', 'boards': [deepcopy(split['boards'][0])]}
    graph = original['boards'][0]['behavior']['definition']['graph']
    graph['terminals'] = []
    graph['transitions'][0]['completion'] = 'continue'
    graph['nodes'].append({'id': 'after-standing', 'field': 'body_state', 'value': 'standing'})
    rise = next(edge for edge in catalog['transitions'] if edge['action'] == 'RiseSit' and edge['src'] == 'sitting')
    hello = next(edge for edge in catalog['transitions'] if edge['action'] == 'Hello' and edge['src'] == 'standing')
    graph['transitions'].extend([
        {'id': 'rise', 'source': 'sitting', 'target': 'after-standing',
         'steps': [{'transition_ids': [rise['id']]}]},
        {'id': 'later-hello', 'source': 'after-standing', 'target': 'after-standing',
         'trigger': {'event_id': 'vision.hand_gesture', 'where': {'gesture': 'Closed_Fist'}},
         'steps': [{'transition_ids': [hello['id']]}], 'completion': 'finish'},
    ])
    attempt = {'tool': 'propose_training', 'params': original, 'result': {'result': 'rejected'}}
    tools._preserve_event_request(deepcopy(original), [attempt], catalog)
    changed = deepcopy(original)
    changed['boards'][0]['behavior']['definition']['graph']['entries'] = ['after-standing']
    with pytest.raises(ValueError, match='training_board_intent_changed_on_retry'):
        tools._preserve_event_request(changed, [attempt], catalog)


def test_repair_cannot_enable_paused_graph_responses_or_replace_existing_entry_settings():
    catalog, split, _ = _robot_board_repairs()
    original = {'unit_id': 'go2', 'boards': [deepcopy(split['boards'][0])]}
    original['boards'][0]['response_enabled'] = False
    attempt = {'tool': 'propose_training', 'params': original, 'result': {'result': 'rejected'}}
    changed = deepcopy(original)
    changed['boards'][0]['response_enabled'] = True
    with pytest.raises(ValueError, match='training_board_intent_changed_on_retry'):
        tools._preserve_event_request(changed, [attempt], catalog)
    original['boards'][0]['entry_settings'] = [
        {'policy_id': 'confirmed-policy', 'expected_revision': 3, 'desired_status': 'disabled'}]
    changed = deepcopy(original)
    changed['boards'][0]['entry_settings'][0]['policy_id'] = 'another-policy'
    with pytest.raises(ValueError, match='training_board_bindings_changed_on_retry'):
        tools._preserve_event_request(changed, [attempt], catalog)


def test_model_schema_has_no_legacy_execution_switches():
    schema = tools.ProposeTraining.model_json_schema()
    authored = schema['$defs']['AuthorBehaviorDefinition']['properties']
    assert set(authored) == {'steps', 'graph', 'origins'}
    assert not {'operation', 'definition', 'teaching_id', 'reusable'}.intersection(schema['properties'])
    assert {'behaviors', 'policies'}.issubset(schema['properties'])
    for field, value in (('reusable', True), ('trigger', {'event_id': 'x', 'where': {}}),
                         ('emotion', 'happy'), ('situation', '阅读时'), ('cooldown_s', 60)):
        with pytest.raises(ValidationError):
            tools.ProposeTraining.model_validate({'unit_id': 'lamp', 'behaviors': [{
                'key': 'new', 'operation': 'create', 'expected_revision': 0, 'name': 'new',
                'definition': {'steps': [{'transition_ids': ['one']}], field: value}}]})


@pytest.mark.parametrize('mode,count,instructions,situation,code', [
    ('fixed', 1, '', '', None),
    ('conditions', 2, '', '', None),
    ('agent', 1, '有人休息时暂不行动', '适合互动时', None),
    ('fixed', 1, '', '适合互动时', 'semantic_preferences_require_agent_mode'),
    ('conditions', 1, '有人休息时暂不行动', '', 'semantic_preferences_require_agent_mode'),
    ('fixed', 2, '', '', 'fixed_response_requires_one_candidate'),
])
def test_draft_and_resolved_policy_share_selection_contract(mode, count, instructions, situation, code):
    definition = {'trigger': {'event_id': 'vision.person_presence', 'where': {'detected': True}},
                  'mode': mode, 'instructions': instructions}
    for model, reference in (
            (DraftResponseDefinition, lambda i: {'behavior_key': f'behavior-{i}'}),
            (ResponseDefinition, lambda i: {'teaching_id': f'behavior-{i}', 'revision': 1})):
        value = {**definition, 'candidates': [{**reference(i), 'situation': situation} for i in range(count)]}
        if code is None:
            assert model.model_validate(value).mode == mode
        else:
            with pytest.raises(ValidationError) as error:
                model.model_validate(value)
            issue, = error.value.errors(include_input=False, include_url=False, include_context=False)
            assert issue['type'] == code and issue['loc'] == ('mode',)


@pytest.mark.asyncio
async def test_a_creates_only_behavior_draft_and_never_executes(teaching_api):
    env = teaching_api
    result = await tools.propose_training(env.request(), {}, env.api)
    assert result['status'] == 'pending' and result['policies'] == []
    after = result['behaviors'][0]['after']
    assert after['definition']['reusable'] is True and after['definition']['trigger'] is None
    assert store.list_records(env.unit_id, space_id='main') == []
    assert [method for method, _, _ in env.requests] == ['GET', 'POST']
    assert 'source_text' not in after and 'history' not in after


@pytest.mark.asyncio
async def test_b_creates_behavior_and_policy_in_one_proposal(teaching_api):
    env = teaching_api
    request = env.request()
    request['policies'] = [policy({'behavior_key': 'purple'})]
    result = await tools.propose_training(request, {}, env.api)
    behavior = result['behaviors'][0]['after']
    selected = result['policies'][0]['after']['definition']['candidates'][0]
    assert selected['teaching_id'] == behavior['teaching_id'] and selected['revision'] == 1
    assert 'behavior_key' not in selected
    assert result['policies'][0]['after']['definition']['mode'] == 'fixed'
    saved = service.confirm(result['proposal_id'], 0, env.session)
    assert len(saved['behaviors']) == len(saved['policies']) == 1
    assert len(store.list_records(env.unit_id, space_id='main')) == 1


@pytest.mark.asyncio
async def test_c_references_existing_behavior_without_copying_it(teaching_api):
    env = teaching_api
    existing = env.save()
    baseline = store.list_records(env.unit_id, space_id='main')
    request = {'unit_id': env.unit_id, 'behaviors': [], 'policies': [policy({
        'teaching_id': existing['teaching_id'], 'revision': existing['revision'],
        'situation': '适合互动时'}, mode='agent')]}
    request['policies'][0]['definition']['instructions'] = '不适合时暂不行动'
    result = await tools.propose_training(request, {}, env.api)
    assert result['behaviors'] == []
    assert result['policies'][0]['after']['definition']['candidates'][0]['teaching_id'] == existing['teaching_id']
    service.confirm(result['proposal_id'], 0, env.session)
    assert store.list_records(env.unit_id, space_id='main') == baseline
    snapshot = await tools.list_training({'unit_id': env.unit_id}, {}, env.api)
    assert len(snapshot['behaviors']) == len(snapshot['policies']) == 1
    assert 'history' not in snapshot['policies'][0]


@pytest.mark.asyncio
async def test_read_projection_excludes_audit_and_preserves_disabled_status(teaching_api):
    env = teaching_api
    current = env.save()
    disabled = store.commit({**current, 'desired_status': 'disabled'}, expected_revision=1, proposal_id='disable')
    pending = env.draft('另一种常亮')
    source = service.snapshot(env.unit_id, env.session)
    before = deepcopy(source)
    result = tools._model_snapshot(source)
    behavior, = result['behaviors']
    assert behavior['desired_status'] == 'disabled' and behavior['revision'] == disabled['revision']
    assert not {'source_text', 'history', 'layout'}.intersection(behavior)
    proposal, = result['proposals']
    assert proposal['proposal_id'] == pending['proposal_id'] and proposal['status'] == 'pending'
    assert not {'source_text', 'request', 'session_id'}.intersection(proposal)
    assert not {'source_text', 'history', 'layout'}.intersection(proposal['behaviors'][0]['after'])
    behavior['definition']['steps'].clear()
    assert source == before


@pytest.mark.asyncio
async def test_editor_geometry_comes_from_trusted_context(teaching_api):
    env = teaching_api
    layout = {'nodes': [{'id': 'on', 'field': 'ism', 'value': 'ON', 'x': 80, 'y': 120}], 'edges': []}
    request = env.request()
    request['behaviors'][0]['layout'] = {'nodes': [], 'edges': []}
    result = await tools.propose_training(request, {'behavior_draft': {'layout': layout}}, env.api)
    posted = env.requests[-1][2]
    assert posted['behaviors'][0]['layout'] == layout
    stored = service.get_proposal(result['proposal_id'], env.session)
    assert stored['behaviors'][0]['after']['layout'] == layout
    assert 'layout' not in result['behaviors'][0]['after']


@pytest.mark.asyncio
async def test_unrelated_create_does_not_overwrite_viewed_behavior(teaching_api):
    env = teaching_api
    current = env.save()
    result = await tools.propose_training(env.request('新的常亮'), {'selection': {
        'unit_id': env.unit_id, 'teaching_id': current['teaching_id']}}, env.api)
    assert result['behaviors'][0]['after']['teaching_id'] != current['teaching_id']
    assert store.list_records(env.unit_id, space_id='main') == [current]


@pytest.mark.asyncio
async def test_update_requires_current_revision_and_selected_identity(teaching_api):
    env = teaching_api
    current = env.save()
    request = env.request()
    request['behaviors'][0].update(operation='update', teaching_id=current['teaching_id'], expected_revision=2)
    with pytest.raises(ValueError, match='teaching_revision_mismatch'):
        await tools.propose_training(request, {}, env.api)
    request['behaviors'][0]['expected_revision'] = 1
    with pytest.raises(ValueError, match='selection_teaching_mismatch'):
        await tools.propose_training(request, {'selection': {'unit_id': env.unit_id, 'teaching_id': 'other'}}, env.api)
    assert not [method for method, _, _ in env.requests if method == 'POST']


@pytest.mark.asyncio
async def test_supersedes_is_explicit_and_checks_open_proposal(teaching_api):
    env = teaching_api
    pending = env.draft()
    request = {**env.request('新的参数'), 'supersedes_proposal_id': pending['proposal_id']}
    result = await tools.propose_training(request, {'selection': {'unit_id': env.unit_id,
        'proposal_id': pending['proposal_id']}}, env.api)
    assert result['status'] == 'pending'
    assert env.requests[-1][2]['supersedes_proposal_id'] == pending['proposal_id']
    assert service.get_proposal(pending['proposal_id'], env.session)['superseded'] is True


@pytest.mark.parametrize('flags,status', [({'expired': True}, 'expired'), ({'cancelled': True}, 'cancelled'),
    ({'superseded_by': 'newer'}, 'superseded'), ({'confirmed': True}, 'confirmed'),
    ({'confirmation_allowed': False, 'reasons': [{'code': 'revision_conflict'}]}, 'blocked')])
def test_proposal_status_and_nested_history_projection(teaching_api, flags, status):
    env = teaching_api
    pending = env.draft()
    before = deepcopy(pending)
    projected = tools._model_proposal({**pending, **flags})
    assert projected['status'] == status
    assert 'history' not in projected['behaviors'][0]['after']
    assert pending == before


@pytest.mark.parametrize('phase', [None, 'validation'])
def test_retry_preserves_policy_trigger_candidates_and_behavior_guards(teaching_api, phase):
    env = teaching_api
    original = {**env.request(), 'policies': [policy({'behavior_key': 'purple'})]}
    attempt = {'tool': 'propose_training', 'params': original,
               'result': {'result': 'rejected', 'execution_phase': phase}}
    wrong = deepcopy(original)
    wrong['policies'][0]['definition']['trigger']['where']['detected'] = False
    with pytest.raises(ValueError, match='event_trigger_changed_on_retry'):
        tools._preserve_event_request(wrong, [attempt], env.catalog)
    tools._preserve_event_request(original, [attempt, {'tool': 'propose_training', 'params': wrong}], env.catalog)
    wrong = deepcopy(original)
    wrong['policies'][0]['definition']['candidates'] = []
    with pytest.raises(ValueError, match='response_candidate_changed_on_retry'):
        tools._preserve_event_request(wrong, [attempt], env.catalog)


def test_schema_repair_cannot_drop_entire_policy_or_behavior(teaching_api):
    env = teaching_api
    original = {**env.request(), 'policies': [policy({'behavior_key': 'purple'})]}
    original['extra_field'] = 'schema error, not permission to discard the trigger'
    attempt = {'tool': 'propose_training', 'params': original,
               'result': {'result': 'rejected', 'execution_phase': 'validation'}}
    repaired = {key: value for key, value in original.items() if key != 'extra_field'}
    tools._preserve_event_request(repaired, [attempt], env.catalog)
    for field in ('behaviors', 'policies'):
        dropped = {**repaired, field: []}
        with pytest.raises(ValueError, match='training_components_changed_on_retry'):
            tools._preserve_event_request(dropped, [attempt], env.catalog)


def test_schema_repair_preserves_identity_guard_and_allows_parameter_correction(teaching_api):
    env = teaching_api
    original = env.request()
    step = original['behaviors'][0]['definition']['steps'][0]
    step['conditions'] = [{'field': 'requester_is_owner', 'op': 'eq', 'value': True}]
    step['defaults']['brightness'] = -1
    attempt = {'tool': 'propose_training', 'params': original,
               'result': {'result': 'rejected', 'execution_phase': 'validation'}}
    repaired = deepcopy(original)
    repaired['behaviors'][0]['definition']['steps'][0]['defaults']['brightness'] = 20
    tools._preserve_event_request(repaired, [attempt], env.catalog)
    repaired['behaviors'][0]['definition']['steps'][0]['conditions'] = []
    with pytest.raises(ValueError, match='training_guard_removed_on_retry'):
        tools._preserve_event_request(repaired, [attempt], env.catalog)


def test_schema_repair_can_fix_invalid_guard_field_without_dropping_valid_identity(teaching_api):
    env = teaching_api
    original = env.request()
    original['behaviors'][0]['definition']['steps'][0]['conditions'] = [
        {'field': 'requester_is_owner', 'op': 'wrong_operator', 'value': True}]
    with pytest.raises(ValidationError) as error:
        tools.ProposeTraining.model_validate(original)
    attempt = {'tool': 'propose_training', 'params': original, 'result': {
        'execution_phase': 'validation', 'validation_errors': error.value.errors()}}
    repaired = deepcopy(original)
    condition = repaired['behaviors'][0]['definition']['steps'][0]['conditions'][0]
    condition['op'] = 'eq'
    tools._preserve_event_request(repaired, [attempt], env.catalog)
    condition['value'] = False
    with pytest.raises(ValueError, match='training_guard_removed_on_retry'):
        tools._preserve_event_request(repaired, [attempt], env.catalog)


@pytest.mark.asyncio
async def test_conflicting_mode_is_repairable_without_discarding_preferences(teaching_api):
    env = teaching_api
    original = {**env.request(), 'policies': [policy({
        'behavior_key': 'purple', 'situation': '适合阅读时才选择'}, mode='fixed')]}
    rule = original['policies'][0]
    rule['desired_status'] = 'disabled'
    rule['definition']['instructions'] = '有人休息时暂不行动'
    with pytest.raises(ValidationError) as error:
        await tools.propose_training(original, {}, env.api)
    assert env.requests == []  # Reject before reading or posting to the API.
    attempt = {'tool': 'propose_training', 'params': original, 'result': {
        'execution_phase': 'validation', 'dispatched': False,
        'validation_errors': error.value.errors(include_input=False, include_context=False, include_url=False)}}
    assert attempt['result']['validation_errors'][0]['loc'] == ('policies', 0, 'definition', 'mode')
    repaired = deepcopy(original)
    repaired['policies'][0]['definition']['mode'] = 'agent'
    for field in ('instructions', 'situation', 'trigger', 'status'):
        changed = deepcopy(repaired)
        rule = changed['policies'][0]
        if field == 'instructions':
            rule['definition']['instructions'] = ''
        elif field == 'situation':
            rule['definition']['candidates'][0]['situation'] = ''
        elif field == 'trigger':
            rule['definition']['trigger']['where']['detected'] = False
        else:
            rule['desired_status'] = 'enabled'
        with pytest.raises(ValueError, match='(response_(preferences|status)|event_trigger)_changed_on_retry'):
            tools._preserve_event_request(changed, [attempt], env.catalog)
    # Rejected intermediate repairs cannot become new constraints.
    result = await tools.propose_training(repaired, {'proposal_attempts': [
        attempt, {'tool': 'propose_training', 'params': changed}]}, env.api)
    after = result['policies'][0]['after']
    assert after['definition']['mode'] == 'agent' and after['desired_status'] == 'disabled'
    assert after['definition']['instructions'] == '有人休息时暂不行动'
    assert after['definition']['candidates'][0]['situation'] == '适合阅读时才选择'
    assert [method for method, _, _ in env.requests].count('POST') == 1
    assert store.list_records(env.unit_id, space_id='main') == []


def test_valid_response_mode_is_still_preserved_on_retry(teaching_api):
    env = teaching_api
    original = {**env.request(), 'policies': [policy({'behavior_key': 'purple'})]}
    attempt = {'tool': 'propose_training', 'params': original, 'result': {
        'execution_phase': 'validation', 'validation_errors': []}}
    changed = deepcopy(original)
    changed['policies'][0]['definition']['mode'] = 'agent'
    with pytest.raises(ValueError, match='response_mode_changed_on_retry'):
        tools._preserve_event_request(changed, [attempt], env.catalog)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['instructions', 'situation', 'status'])
async def test_proposal_repair_cannot_erase_preferences_or_enable_a_disabled_response(teaching_api, changed):
    env = teaching_api
    original = {**env.request(), 'policies': [policy({
        'behavior_key': 'purple', 'situation': '只有适合阅读时才选择'}, mode='agent')]}
    original['policies'][0]['desired_status'] = 'disabled'
    original['policies'][0]['definition']['instructions'] = '有人休息时暂不行动'
    malformed = {**deepcopy(original), 'unrecognized_field': True}
    with pytest.raises(ValidationError) as error:
        tools.ProposeTraining.model_validate(malformed)
    attempts = [{'tool': 'propose_training', 'params': malformed, 'result': {
        'execution_phase': 'validation', 'validation_errors': error.value.errors()}}]
    repaired = deepcopy(original)
    rule = repaired['policies'][0]
    if changed == 'instructions':
        rule['definition']['instructions'] = ''
    elif changed == 'situation':
        rule['definition']['candidates'][0]['situation'] = ''
    else:
        rule['desired_status'] = 'enabled'
    with pytest.raises(ValueError, match='response_(preferences|status)_changed_on_retry'):
        await tools.propose_training(repaired, {'proposal_attempts': attempts}, env.api)
    assert all(method == 'GET' for method, _, _ in env.requests)
    assert service.snapshot(env.unit_id, env.session)['proposals'] == []

    # Correcting the reported schema error retains the entire original intent.
    proposal = await tools.propose_training(original, {'proposal_attempts': attempts}, env.api)
    rule = proposal['policies'][0]['after']
    assert rule['desired_status'] == 'disabled'
    assert rule['definition']['instructions'] == original['policies'][0]['definition']['instructions']
    assert rule['definition']['candidates'][0]['situation'] == '只有适合阅读时才选择'
    assert store.list_records(env.unit_id, space_id='main') == []

    # A new user request may legitimately change the preference and activation.
    fresh = await tools.propose_training(repaired, {}, env.api)
    assert fresh['status'] == 'pending'


@pytest.mark.asyncio
async def test_query_failures_do_not_fabricate_empty_objects(teaching_api):
    async def unavailable(*_a, **_k):
        raise tools.TrainingAPIError('training_storage_unavailable', status_code=503)
    with pytest.raises(tools.TrainingAPIError, match='training_storage_unavailable'):
        await tools.list_training({'unit_id': teaching_api.unit_id}, {}, unavailable)


@pytest.mark.asyncio
async def test_list_receipt_is_read_only_query(teaching_api, monkeypatch):
    env = teaching_api
    monkeypatch.setattr(tools, 'internal_api_call', env.api)
    result = await tools.execute_training('list_training', {'unit_id': env.unit_id}, {})
    assert result['result'] == 'ok' and result['result_kind'] == 'query'
    assert result['behaviors'] == result['policies'] == result['proposals'] == []


@pytest.mark.asyncio
async def test_multi_behavior_draft_layout_stays_with_exact_selected_behavior(teaching_api):
    env = teaching_api
    request = env.request()
    second = env.edit('另一种常亮')
    second['key'] = 'second'
    request['behaviors'].append(second)
    pending = service.propose({**request, 'capability_hash': env.catalog['hash']}, env.session)
    selected = pending['behaviors'][1]['after']['teaching_id']
    layout = {'nodes': [{'id': 'on', 'field': 'ism', 'value': 'ON', 'x': 3, 'y': 4}], 'edges': []}
    await tools.propose_training({**request, 'supersedes_proposal_id': pending['proposal_id']},
        {'selection': {'unit_id': env.unit_id, 'proposal_id': pending['proposal_id'], 'teaching_id': selected},
         'behavior_draft': {'layout': layout}}, env.api)
    posted = env.requests[-1][2]['behaviors']
    assert posted[0]['layout'] is None and posted[1]['layout'] == layout
