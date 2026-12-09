"""Explicit user transitions and automatic edges keep separate authority."""
from copy import deepcopy
from dataclasses import replace

import pytest

from cloud.agents.common.training.board import prepare_manual, manual_continuation
from cloud.agents.common.training.graph_runtime import active_event_intent
from cloud.agents.common.training.graph_runtime_checks import graph_env, run as _run  # noqa: F401
from cloud.agents.common.training.policy import validate_definition


async def run(*args, **kwargs):
    import asyncio
    return await asyncio.wait_for(_run(*args, **kwargs), 10)


def draft_for(env):
    definition = deepcopy(env.record['definition'])
    definition['origins'] = ['user_delegated']
    for edge in definition['graph']['transitions']:
        edge['trigger'] = {'event_id': 'user.request', 'where': {}}
    return {'definition': definition, 'capability_hash': env.catalog['hash'], 'name': 'manual graph'}


@pytest.mark.asyncio
async def test_manual_entry_and_later_request_resume_without_replaying_first_action(graph_env):
    env = graph_env
    draft = draft_for(env)
    prepared = prepare_manual(draft, env.card, env.context, request_id='first-request')
    context = replace(env.context, manual_behavior=prepared)
    first = await run(env, prepared, context)
    assert first['behavior_graph_waiting'] and first['node_id'] == 'waiting'
    assert [call[0] for call in env.calls] == ['UP']
    first_id = env.calls[0][1]
    continuation = {**draft, 'user_transition_id': 'lower', 'resume_graph_run_id': 'whole-graph'}
    prepared = prepare_manual(continuation, env.card, env.context, request_id='second-request')
    result = await run(env, prepared, prepared['execution_context'])
    assert prepared['graph_execution_run_id'] == 'whole-graph'
    assert result['behavior_graph_finished'] and result['node_id'] == 'finished'
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']
    assert env.calls[0][1] == first_id
    assert env.calls[1][2].training_graph_event['requested_transition_id'] == 'lower'
    # Reusing the original run reads receipts rather than repeating either action.
    assert (await run(env, prepared, prepared['execution_context']))['replayed']
    assert len(env.calls) == 2


@pytest.mark.asyncio
async def test_explicit_user_request_can_target_one_transition_without_running_entry(graph_env):
    env = graph_env
    env.state['pose'] = 'active'
    prepared = prepare_manual({**draft_for(env), 'user_transition_id': 'lower'},
                              env.card, env.context, request_id='just-lower')
    result = await run(env, prepared, replace(env.context, manual_behavior=prepared))
    assert result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['DOWN']


@pytest.mark.asyncio
async def test_continuation_rejects_changed_session_definition_and_wrong_transition(graph_env):
    env = graph_env
    draft = draft_for(env)
    prepared = prepare_manual(draft, env.card, env.context, request_id='first')
    await run(env, prepared, replace(env.context, manual_behavior=prepared))
    value = {**draft, 'user_transition_id': 'lower', 'resume_graph_run_id': 'whole-graph'}
    session = {'session_id': env.context.session_id, 'actor': env.context.actor}
    with pytest.raises(ValueError, match='continuation_changed'):
        manual_continuation(value, env.card, {**session, 'session_id': 'another-user'})
    with pytest.raises(ValueError, match='continuation_changed'):
        manual_continuation({**value, 'name': 'changed-definition-identity'}, env.card, session)
    with pytest.raises(ValueError, match='user_transition_not_waiting'):
        manual_continuation({**value, 'user_transition_id': 'rise'}, env.card, session)
    assert [call[0] for call in env.calls] == ['UP']


@pytest.mark.asyncio
async def test_observation_router_cannot_manufacture_a_user_request(graph_env):
    env = graph_env
    prepared = prepare_manual(draft_for(env), env.card, env.context, request_id='first')
    await run(env, prepared, replace(env.context, manual_behavior=prepared))
    event = env.event(id='user.request', session_id=env.context.session_id,
                      target_unit_id=env.card['unit_id'], requested_transition_id='lower')
    assert active_event_intent(env.card['unit_id'], event, env.state) is None
    assert [call[0] for call in env.calls] == ['UP']


@pytest.mark.asyncio
async def test_automatic_continuation_does_not_wait_for_a_second_user_request(graph_env):
    env = graph_env
    draft = draft_for(env)
    draft['definition']['graph']['transitions'][1]['trigger'] = None
    prepared = prepare_manual(draft, env.card, env.context, request_id='first')
    result = await run(env, prepared, replace(env.context, manual_behavior=prepared))
    assert result['behavior_graph_finished']
    assert [call[0] for call in env.calls] == ['UP', 'DOWN']


def test_user_request_does_not_require_or_create_an_autonomous_observation(graph_env):
    env = graph_env
    checked = validate_definition(draft_for(env)['definition'], env.catalog)
    assert checked['origins'] == ['user_delegated']
    assert all(edge['trigger']['event_id'] == 'user.request'
               for edge in checked['graph']['transitions'])
    assert not any(event['id'] == 'user.request' for event in env.catalog['events'])
