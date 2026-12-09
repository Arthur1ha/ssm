"""Progressive reads retain complete data without size or retention quotas."""

from copy import deepcopy
import json
import time

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_to_dict

from cloud.agents.common.check_fixtures import JsonReplyModel
from cloud.agents.common.checkpoint import FileCheckpointSaver
from cloud.agents.common.context_disclosure import READ_CONTEXT_TOOL, read_run_context, step_index
from cloud.agents.common.effects import FileEffectLedger
from cloud.agents.common.messages import progressive_tool_messages, reply_messages, role_messages
from cloud.agents.common.runner import GraphRun, run_role_graph


def step(identity, *, turn=0, text="", tool="query"):
    return {"step_id": identity, "tool_call_id": identity, "tool": tool,
            "model_turn": turn, "effectful": False, "dispatch_status": "observed",
            "params": {}, "result": {"result": "ok", "raw": text}}


def index_from(messages):
    return next(data["run_context"] for message in messages if message.name == "context"
                for data in [json.loads(message.content.split("\n", 1)[1])]
                if "run_context" in data)


def test_fresh_batch_is_complete_regardless_of_receipt_count_or_size():
    entries = [step("old", turn=1, text="旧详情")]
    entries.extend(step(str(i), turn=2, text="重要观察" * 10000) for i in range(6))
    original = deepcopy(entries)
    messages, disclosed = progressive_tool_messages(entries, execution_turn=2)
    receipts = [message for message in messages if isinstance(message, ToolMessage)]
    assert disclosed and len(receipts) == 6
    assert all(json.loads(receipt.content) == source["result"]
               for receipt, source in zip(receipts, entries[1:]))
    assert len(index_from(messages)["steps"]) == 7
    assert entries == original


def test_index_preserves_all_identities_fields_and_long_outcome_values():
    entries = [step(str(i), turn=i) for i in range(101)]
    entries[0]["result"].update(result="unknown", task_id="original", message="重要原因" * 3000)
    entries[0]["params"] = {"参数" + str(i): i for i in range(30)}
    messages, _ = progressive_tool_messages(entries, execution_turn=100)
    index = index_from(messages)
    assert len(index["steps"]) == len(entries)
    assert index["unconfirmed_steps"][0]["step_id"] == "0"
    assert index["steps"][0]["result"]["message"] == entries[0]["result"]["message"]
    assert step_index(entries[0])["detail_refs"]["params"]["fields"] == list(entries[0]["params"])


def test_training_query_findings_keep_scope_and_ownership_after_later_queries():
    found = step('found', turn=1, tool='list_training')
    found['result'] = {'result': 'ok', 'unit_id': 'go2', 'space_id': 'main', 'cursor': 12,
        'behaviors': [{'unit_id': 'go2', 'teaching_id': f'greeting-{i}', 'name': '迎宾',
                       'revision': 2, 'executable': False,
                       'execution_reasons': [{'code': 'awaiting_load'}],
                       'definition': {'origins': ['user_delegated', 'agent_autonomous'],
                                      'steps': [{'transition_ids': ['hello']}]}}
                      for i in range(25)],
        'context_page': {'detail': 'full', 'missing_ids': {}, 'has_more': {'behaviors': False}},
        'catalog': {'event_sources': [{'unit_id': 'lamp', 'executions': [{
            'execution_kind': 'task',
            'execution_id': 'purple-response', 'name': '迎宾时亮紫灯', 'revision': 1}]}]}}
    missing = step('missing', turn=2, tool='list_training')
    missing['result'] = {'result': 'ok', 'unit_id': 'go2', 'space_id': 'main', 'cursor': 13,
        'boards': [], 'context_page': {'detail': 'full',
            'missing_ids': {'boards': ['purple-response']}, 'has_more': {'boards': False}}}
    latest = step('latest', turn=3)
    entries = [found, missing, latest]
    before = deepcopy(entries)
    messages, _ = progressive_tool_messages(entries, execution_turn=3)
    conclusions = index_from(messages)['steps']
    query = conclusions[0]['query']
    assert (query['unit_id'], query['space_id'], query['cursor']) == ('go2', 'main', 12)
    assert len(query['found']) == 25
    greeting = query['found'][0]
    assert (greeting['unit_id'], greeting['teaching_id'], greeting['revision']) == ('go2', 'greeting-0', 2)
    assert greeting['executable'] is False
    assert greeting['execution_reasons'] == [{'code': 'awaiting_load'}]
    source, = query['event_sources'][0]['executions']
    assert (source['unit_id'], source['space_id'], source['execution_id']) == ('lamp', 'main', 'purple-response')
    absent = conclusions[1]['query']
    assert absent['unit_id'] == 'go2' and absent['cursor'] == 13
    assert absent['context_page']['missing_ids'] == {'boards': ['purple-response']}
    detail = read_run_context(entries, {'step_id': 'found', 'pointer': '/behaviors/0/definition'})
    assert json.loads(detail['chunk']) == found['result']['behaviors'][0]['definition']
    assert entries == before


def test_detail_reads_are_complete_by_default_and_pagination_has_no_local_ceiling():
    entries = [step("source", text="重要事实😀" * 50000)]
    full = read_run_context(entries, {"step_id": "source", "pointer": "/raw"})
    assert not full["has_more"] and json.loads(full["chunk"]) == entries[0]["result"]["raw"]
    first = read_run_context(entries, {"step_id": "source", "pointer": "/raw", "limit": 10000})
    rest = read_run_context(entries, {"step_id": "source", "pointer": "/raw", "offset": first["next_offset"]})
    assert len(first["chunk"]) == 10000 and first["has_more"]
    assert first["source_sha256"] == rest["source_sha256"]
    assert json.loads(first["chunk"] + rest["chunk"]) == entries[0]["result"]["raw"]


def test_index_reads_can_return_all_steps_or_the_requested_page():
    entries = [step(str(i)) for i in range(101)]
    assert len(read_run_context(entries, {})["steps"]) == 101
    page = read_run_context(entries, {"offset": 1, "limit": 80})
    assert len(page["steps"]) == 80 and page["next_offset"] == 81
    assert page["has_more"]


def test_explicitly_read_pages_are_not_evicted_after_three_reads():
    entries = [step("source", text="完整资料" * 20000)]
    for number in range(10):
        arguments = {"step_id": "source", "pointer": "/raw", "offset": number * 5000, "limit": 5000}
        entries.append({**step(f"read-{number}", turn=number + 1, tool=READ_CONTEXT_TOOL),
                        "params": arguments, "result": read_run_context(entries, arguments)})
    entries.append(step("new-observation", turn=11, text="更新的真实观察"))
    messages, _ = progressive_tool_messages(entries, execution_turn=11)
    receipts = [message for message in messages if isinstance(message, ToolMessage)]
    assert [receipt.tool_call_id for receipt in receipts] == [*[f"read-{n}" for n in range(10)], "new-observation"]
    assert all(json.loads(receipt.content) == source["result"]
               for receipt, source in zip(receipts, entries[1:]))


def test_field_reads_validate_exact_source_and_escaped_pointer():
    entries = [step("source")]
    entries[0]["result"]["a/b"] = {"~key": [False, {"value": "原始值"}]}
    result = read_run_context(entries, {"step_id": "source", "pointer": "/a~1b/~0key/1"})
    assert json.loads(result["chunk"]) == {"value": "原始值"}
    assert read_run_context(entries, {"step_id": "another-run"})["error"] == "context_step_not_found"
    for pointer in ("raw", "/raw/~", "/absent"):
        assert read_run_context(entries, {"step_id": "source", "pointer": pointer})["error"] == "context_field_not_found"


def test_large_dialogue_and_closing_are_not_removed_by_byte_size():
    history = [HumanMessage(content="旧请求" * 20000, id="old:user"),
               AIMessage(content="旧回答" * 20000, id="old:assistant")]
    run = GraphRun("new", "session", "保留原目标", time.time() + 60, agent_id="go2",
                   steps=[step("fresh", text="本次真实回执" * 30000)],
                   dialogue_history=messages_to_dict(history))
    messages = reply_messages("必要职责" * 30000, run)
    assert all(message.content in [item.content for item in messages] for message in history)
    assert any(message.content == run.goal for message in messages)
    receipt = next(message for message in messages if isinstance(message, ToolMessage))
    assert json.loads(receipt.content) == run.steps[0]["result"]


async def test_context_reader_returns_full_requested_data_without_dispatching_again(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud.agents.common.runner.emit_agent_event", lambda *a, **k: None)
    initial = step("source", text="重要原始资料" * 30000)
    run = GraphRun("read", "session", "读取原记录", time.time() + 60, agent_id="go2", steps=[initial])
    seen = []

    class Model(JsonReplyModel):
        def bind_tools(self, tools, **kwargs):
            self.names = {tool["function"]["name"] for tool in tools}
            return self

        async def ainvoke(self, messages):
            seen.append(messages)
            assert READ_CONTEXT_TOOL in self.names
            if len(seen) == 1:
                return AIMessage(content="", tool_calls=[{"id": "read-source", "name": READ_CONTEXT_TOOL,
                    "args": {"step_id": "source", "pointer": "/raw"}}])
            receipt = next(message for message in messages if isinstance(message, ToolMessage))
            result = json.loads(receipt.content)
            assert not result["has_more"] and json.loads(result["chunk"]) == initial["result"]["raw"]
            return AIMessage(content="已读取完整记录。")

    await run_role_graph(run, model=Model(), tool_schemas={},
        build_messages=lambda current: role_messages("读取确切来源", current.goal),
        execute=lambda *a: pytest.fail("A history read must not dispatch another action"),
        checkpointer=FileCheckpointSaver(tmp_path / "checkpoints"),
        effect_ledger=FileEffectLedger(tmp_path / "effects"))
    assert run.status == "ok" and len(run.steps) == 2
    assert run.steps[0] == initial
    assert run.steps[1]["effectful"] is False


@pytest.mark.parametrize("role", ["steward", "lamp", "go2"])
async def test_large_native_text_request_reaches_transport_unchanged(role, monkeypatch):
    from cloud.agents.common import models

    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://disclosure.test/v1")
    content = "必须完整保留的本轮要求" * 10000
    received = []

    def respond(request):
        payload = json.loads(request.content)
        received.append(payload)
        assert payload["messages"][-1]["content"] == content
        return httpx.Response(200, json={"id": "test", "object": "chat.completion", "created": 1,
            "model": payload["model"], "choices": [{"index": 0,
                "message": {"role": "assistant", "content": "已读取完整请求。"}, "finish_reason": "stop"}]})

    real_client = models.httpx.AsyncClient

    class LocalClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(models.httpx, "AsyncClient", LocalClient)
    async with models.async_model_clients():
        result = await models.get_text_model(role).ainvoke(content)
    assert result.content == "已读取完整请求。" and len(received) == 1
