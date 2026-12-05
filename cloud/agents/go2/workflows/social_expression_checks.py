"""Social reply emotion remains metadata and cannot implicitly execute behaviors."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.go2.workflows.social import build_social_graph
from cloud.peers.go2_social_invitation_checks import social_bus


class Model:
    def __init__(self, **changes):
        self.decision = {'decision': 'send_message', 'target': 'lamp', 'content': '真开心！',
                         'emotion': 'happy', **changes}
    def with_structured_output(self, *_args, **_kwargs):
        return self
    async def ainvoke(self, _messages):
        return self.decision


def state():
    return {'run_id': 'social-expression', 'activity_id': 'act_test', 'active': True,
            'connected': True, 'opportunity': {'event_ids': ['new-observation']},
            'peers': [{'unit_id': 'lamp'}],
            'playable_games': [{'target': 'lamp', 'game_id': 'color_hunt'}]}


@pytest.mark.asyncio
@pytest.mark.parametrize('delivery', ['accepted', 'ok', 'unknown', 'rejected'])
async def test_emotional_social_message_retains_delivery_result_without_physical_expression(tmp_path, monkeypatch, delivery):
    monkeypatch.setattr('cloud.agents.go2.workflows.social.agent_names', lambda: {})
    sent = AsyncMock(return_value={'result': delivery})
    graph = build_social_graph(Model(), profile_loader=lambda: {'prompt': '小狗', 'traits': {'extraversion': 70}},
        can_send=lambda *_: True, send_message=sent, effect_ledger=FileEffectLedger(tmp_path / 'effects'))
    first = await graph.ainvoke(state())
    second = await graph.ainvoke(state())
    assert first['status'] == second['status'] == delivery
    assert first['decision']['emotion'] == 'happy'
    assert 'expression' not in first and 'expression' not in second
    sent.assert_awaited_once()


@pytest.mark.asyncio
async def test_uncertain_social_delivery_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr('cloud.agents.go2.workflows.social.agent_names', lambda: {})
    ledger = FileEffectLedger(tmp_path / 'effects')
    ledger.reserve('go2', 'go2:social:social-expression', 'social-expression', 'send_message',
                   'send_message', {'target': 'lamp', 'content': '真开心！', 'interaction_kind': 'message',
                                    'game_id': None, 'emotion': 'happy'})
    # A fresh message intent with a different identity is rejected, never replayed.
    sent = AsyncMock(side_effect=AssertionError('uncertain delivery must not repeat'))
    graph = build_social_graph(Model(), profile_loader=lambda: {'prompt': '小狗', 'traits': {'extraversion': 70}},
        can_send=lambda *_: True, send_message=sent, effect_ledger=ledger)
    result = await graph.ainvoke(state())
    assert result['status'] in {'unknown', 'rejected'}
    sent.assert_not_awaited()


def test_drive_social_reply_emotion_does_not_prepare_or_dispatch_behavior(social_bus, monkeypatch):
    from cloud.go2.mode import free_explore
    h = social_bus
    runtime = SimpleNamespace(data={'epoch': 'body-epoch', 'autonomy_mode': 'free_explore'},
                              active_reason=lambda: None)
    monkeypatch.setattr(free_explore, 'runtime_for', lambda _: runtime)
    monkeypatch.setattr(free_explore, 'get_text_llm', lambda: Model(target='esp32_desk_led'))
    prepare = AsyncMock(side_effect=AssertionError('reply emotion cannot choose a behavior'))
    behavior = AsyncMock(side_effect=AssertionError('reply emotion cannot execute a behavior'))
    monkeypatch.setattr('cloud.agents.common.training.tools.prepare_training_application', prepare)
    monkeypatch.setattr('cloud.go2.service.run_training_behavior', behavior)
    asyncio.run(h.drive._evaluate_social())
    assert len(h.sent) == 1
    prepare.assert_not_awaited()
    behavior.assert_not_awaited()
