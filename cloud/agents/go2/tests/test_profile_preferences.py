"""Saved preferences reach original decision paths without replacing live gates.

Models below only record input or return an explicit fixture response; they do
not claim that a real model must choose a particular action from a preference.
"""

from copy import deepcopy
import json
import time

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from cloud.agents.common.runner import GraphRun
from cloud.space.execution import ExecutionContext, use_context
from cloud.personality.preferences import AUTONOMY_SPECS
from .test_context_consistency import contexts, core_context, PROFILES


def configured(role):
    profile = deepcopy(PROFILES[role])
    profile.update(motivations={"cooperation": "high"},
        motivation_specs={"cooperation": {"label": "协作", "description": "当前活动内协作"}},
        autonomy_preferences={"sharing": "reserved", "interruption": "quiet"},
        autonomy_specs=deepcopy(AUTONOMY_SPECS))
    return profile


@pytest.mark.parametrize("role", ["go2", "lamp", "steward"])
def test_all_chat_builders_use_same_configured_identity(contexts, monkeypatch, role):
    go2, lamp, steward, agent, _ = contexts
    module = {"go2": go2, "lamp": lamp, "steward": steward}[role]
    profile = configured(role)
    monkeypatch.setattr(module, "get_profile", lambda: deepcopy(profile))
    run = GraphRun("pref-chat", "same-session", "请简短打招呼", time.time() + 30)
    trusted = ExecutionContext("same-session", "visitor", False)
    if role == "go2":
        messages = module.build_messages(run, execution_context=trusted)
    elif role == "lamp":
        messages = module.decision_messages(run, agent=agent, unit_id="esp32_desk_led",
                                            execution_context=trusted)
    else:
        messages = module.build_messages(run, execution_context=trusted)
    assert core_context(messages)["identity"] == profile
    assert messages[-1].content == run.goal
    assert "identity.motivations" in messages[0].content
    assert "不抑制明确请求" in messages[0].content
    assert trusted.actor == "visitor" and trusted.persist is False


async def test_original_activity_graph_reads_updated_preferences_and_preserves_interrupt_gate(contexts):
    from cloud.agents.go2.workflows.free_explore import build_motivation_graph

    _, _, _, _, space = contexts
    profile = configured("go2")
    seen = []

    class Model:
        def with_structured_output(self, *_args, **_kwargs): return self
        async def ainvoke(self, messages):
            seen.append(core_context(messages)["identity"])
            return {"action": "wait", "reason": "本轮没有必要动作"}

    graph = build_motivation_graph(profile_loader=lambda: deepcopy(profile), model=Model(),
                                    checkpointer=InMemorySaver())
    state = {"connected": True, "pending_event": {"kind": "activity_started", "activity_id": "act"},
             "activity_request": {"activity_id": "act", "content": "自由活动"},
             "space_summary": json.dumps(space)}
    trusted = ExecutionContext("activity", "visitor", False, origin_kind="agent_autonomous")
    with use_context(trusted):
        first = await graph.ainvoke(state, {"configurable": {"thread_id": "pref-first"}})
        profile["motivations"]["cooperation"] = "low"
        profile["autonomy_preferences"]["sharing"] = "proactive"
        second = await graph.ainvoke(state, {"configurable": {"thread_id": "pref-second"}})
        blocked = await graph.ainvoke({**state, "interrupted": True},
                                       {"configurable": {"thread_id": "pref-blocked"}})
    assert len(seen) == 2
    assert seen[0]["motivations"]["cooperation"] == "high"
    assert seen[1]["motivations"]["cooperation"] == "low"
    assert seen[0]["autonomy_preferences"]["sharing"] == "reserved"
    assert seen[1]["autonomy_preferences"]["sharing"] == "proactive"
    assert first["next_action"] == second["next_action"] == "wait"
    assert blocked["next_action"] == "none" and blocked["task_stage"] == "blocked"
    assert trusted.actor == "visitor" and trusted.persist is False


def test_reactive_lamp_keeps_lighting_gate_with_preferences(contexts, monkeypatch):
    from cloud.agents.lamp.workflows.reactive import _prompt

    _, _, _, agent, _ = contexts
    profile = configured("lamp")
    monkeypatch.setattr("cloud.agents.lamp.personality.profile.get_profile", lambda: deepcopy(profile))
    messages = _prompt(agent, {"sense": {"lighting_eligible": False}, "steps": []})
    assert core_context(messages)["identity"] == profile
    assert "只有 lighting_eligible 为 true" in messages[0].content
    assert "不能使 lighting_eligible 从 false 变为 true" in messages[0].content


@pytest.mark.parametrize("role", ["go2", "lamp"])
async def test_fixed_response_does_not_infer_from_motivation_preferences(contexts, role):
    from cloud.agents.go2.workflows import free_explore
    from cloud.agents.lamp.workflows import reactive

    _, _, _, agent, space = contexts

    class UnexpectedModel:
        def with_structured_output(self, *_args, **_kwargs):
            raise AssertionError("A fixed response must not invoke a model")

    args = ({"definition": {"mode": "fixed"}}, [{"teaching_id": "fixed-behavior"}],
            {"id": "peer.message"}, space, {})
    if role == "go2":
        result = await free_explore.select_response(*args, model=UnexpectedModel(), profile=configured(role))
    else:
        result = reactive.select_response(*args, model=UnexpectedModel(), agent=agent)
    assert result == {"choice": "select", "teaching_id": "fixed-behavior",
                      "reason": "response_fixed", "evidence_refs": []}
