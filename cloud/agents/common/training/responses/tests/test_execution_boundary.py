"""Response choices cannot bypass step authorization or replay physical work."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import time

import pytest

from cloud.agents.common.training import policy as training_policy, service as training, store
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.tests.test_service import policy_env  # noqa: F401
from cloud.agents.common.training.workflow import run_training_workflow
from cloud.space.execution import ExecutionContext


@pytest.fixture
def execution_env(policy_env, monkeypatch, tmp_path):
    for name in ('SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    env = policy_env
    env.policy = service.save(env.payload, env.session)['policy']
    env.event = {**env.event, 'goal_revision': 1}
    env.record = env.records[0]
    env.action = next(edge['action'] for edge in env.catalog['transitions']
                      if edge['id'] == env.record['definition']['steps'][0]['transition_ids'][0])
    env.context = ExecutionContext('response-execution', 'visitor', False,
        origin_kind='agent_autonomous', expires_at=int(time.time() + 120),
        goal_revision=1, training_ref=env.record['teaching_id'], training_revision=1,
        training_step_index=0, trigger_event=env.event,
        response_policy_id=env.policy['policy_id'], response_policy_revision=1)
    env.prepared = {'unit_id': env.card['unit_id'], 'record': env.record,
        'training_ref': env.record['teaching_id'], 'training_revision': 1,
        'response_policy_id': env.policy['policy_id'], 'response_policy_revision': 1,
        'trigger_event': env.event}
    return env


def check_boundary(env, context=None, policies=None):
    return training.evaluate_execution(env.card, {'body_state': 'idle'}, env.action, {},
        context or env.context, env.records, lambda *_: (True, None),
        response_policies=policies if policies is not None else {env.policy['policy_id']: env.policy})


def test_policy_execution_requires_exact_live_selection_and_provenance(execution_env):
    env = execution_env
    assert check_boundary(env)['allowed']
    for patch in ({'response_policy_revision': 2}, {'training_overrides': {'invented': 1}},
                  {'origin_kind': 'user_delegated'}, {'response_policy_id': 'invented'},
                  {'trigger_event': {**env.event, 'goal_revision': 2}},
                  {'trigger_event': {**env.event, 'simulation': True}}):
        assert not check_boundary(env, replace(env.context, **patch))['allowed'], patch
    removed = {**env.policy, 'desired_status': 'removed'}
    assert not check_boundary(env, policies={removed['policy_id']: removed})['allowed']
    assert not training.evaluate_execution(env.card, {'body_state': 'idle'}, env.action, {},
        env.context, env.records, lambda *_: (True, None))['allowed']


def test_original_occurrence_expires_at_admission_but_not_during_chain(execution_env):
    env = execution_env
    expired = replace(env.context, trigger_event={**env.event, 'deadline': time.time() - 1})
    assert not check_boundary(env, expired)['allowed']
    assert not check_boundary(env, replace(expired, trigger_event_admitted=True))['allowed']
    record = deepcopy(env.records[0])
    record['definition']['steps'].append(deepcopy(record['definition']['steps'][0]))
    env.records = [record, *env.records[1:]]
    assert check_boundary(env, replace(expired, training_step_index=1,
                                        response_action_started=True,
                                        trigger_event_admitted=True))['allowed']


def test_reusable_behavior_defaults_only_apply_when_selected(policy_env):
    records = deepcopy(policy_env.records)
    first = records[0]
    first['loaded_revision'] = first['revision']
    first['definition']['steps'][0]['defaults'] = {'intensity': 1}
    other = deepcopy(first)
    other['teaching_id'] = 'alternative'
    other['definition']['steps'][0]['defaults'] = {'intensity': 2}
    assert training_policy.conflicts(first['definition'], [other]) == []
    transition = first['definition']['steps'][0]['transition_ids'][0]
    request = {'origin': 'agent_autonomous', 'transition_id': transition, 'params': {}}
    facts = {'state_fresh': True, 'state': {'body_state': 'idle'}}
    assert training_policy.evaluate([first, other], request, facts, now=time.time())['params'] == {}
    selected = training_policy.evaluate([first, other],
        {**request, 'training_ref': first['teaching_id'], 'step_index': 0}, facts, now=time.time())
    assert selected['allowed'] and selected['params'] == {'intensity': 1}


@pytest.mark.asyncio
async def test_workflow_replay_and_unknown_receipt_never_redispatch(execution_env):
    env = execution_env
    calls = []
    def execute(*args):
        calls.append(args)
        return {'result': 'unknown', 'task_id': 'original-task'}
    async def run():
        return await run_training_workflow(env.prepared, env.context, run_id='one-response',
            snapshot=lambda: {'body_state': 'idle'}, execute=execute)
    first, replay = await run(), await run()
    assert first['result'] == replay['result'] == 'unknown'
    assert len(calls) == 1 and replay['replayed']
    assert calls[0][2].response_policy_id == env.policy['policy_id']
    assert calls[0][2].trigger_ref is None


@pytest.mark.asyncio
async def test_revocation_between_steps_stops_remaining_behavior(execution_env):
    env = execution_env
    record = deepcopy(env.record)
    record['definition']['steps'].append(deepcopy(record['definition']['steps'][0]))
    # This fixture updates storage before beginning; no production assets exist.
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][record['teaching_id']] = record
    prepared = {**env.prepared, 'record': record}
    calls = []
    def execute(*args):
        calls.append(args)
        service.remove(env.policy['policy_id'], {'unit_id': env.card['unit_id'],
            'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)
        return {'result': 'ok'}
    result = await run_training_workflow(prepared, env.context, run_id='revoked-response',
        snapshot=lambda: {'body_state': 'idle'}, execute=execute)
    assert result['result'] == 'blocked' and result['error'] == 'response_policy_unavailable'
    assert len(calls) == 1 and result['step_count'] == 1


@pytest.mark.asyncio
async def test_completed_behavior_replay_is_observation_after_policy_revocation(execution_env):
    env = execution_env
    calls = []
    async def run():
        return await run_training_workflow(env.prepared, env.context, run_id='finished-response',
            snapshot=lambda: {'body_state': 'idle'},
            execute=lambda *args: calls.append(args) or {'result': 'ok'})
    assert (await run())['result'] == 'ok'
    service.remove(env.policy['policy_id'], {'unit_id': env.card['unit_id'],
        'expected_revision': 1, 'capability_hash': env.catalog['hash']}, env.session)
    replay = await run()
    assert replay['result'] == 'ok' and replay['replayed'] and len(calls) == 1


@pytest.mark.asyncio
async def test_workflow_cannot_strip_simulation_marker_and_dispatch(execution_env):
    env = execution_env
    calls = []
    simulated = {**env.event, 'simulation': True}
    result = await run_training_workflow({**env.prepared, 'trigger_event': simulated},
        replace(env.context, trigger_event=simulated), run_id='simulation-attempt',
        snapshot=lambda: {'body_state': 'idle'}, execute=lambda *args: calls.append(args))
    assert result['result'] == 'blocked' and result['error'] == 'simulation_cannot_execute'
    assert not calls


@pytest.mark.asyncio
async def test_first_step_rechecks_event_after_waiting_in_preflight(execution_env, monkeypatch):
    env = execution_env
    calls = []
    clock = [time.time()]
    monkeypatch.setattr(training, 'time', SimpleNamespace(time=lambda: clock[0]))
    def before_step(*_):
        # The trusted occurrence expires while preparation is waiting.
        clock[0] = env.event['deadline'] + .1
    result = await run_training_workflow(env.prepared, env.context, run_id='expired-in-preflight',
        snapshot=lambda: {'body_state': 'idle'}, before_step=before_step,
        execute=lambda *args: calls.append(args) or {'result': 'ok'})
    assert result['result'] == 'blocked' and result['error'] == 'trigger_event_expired'
    assert not calls


@pytest.mark.asyncio
async def test_skipped_state_does_not_admit_expired_first_physical_step(execution_env, monkeypatch):
    env = execution_env
    record = deepcopy(env.record)
    record['definition']['steps'].append(deepcopy(record['definition']['steps'][0]))
    with store.partition_lock(env.card['unit_id'], space_id='main', write=True) as data:
        data['records'][record['teaching_id']] = record
    resolve_step = training.resolve_training_step
    def resolve(*args, **kwargs):
        result = resolve_step(*args, **kwargs)
        return {**result, 'skip': True, 'goal_state': 'idle'} if args[2] == 0 else result
    monkeypatch.setattr(training, 'resolve_training_step', resolve)
    clock = [time.time()]
    monkeypatch.setattr(training, 'time', SimpleNamespace(time=lambda: clock[0]))
    def before_step(_resolved, trusted):
        if trusted.training_step_index == 1:
            assert not trusted.response_action_started
            clock[0] = env.event['deadline'] + 1
    calls = []
    result = await run_training_workflow({**env.prepared, 'record': record}, env.context,
        run_id='skipped-first-physical', snapshot=lambda: {'body_state': 'idle'},
        before_step=before_step, execute=lambda *args: calls.append(args) or {'result': 'ok'})
    assert not calls and result['result'] == 'blocked'
    assert result['error'] == 'trigger_event_expired' and result['step_count'] == 1
