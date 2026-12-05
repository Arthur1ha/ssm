"""Natural-language authoring and public facts retain whole behavior identity."""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.progress_facts import public_process_facts, training_step_facts
from cloud.agents.common.training.board import save_visual
from cloud.agents.common.training.graph_definition import project_transition
from cloud.agents.common.training.graph_definition_checks import behavior_graph  # noqa: F401
from cloud.agents.common.training.tools import (
    ProposeTraining, _preserve_event_request, prepare_training_application,
)
from cloud.space.execution import ExecutionContext


def test_training_proposal_schema_accepts_one_complete_graph(behavior_graph):
    _, _, definition, _ = behavior_graph
    proposed = ProposeTraining.model_validate({'unit_id': 'go2', 'behaviors': [{
        'key': 'main', 'operation': 'create', 'expected_revision': 0, 'name': '人前互动',
        'definition': {key: definition[key] for key in ('steps', 'graph', 'origins') if key in definition}}]})
    assert proposed.behaviors[0].definition.steps == []
    assert len(proposed.behaviors[0].definition.graph.transitions) == 2


def test_retry_cannot_drop_internal_events_or_change_graph_connections(behavior_graph):
    _, catalog, definition, _ = behavior_graph
    original = {'unit_id': 'go2', 'behaviors': [{'key': 'main', 'operation': 'create',
                'expected_revision': 0, 'name': '人前互动', 'definition': definition}]}
    attempts = [{'tool': 'propose_training', 'params': original}]
    repaired = deepcopy(original)
    repaired['behaviors'][0]['definition']['graph']['transitions'][1]['trigger'] = None
    with pytest.raises(ValueError, match='training_graph_changed_on_retry'):
        _preserve_event_request(repaired, attempts, catalog)
    repaired = deepcopy(original)
    repaired['behaviors'][0]['definition']['graph']['transitions'][1]['target'] = 'start'
    with pytest.raises(ValueError, match='training_graph_changed_on_retry'):
        _preserve_event_request(repaired, attempts, catalog)
    _preserve_event_request(original, attempts, catalog)


@pytest.mark.asyncio
async def test_apply_training_prepares_the_whole_graph_without_dispatch_or_flattening(behavior_graph):
    _, catalog, definition, session = behavior_graph
    record = save_visual({'unit_id': 'go2', 'operation': 'create', 'name': '人前互动',
        'save_id': 'graph-tool', 'expected_revision': 0,
        'capability_hash': catalog['hash'], 'definition': {key: definition[key] for key in ('steps', 'graph', 'origins') if key in definition}}, session)
    calls = []
    async def api(path, payload, context, *, method):
        calls.append((path, payload, method))
        return {'unit_id': 'go2', 'catalog': catalog, 'records': [record]}
    context = ExecutionContext('graph-tool', 'admin', True, expires_at=int(time.time() + 300))
    arguments = {'unit_id': 'go2', 'teaching_id': record['teaching_id'], 'revision': 1}
    prepared = await prepare_training_application(arguments, context, api)
    assert prepared['steps'] == []
    assert prepared['record']['definition']['graph'] == record['definition']['graph']
    assert all(method == 'GET' and payload is None for _, payload, method in calls)
    with pytest.raises(ValueError, match='graph_parameters_fixed'):
        await prepare_training_application({**arguments, 'overrides': {'invented': 1}}, context, api)


def test_graph_visits_and_waiting_are_distinct_public_process_facts(behavior_graph):
    _, _, definition, _ = behavior_graph
    record = {'teaching_id': 'graph-public', 'revision': 1, 'name': '人前互动', 'definition': definition}
    projected = project_transition(record, 'rise')
    observation = {'id': 'vision.hand_gesture', 'event_id': 'fresh-fist',
                   'ts': time.time(), 'values': {'gesture': 'Closed_Fist'}}
    def facts(visit):
        return public_process_facts(training_step_facts(projected, {
            'step_index': 0, 'transition_id': 'physical-rise',
            'training_graph_run_id': 'whole-graph', 'training_transition_id': 'rise',
            'training_graph_visit': visit}, run_id='edge-run', phase='result',
            result={'result': 'ok', 'behavior_graph_waiting': True,
                    'behavior_graph_finished': False, 'training_run_finished': False},
            observation=observation))
    first, second = facts(1), facts(2)
    assert first['source_event_id'] != second['source_event_id']
    assert first['step_id'] != second['step_id']
    assert first['parent_run_id'] == 'whole-graph'
    assert first['training_transition_id'] == 'rise'
    assert first['observation_event_id'] == 'fresh-fist'
    assert first['observation']['gesture'] == 'Closed_Fist'
    assert first['public_result']['behavior_graph_waiting'] is True
    assert first['public_result']['training_run_finished'] is False
