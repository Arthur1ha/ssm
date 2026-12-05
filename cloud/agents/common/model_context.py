"""Bound model working sets without changing checkpoints, receipts or authority."""
from __future__ import annotations

import json
import os
from hashlib import sha256

from langchain_core.messages import AIMessage, ToolMessage, trim_messages
from langchain_core.messages.utils import count_tokens_approximately


class ContextBudgetExceeded(ValueError):
    """Required instructions/current facts cannot fit without losing meaning."""


def input_budget() -> int:
    return max(1024, int(os.getenv('SSM_MODEL_INPUT_TOKENS', '64000')))


def token_count(messages, tools=None) -> int:
    # Conservative for mixed Chinese/JSON. This is an estimate, not provider usage.
    return count_tokens_approximately(messages, tools=tools or None, chars_per_token=2.0)


def prepare_messages(messages, *, tools=None, run_id=''):
    """Only evict old dialogue. Current goals, facts and native tool pairs stay.

    Large receipts are projected by observed_tool_messages before this boundary.
    If protected input alone is oversized, fail before invoking the model rather
    than silently deleting a condition, unknown task identity or current event.
    """
    messages = list(messages)
    budget = input_budget()
    if token_count(messages, tools) <= budget:
        return messages
    history = [message for message in messages
               if message.id and not (run_id and message.id.startswith(run_id + ':'))
               and message.type in {'human', 'ai'} and not message.name
               and not getattr(message, 'tool_calls', None)]
    protected = [message for message in messages if message not in history]
    available = budget - token_count(protected, tools)
    if available < 0:
        raise ContextBudgetExceeded('required_context_exceeds_input_budget')
    kept = trim_messages(history, max_tokens=available, token_counter=token_count,
                         strategy='last', start_on='human', end_on=('human', 'ai'))
    result = [message for message in messages if message not in history or message in kept]
    if token_count(result, tools) > budget:
        raise ContextBudgetExceeded('required_context_exceeds_input_budget')
    return result


def compact_data(value):
    """Explicit preview of large optional detail, never a substitute receipt."""
    if isinstance(value, str) and len(value) > 1200:
        return {'preview': value[:1200], 'context_omitted_chars': len(value) - 1200}
    if isinstance(value, dict):
        return {key: ({'context_omitted': True} if key in {
            'catalog', 'definition', 'graph', 'layout', 'image', 'frame', 'point_cloud', 'raw'
        } and isinstance(item, (dict, list, str)) else compact_data(item))
                for key, item in value.items()}
    if isinstance(value, list):
        # Preserve every nested execution identity/result, even in long batches.
        critical = any(isinstance(item, dict) and any(
            key in item for key in ('result', 'task_id', 'request_id', 'run_id', 'step_id', 'tool_call_id'))
            for item in value)
        if len(value) > 8 and not critical:
            return {'preview': [compact_data(item) for item in value[:8]],
                    'context_omitted_items': len(value) - 8}
        return [compact_data(item) for item in value]
    return value


def fit_tool_pairs(pairs, *, max_tokens=6000):
    """Deduplicate identical queries; retain all effects with original call IDs."""
    selected, seen = [], set()
    for step, call, receipt in reversed(pairs):
        query = (step.get('effectful') is False or
                 (step.get('result') or {}).get('result_kind') == 'query' or
                 step.get('tool') == 'list_training')
        result = step.get('result') or {}
        query = query and result.get('result_kind') != 'validation' and result.get('result') in {'ok', 'accepted'}
        signature = sha256(json.dumps([step.get('tool'), step.get('params'), result],
            sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest() if query else None
        if signature is not None and signature in seen:
            continue
        if signature is not None:
            seen.add(signature)
        selected.append([query, call, receipt])
    selected.reverse()

    def messages():
        return [message for _, call, receipt in selected for message in (call, receipt)]

    # First compact oversized content. Current physical facts and statuses remain
    # in the native result; the explicit marker says optional detail was omitted.
    for index, (query, call, receipt) in enumerate(selected):
        if token_count(messages()) <= max_tokens:
            break
        if token_count([call, receipt]) <= 600:
            continue
        args = call.tool_calls[0]['args']
        projected = compact_data(json.loads(receipt.content))
        projected['context_projection'] = {
            'detail_omitted': True, 'tool_call_id': receipt.tool_call_id,
            'instruction': '仅为模型输入预览，原始调用和回执仍保留；不得将省略内容当作完成或新授权。'}
        # Large authoring arguments are past calls, not instructions to execute.
        # Keep identifying arguments and mark omitted detail in message content.
        if token_count([call]) > 1000:
            args = {key: value for key, value in args.items() if key not in {'behaviors', 'policies', 'definition'}}
            call = AIMessage(content='历史调用的大型教导参数已省略；原目标和字段校验反馈仍有效。',
                tool_calls=[{**call.tool_calls[0], 'args': args}])
        selected[index] = [query, call, ToolMessage(name=receipt.name,
            tool_call_id=receipt.tool_call_id, content=json.dumps(projected, ensure_ascii=False, default=str))]
    # Old query pairs can leave the working set together. Never delete one side
    # of a pair, the latest query, or an effect/validation/unknown result.
    latest_query = next((item for item in reversed(selected) if item[0]), None)
    for item in list(selected):
        if token_count(messages()) <= max_tokens:
            break
        if item[0] and item is not latest_query:
            selected.remove(item)
    return messages()
