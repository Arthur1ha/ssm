"""Explicit simulation of a response choice; no dispatch or execution context."""
from copy import deepcopy
import asyncio
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import Field, StrictStr

from cloud.api.auth import require_admin_csrf
from cloud.api.response_policies import _invoke
from cloud.agents.common.models import async_model_clients
from cloud.agents.common.runner import invoke_blocking
from cloud.agents.common.training import service as training, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.colors import COLOR_MATCHING
from cloud.agents.common.training.models import CapabilityHash, Identifier, StrictModel
from cloud.agents.common.training.responses.models import ResponseDefinition
from cloud.agents.common.training.responses.runtime import prepare_response, insufficient
from cloud.agents.common.training.responses.validation import ResponsePolicyError, validate_policy_definition

router = APIRouter(tags=['response-policies'])


class PreviewRequest(StrictModel):
    unit_id: Identifier
    capability_hash: CapabilityHash
    definition: ResponseDefinition
    context_text: StrictStr = Field(default='', max_length=4000)


def _preview_state(card):
    """Read existing telemetry only; never connect, load or prepare hardware."""
    if card.get('agent_type') == 'robot':
        from cloud.go2.connection import go2
        state = go2.state_snapshot()
        return {'state': state, 'state_fresh': bool(go2.is_connected)
                and state.get('body_telemetry_fresh') is True}
    state = deepcopy(card.get('state') or {})
    from cloud.space.freshness import state_validity
    online = card.get("online") is True
    fresh = online and state_validity(state, time.time(), online=online)["status"] == "current"
    return {'state': state, 'state_fresh': fresh}


def _preview_space(unit_id):
    from cloud.cards.registry import get_registry
    from cloud.esp32.service import get_agent
    from cloud.space.context import get_space_context
    registry = get_registry()
    agent = get_agent()
    if agent is not None and getattr(agent, '_state', None) is not None:
        return get_space_context(unit_id, state=agent._state, registry=registry)
    snapshots = {key: {'state': card.get('state') or {}}
                 for key, card in registry.get_all_cards().items()}
    state = SimpleNamespace(sensor_snapshot=lambda: {}, actuator_snapshot=lambda: snapshots)
    return get_space_context(unit_id, state=state, registry=registry)


def _simulation_event(policy, now, context_text):
    trigger = policy['definition']['trigger']
    if trigger['event_id'] == 'system.timer':
        from cloud.agents.common.training.timers import timer_due, timer_event
        due = timer_due(policy, after=now)
        if due is None:
            raise ResponsePolicyError('timer_time_must_be_future')
        return {**timer_event(policy, due), 'simulation': True}, due
    values = deepcopy(trigger['where'])
    source = values.pop('source_unit_id', policy['unit_id'])
    color = values.pop('color', None)
    if color:
        swatch = next(item['swatch'] for item in COLOR_MATCHING['colors'] if item['id'] == color)
        rgb = dict(zip(('r', 'g', 'b'), (int(swatch[index:index + 2], 16) for index in (1, 3, 5))))
        if trigger['event_id'] in {'device.action_started', 'device.action_completed'}:
            values.setdefault('params', {}).update(rgb)
        else:
            values.update(rgb)
    if trigger['event_id'] == 'peer.message':
        values['content'] = context_text
    return {'id': trigger['event_id'], 'event_id': 'preview_' + uuid4().hex,
            'source_unit_id': source, 'ts': now, 'deadline': now + 45,
            'values': values, 'simulation': True, 'causal_chain': []}, now


def _prepare(request, session):
    training._session(session, admin=True)
    card = training._target(request['unit_id'], session['space_id'])
    catalog = catalog_for(card)
    if catalog['hash'] != request['capability_hash']:
        raise ResponsePolicyError('capability_changed', 409)
    records = store.list_records(request['unit_id'], space_id=session['space_id'])
    definition = validate_policy_definition(request['definition'], records, catalog)
    now = time.time()
    policy = {'policy_id': 'preview', 'revision': 1, 'name': '未保存策略测试',
              'unit_id': request['unit_id'], 'space_id': session['space_id'],
              'desired_status': 'enabled', 'capability_hash': catalog['hash'],
              'definition': definition, 'created_at': now, 'updated_at': now}
    event, simulated_at = _simulation_event(policy, now, request['context_text'])
    facts = _preview_state(card)
    space = _preview_space(request['unit_id'])
    space['simulation_context'] = {'text': request['context_text'],
        'source': 'user_test_input', 'simulation': True,
        'note': '仅本次模拟采用此情境；设备状态取当前快照作为测试参考，不证明未来状态或身份。'}
    response = prepare_response(event, [policy], records, catalog, facts, now=simulated_at)
    return card, policy, response, event, space, facts


async def _select(card, policy, candidates, event, space, state):
    if card.get('agent_type') == 'robot':
        from cloud.agents.go2.workflows.free_explore import select_response
        return await select_response(policy, candidates, event, space, state)
    if card.get('agent_type') == 'actuator':
        from cloud.agents.lamp.workflows.reactive import select_response
        return await invoke_blocking(select_response, policy, candidates, event, space, state)
    return insufficient('response_role_unavailable')


@router.post('/api/response-policies/preview')
async def preview_response(request: PreviewRequest, session: dict = Depends(require_admin_csrf)):
    card, policy, response, event, space, facts = await invoke_blocking(
        _invoke, _prepare, request.model_dump(), session)
    decision = response.get('decision')
    if decision is None:
        async with async_model_clients():
            try:
                decision = await asyncio.wait_for(_select(card, policy, response['candidates'],
                    event, space, facts['state']), timeout=40)
            except asyncio.TimeoutError:
                decision = insufficient('response_judgment_timeout')
    return {'simulation': True, 'executed': False, 'decision': decision,
            'candidates': [{'teaching_id': item['teaching_id'], 'revision': item['revision'],
                            'name': item['name']} for item in response['candidates']],
            'unavailable': response.get('unavailable', []),
            'event': event, 'state_basis': 'current_snapshot_for_simulation'}
