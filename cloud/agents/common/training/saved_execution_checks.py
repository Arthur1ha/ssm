"""Saved whiteboard play keeps object identity, event waits and original runs."""
from copy import deepcopy
from dataclasses import replace

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.board import prepare_saved, saved_continuation, saved_run
from cloud.agents.common.training.graph_runtime import active_event_intent
from cloud.agents.common.training.graph_runtime_checks import graph_env, run  # noqa: F401
from cloud.agents.common.training.policy import validate_definition


def request_for(env, **changes):
    return {'teaching_id': env.record['teaching_id'], 'revision': env.record['revision'], **changes}


def persist_definition(env, definition):
    env.record = {**env.record, 'definition': validate_definition(definition, env.catalog)}
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']] = deepcopy(env.record)
    return request_for(env)


def user_requests(env):
    definition = deepcopy(env.record['definition'])
    for edge in definition['graph']['transitions']:
        edge['trigger'] = {'event_id': 'user.request', 'where': {}}
    return persist_definition(env, definition)


def test_play_resolves_persisted_definition_and_rejects_client_overrides(graph_env):
    env = graph_env
    prepared = prepare_saved(request_for(env), env.card, env.context)
    assert prepared['record'] == env.record and not prepared.get('transient')
    assert prepared['training_ref'] == env.record['teaching_id']
    assert prepared['training_revision'] == env.record['revision']
    for override in ({'definition': env.record['definition']}, {'capability_hash': env.catalog['hash']},
                     {'revision': True}, {'revision': '1'}, {'name': 'changed'}):
        with pytest.raises(ValueError):
            saved_run({**request_for(env), **override}, env.card)


@pytest.mark.parametrize('change,error', [
    ({'teaching_id': 'missing'}, 'training_not_enabled'),
    ({'revision': 2}, 'training_revision_changed'),
    ({'user_transition_id': 'lower'}, 'user_transition_requires_user_request'),
    ({'resume_graph_run_id': 'whole-graph'}, 'manual_continuation_requires_transition'),
])
def test_play_rejects_unavailable_identity_version_and_untrusted_event_selection(graph_env, change, error):
    env = graph_env
    with pytest.raises(ValueError, match=error):
        prepare_saved(request_for(env, **change), env.card, env.context)


@pytest.mark.parametrize('change,error', [
    ({'desired_status': 'disabled'}, 'training_not_enabled'),
    ({'capability_hash': '0' * 64}, 'capability_changed'),
])
def test_play_rechecks_current_saved_eligibility(graph_env, change, error):
    env = graph_env
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][env.record['teaching_id']].update(change)
    with pytest.raises(ValueError, match=error):
        prepare_saved(request_for(env), env.card, env.context)


@pytest.mark.asyncio
async def test_formal_play_preserves_sensor_wait_and_never_invents_observation(graph_env):
    env = graph_env
    definition = deepcopy(env.record['definition'])
    definition['graph']['transitions'][0]['trigger'] = {
        'event_id': 'sensor.signal', 'where': {'detected': True}}
    request = persist_definition(env, definition)
    prepared = prepare_saved(request, env.card, env.context, request_id='formal-play')
    result = await run(env, prepared, replace(env.context, manual_behavior=prepared))
    assert result['behavior_graph_waiting'] and result['node_id'] == 'start'
    assert result['teaching_id'] == request['teaching_id'] and not env.calls
    assert prepared['trigger_event']['id'] == 'user.request'
    assert prepared['trigger_event']['values'] == {}


@pytest.mark.asyncio
async def test_saved_user_request_continues_original_run_without_repeating_completed_actions(graph_env):
    env = graph_env
    request = user_requests(env)
    prepared = prepare_saved(request, env.card, env.context, request_id='first-request')
    first = await run(env, prepared, replace(env.context, manual_behavior=prepared))
    assert first['behavior_graph_waiting'] and [call[0] for call in env.calls] == ['UP']
    first_id = env.calls[0][1]
    continuation = {**request, 'user_transition_id': 'lower', 'resume_graph_run_id': 'whole-graph'}
    resumed = prepare_saved(continuation, env.card, env.context, request_id='second-request')
    assert resumed['graph_execution_run_id'] == 'whole-graph'
    result = await run(env, resumed, resumed['execution_context'])
    assert result['behavior_graph_finished'] and [call[0] for call in env.calls] == ['UP', 'DOWN']
    assert env.calls[0][1] == first_id
    assert env.calls[1][2].training_graph_event['requested_transition_id'] == 'lower'
    assert (await run(env, resumed, resumed['execution_context']))['replayed']
    assert len(env.calls) == 2


@pytest.mark.asyncio
async def test_saved_explicit_user_request_uses_exact_graph_transition(graph_env):
    env = graph_env
    request = user_requests(env)
    env.state['pose'] = 'active'
    prepared = prepare_saved({**request, 'user_transition_id': 'lower'},
                             env.card, env.context, request_id='lower-only')
    result = await run(env, prepared, replace(env.context, manual_behavior=prepared))
    assert result['behavior_graph_finished'] and [call[0] for call in env.calls] == ['DOWN']


@pytest.mark.asyncio
async def test_saved_continuation_cannot_change_session_version_or_requested_transition(graph_env):
    env = graph_env
    request = user_requests(env)
    prepared = prepare_saved(request, env.card, env.context, request_id='first')
    await run(env, prepared, replace(env.context, manual_behavior=prepared))
    continuation = {**request, 'user_transition_id': 'lower', 'resume_graph_run_id': 'whole-graph'}
    session = {'session_id': env.context.session_id, 'actor': env.context.actor}
    with pytest.raises(ValueError, match='continuation_changed'):
        saved_continuation(continuation, env.card, {**session, 'session_id': 'someone-else'})
    with pytest.raises(ValueError, match='training_revision_changed'):
        saved_continuation({**continuation, 'revision': request['revision'] + 1}, env.card, session)
    with pytest.raises(ValueError, match='user_transition_not_waiting'):
        saved_continuation({**continuation, 'user_transition_id': 'rise'}, env.card, session)
    assert active_event_intent(env.card['unit_id'], env.event(id='user.request',
        session_id=env.context.session_id, target_unit_id=env.card['unit_id'],
        requested_transition_id='lower'), env.state) is None
    assert [call[0] for call in env.calls] == ['UP']
