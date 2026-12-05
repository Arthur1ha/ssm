"""Both role Graphs consume an active behavior event before global rules."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud.agents.common.run_index import FileRunIndex
from cloud.agents.common.training import graph_runtime
from cloud.peers.training_event_checks import isolated, teachings, message, LAMP, DOG  # noqa: F401
from cloud.peers.turns import peer_message_event
from cloud.space.execution import ExecutionContext


@pytest.mark.parametrize('role', [LAMP, DOG])
@pytest.mark.parametrize('outcome', ['ok', 'blocked'])
def test_peer_event_resumes_original_behavior_without_global_rule_fallback(teachings, monkeypatch, role, outcome):
    from cloud.agents.go2 import graph as dog_graph
    from cloud.agents.lamp import graph as lamp_graph
    from cloud.agents.go2.run_view import Go2RunView

    cards, records = teachings
    incoming = message(sender=DOG if role == LAMP else LAMP, target=role)
    context = ExecutionContext('peer_graph_event', 'visitor', False, origin_kind='agent_autonomous',
        expires_at=int(incoming['deadline']), trigger_event=peer_message_event(incoming))
    prepared = {'record': records[role], 'unit_id': role}
    intent = {'matched': True, 'event': context.trigger_event}
    calls = []
    monkeypatch.setattr(FileRunIndex, 'active_behavior', lambda *_a, **_k: {'thread_id': 'active-graph'})
    monkeypatch.setattr(graph_runtime, 'active_event_intent', lambda *_a, **_k: intent)
    monkeypatch.setattr(graph_runtime, 'prepare_event_resume', lambda found, incoming: (prepared, context, 'original-graph-run'))
    def unexpected_policy(*_a, **_k):
        raise AssertionError('An internal event cannot also start a global response policy')
    monkeypatch.setattr('cloud.agents.common.training.responses.service.list_policies', unexpected_policy)

    async def execute_behavior(found, trusted, **kwargs):
        calls.append((found, trusted, kwargs))
        return {'result': outcome, 'status': 'waiting', 'behavior_graph_waiting': True}

    async def runner(run, **kwargs):
        assert kwargs['initial_tool'] == ('continue_behavior_event', {})
        assert 'continue_behavior_event' in kwargs['tool_schemas']
        result = await kwargs['execute']('continue_behavior_event', {}, 'resume')
        assert result['result'] == outcome and result['final'] is True
        run.steps = [{'step_id': 'resume', 'tool': 'continue_behavior_event', 'params': {}, 'result': result}]
        run.status, run.reply_ready, run.response = outcome, True, ''
        return run

    if role == LAMP:
        monkeypatch.setattr(lamp_graph, 'capture_lamp_baseline', lambda *_a, **_k: None)
        monkeypatch.setattr(lamp_graph, 'run_role_graph', runner)
        monkeypatch.setattr(lamp_graph, 'pin_completed_run', lambda *_a, **_k: {})
        monkeypatch.setattr('cloud.agents.lamp.workflows.runtime.run_training_behavior', execute_behavior)
        monkeypatch.setattr(lamp_graph.cards, 'get_registry', lambda: SimpleNamespace(get_card=lambda _unit: cards[LAMP]))
        state = SimpleNamespace(actuator_snapshot=lambda: {LAMP: {'state': {'ism': 'OFF'}}})
        result = lamp_graph.run_lamp_loop(SimpleNamespace(_llm=object(), _state=state),
            incoming['content'], role, context, Mock(), run_id=incoming['message_id'])
    else:
        view = Go2RunView()
        monkeypatch.setattr(view, 'pin', lambda *_a: None)
        monkeypatch.setattr(dog_graph, '_view', view)
        monkeypatch.setattr(dog_graph, 'go2', SimpleNamespace(is_connected=True,
            state_snapshot=lambda: {'body_state': 'standing'}))
        monkeypatch.setattr(dog_graph, 'runtime_for', lambda *_a: None)
        monkeypatch.setattr(dog_graph, 'get_text_llm', lambda: object())
        monkeypatch.setattr(dog_graph, 'run_role_graph', runner)
        monkeypatch.setattr('cloud.go2.service.run_training_behavior', execute_behavior)
        result = asyncio.run(dog_graph.run_go2_loop(context.session_id, incoming['content'],
            context=context, run_id=incoming['message_id'], publish_reply=False))
    assert len(calls) == 1 and calls[0][2]['run_id'] == 'original-graph-run'
    assert result['result'] == outcome
    assert result['behavior_graph_waiting'] is True
