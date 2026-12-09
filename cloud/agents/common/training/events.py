"""Shared-event declarations and trusted provenance for existing role graphs.

No event queue or device state is stored here. Source options are a bounded
projection of the same space Cards already used by shared context.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import math

from cloud.agents.common.training.colors import COLOR_IDS, color_category


DEVICE_EVENT_IDS = frozenset({
    'device.state_changed', 'device.parameter_changed',
    'device.action_started', 'device.action_completed', 'peer.message',
})
SHARED_EVENT_IDS = DEVICE_EVENT_IDS | {'system.timer'}
COLOR_EVENT_IDS = frozenset({'device.parameter_changed', 'device.action_started', 'device.action_completed'})

SHARED_EVENTS = [
    {'id': 'device.state_changed', 'name': '状态变化',
     'fields': {'source_unit_id': 'string', 'state_field': 'string', 'value': 'string'}},
    {'id': 'device.parameter_changed', 'name': '参数变化',
     'fields': {'source_unit_id': 'string', 'parameter': 'string',
                'r': 'integer', 'g': 'integer', 'b': 'integer', 'brightness': 'integer', 'color': 'string'}},
    {'id': 'device.action_started', 'name': '动作开始',
     'fields': {'source_unit_id': 'string', 'action': 'string', 'params': 'object', 'color': 'string'}},
    {'id': 'device.action_completed', 'name': '动作完成',
     'fields': {'source_unit_id': 'string', 'action': 'string', 'params': 'object', 'color': 'string'}},
    {'id': 'peer.message', 'name': '收到消息', 'fields': {'source_unit_id': 'string'}},
]

_cause = ContextVar('ssm_training_event_cause', default=None)
_OCCURRENCE_KEYS = ('id', 'event_id', 'source_unit_id', 'ts', 'deadline', 'values',
                    'source_epoch', 'source_revision', 'source_request_id',
                    'goal_revision', 'root_event_id', 'parent_event_id',
                    'target_unit_id', 'teaching_id', 'teaching_revision', 'due_at',
                    'response_policy_id', 'response_policy_revision', 'session_id',
                    'requested_transition_id')


def event_cause(event, *, unit_id=None, action=None, params=None):
    """Copy bounded trusted provenance without recursively retaining parents."""
    if not isinstance(event, dict) or not event.get('event_id'):
        return None
    result = {key: deepcopy(event[key]) for key in _OCCURRENCE_KEYS if key in event}
    result.setdefault('root_event_id', event['event_id'])
    chain = event.get('causal_chain') or []
    if not isinstance(chain, list) or len(chain) > 64:
        raise ValueError('invalid_event_causal_chain')
    effects = []
    for effect in chain:
        if (not isinstance(effect, dict) or not isinstance(effect.get('unit_id'), str)
                or not isinstance(effect.get('action'), str)
                or not isinstance(effect.get('params'), dict)):
            raise ValueError('invalid_event_causal_chain')
        effects.append({key: deepcopy(effect[key]) for key in ('unit_id', 'action', 'params')})
    if unit_id is not None:
        if not isinstance(unit_id, str) or not isinstance(action, str) or not isinstance(params, dict):
            raise ValueError('invalid_event_effect')
        if len(effects) >= 64:
            raise ValueError('event_causal_chain_limit')
        effects.append({'unit_id': unit_id, 'action': action, 'params': deepcopy(params)})
    result['causal_chain'] = effects
    return result


def current_training_event():
    return deepcopy(_cause.get())


def effective_action_params(card, action, params, state):
    """Resolve declared/default lamp output for identity, never change dispatch."""
    schema = next((skill.get('params_schema') or {} for skill in card.get('skills', [])
                   if (skill.get('invoke') or {}).get('action') == action), {})
    properties = schema.get('properties') or {}
    effective = {key: deepcopy(spec['default']) for key, spec in properties.items() if 'default' in spec}
    effective.update(deepcopy(params))
    lighting = all(channel in properties for channel in ('r', 'g', 'b'))
    if lighting and action == 'BLINK':
        from edge.lamp_contract import BLINK_DEFAULT
        for channel in ('r', 'g', 'b'):
            effective.setdefault(channel, 255)
        effective.setdefault('count', BLINK_DEFAULT)
    elif lighting and action == 'SET_STEADY':
        previous = (state or {}).get('last_on') or {}
        for key in ('r', 'g', 'b', 'brightness'):
            if key in effective:
                continue
            value = previous.get(key)
            if value is None and (state or {}).get('ism') == 'ON':
                value = state.get(key)
            if type(value) is not int:
                raise ValueError('effective_lighting_parameters_unknown')
            effective[key] = value
    return effective


def repeated_event_effect(event, unit_id, action, effective_params):
    """Compare automatic ancestor effects; explicitly ordered steps are separate."""
    cause = event_cause(event)
    return bool(cause and any(effect['unit_id'] == unit_id and effect['action'] == action
                             and effect['params'] == effective_params
                             for effect in cause['causal_chain']))


@contextmanager
def training_event_scope(event, *, unit_id=None, action=None, params=None):
    cause = event_cause(event, unit_id=unit_id, action=action, params=params)
    token = _cause.set(cause)
    try:
        yield cause
    finally:
        _cause.reset(token)


def event_sources_for(target, cards=None):
    """Project source declarations; online state and names never affect hashes."""
    if cards is None:
        from cloud.cards.registry import get_registry
        from cloud.space.registry import get_space_cards, get_space_registry
        registered = get_registry().get_all_cards()
        cards = get_space_cards(registered, get_space_registry())
        # Shared peer context also includes registered internal decision roles.
        cards.update({unit_id: card for unit_id, card in registered.items()
                      if card.get('agent_type') == 'decision'})
    values = cards.values() if isinstance(cards, dict) else cards
    sources = []
    for card in sorted(values, key=lambda item: item.get('unit_id', '')):
        if card.get('unit_id') == target.get('unit_id') or card.get('agent_type') == 'sensor':
            continue
        machine = card.get('state_machine') or {}
        regions = machine.get('regions') or []
        state_fields = {}
        for region in regions:
            transient = {edge['src'] for edge in region.get('transitions', [])
                         if edge.get('trigger') == 'action_completed'}
            states = [value for value in region.get('states', []) if value not in transient]
            if region.get('state_field') and states:
                state_fields[region['state_field']] = {
                    'label': region.get('label', region['state_field']), 'enum': states,
                    'labels': {value: (region.get('views', {}).get(value) or {}).get('label', value)
                               for value in states}}
        skills = {skill.get('invoke', {}).get('action'): skill.get('params_schema') or {}
                  for skill in card.get('skills', [])}
        parameters = {}
        for schema in skills.values():
            properties = schema.get('properties') or {}
            if all(channel in properties for channel in ('r', 'g', 'b')):
                parameters['color'] = {'channels': ['r', 'g', 'b'], 'minimum': 0, 'maximum': 255}
            if 'brightness' in properties:
                parameters['brightness'] = {'minimum': 0,
                                             'maximum': properties['brightness'].get('maximum', 255)}
        actions = {}
        for region in regions:
            for edge in region.get('transitions', []):
                action = edge.get('action')
                if not action or edge.get('safety') or edge.get('skill_id'):
                    continue
                observed = bool(machine.get('execution_field') and edge.get('completion') == 'joint_posture')
                mqtt_receipts = bool((card.get('transport') or {}).get('kind') == 'mqtt'
                                     and (card.get('transport') or {}).get('task_topic'))
                if not observed and not mqtt_receipts:
                    continue
                schema = deepcopy(skills.get(action) or {
                    'type': 'object', 'properties': {}, 'additionalProperties': False})
                actions[action] = {'action': action, 'label': edge.get('label', action),
                                   'params_schema': schema,
                                   'events': ['device.action_started', 'device.action_completed']}
        sources.append({'unit_id': card['unit_id'], 'name': card.get('name') or card['unit_id'],
                        'online': card.get('online') is True, 'state_fields': state_fields,
                        'parameters': parameters, 'actions': list(actions.values())})
    return sources


def validate_shared_trigger(trigger, catalog):
    """Validate exact source capabilities, never a model's claimed authority."""
    event_id = trigger.get('event_id')
    if event_id == 'system.timer':
        from cloud.agents.common.training.timers import normalize_timer
        normalize_timer(trigger.get('where'))
        return
    if event_id not in SHARED_EVENT_IDS:
        return
    where = trigger.get('where') or {}
    source = next((item for item in catalog.get('event_sources', [])
                   if item['unit_id'] == where.get('source_unit_id')), None)
    if source is None:
        raise ValueError('unknown_event_source')
    if event_id == 'device.state_changed':
        field = source['state_fields'].get(where.get('state_field'))
        if field is None or where.get('value') not in field['enum']:
            raise ValueError('unknown_source_state')
    elif event_id == 'device.parameter_changed':
        parameter = where.get('parameter')
        if parameter not in source['parameters']:
            raise ValueError('unknown_source_parameter')
        if parameter == 'color' and 'color' in where:
            if (set(where) != {'source_unit_id', 'parameter', 'color'}
                    or not isinstance(where['color'], str) or where['color'] not in COLOR_IDS):
                raise ValueError('invalid_source_color_condition')
            return
        expected = {'r', 'g', 'b'} if parameter == 'color' else {'brightness'}
        if set(where) != {'source_unit_id', 'parameter'} | expected:
            raise ValueError('invalid_source_parameter_condition')
        spec = source['parameters'][parameter]
        if any(type(where.get(key)) is not int or not spec['minimum'] <= where[key] <= spec['maximum']
               for key in expected):
            raise ValueError('invalid_source_parameter_value')
    elif event_id in {'device.action_started', 'device.action_completed'}:
        if not isinstance(where.get('action'), str):
            raise ValueError('source_action_must_be_single_string: use one exact action from '
                             'event_sources; action arrays and OR are not supported by one trigger')
        action = next((item for item in source['actions'] if item['action'] == where.get('action')), None)
        if action is None or event_id not in action['events']:
            raise ValueError('unknown_source_action')
        params = where.get('params') or {}
        if not isinstance(params, dict):
            raise ValueError('invalid_source_action_parameters')
        if set(where) - {'source_unit_id', 'action', 'params', 'color'}:
            raise ValueError('invalid_source_action_condition')
        if 'color' in where:
            if (not isinstance(where['color'], str) or where['color'] not in COLOR_IDS
                    or not {'r', 'g', 'b'} <= set(action['params_schema'].get('properties', {}))
                    or {'r', 'g', 'b'} & set(params)):
                raise ValueError('invalid_source_color_condition')
        from cloud.peers.gateway import _validate_schema
        schema = deepcopy(action['params_schema'])
        schema['required'] = []
        _validate_schema(schema, params)
    elif set(where) != {'source_unit_id'}:
        raise ValueError('invalid_peer_message_condition')


def event_matches(trigger, event):
    if trigger.get('event_id') != event.get('id'):
        return False
    values = event.get('values') or {}
    for key, value in (trigger.get('where') or {}).items():
        actual = event.get('source_unit_id') if key == 'source_unit_id' else values.get(key)
        if key == 'color' and event['id'] in COLOR_EVENT_IDS:
            if event['id'] == 'device.parameter_changed' and values.get('parameter') == 'color':
                rgb = values
            elif event['id'] in {'device.action_started', 'device.action_completed'}:
                rgb = values.get('params')
            else:
                return False
            # A claimed category is never evidence; derive it from original RGB.
            if color_category(rgb) != value:
                return False
        elif key == 'params':
            if not isinstance(actual, dict) or any(actual.get(name) != item for name, item in value.items()):
                return False
        elif type(actual) is not type(value) or actual != value:
            return False
    return True


def validate_trigger_event(trigger, event, catalog, *, now, require_fresh=True, record=None):
    validate_shared_trigger(trigger, catalog)
    if trigger.get('event_id') == 'user.request':
        if (trigger.get('where') != {} or not isinstance(event, dict)
                or not event.get('session_id') or not event.get('target_unit_id')
                or event.get('simulation') is True):
            raise ValueError('trusted_user_request_required')
    if trigger.get('event_id') == 'system.timer':
        from cloud.agents.common.training.timers import validate_timer_occurrence
        validate_timer_occurrence(trigger, event, record=record, now=now, require_fresh=require_fresh)
    if not isinstance(event, dict) or not isinstance(event.get('event_id'), str) or not event['event_id']:
        raise ValueError('missing_trigger_event')
    if not event_matches(trigger, event):
        raise ValueError('trigger_event_mismatch')
    if require_fresh:
        ts, deadline = event.get('ts'), event.get('deadline')
        if (type(ts) not in (int, float) or not math.isfinite(ts) or ts > now + 5
                or type(deadline) not in (int, float) or not math.isfinite(deadline)
                or deadline <= now or deadline < ts):
            raise ValueError('trigger_event_expired')
    event_cause(event)


def validate_user_request_context(event, context, unit_id):
    """Manual events derive authority from the authenticated original user."""
    if (not isinstance(event, dict) or event.get('id') != 'user.request'
            or context.origin_kind != 'user_delegated'
            or event.get('session_id') != context.session_id
            or event.get('target_unit_id') != unit_id
            or event.get('goal_revision') != context.goal_revision):
        raise ValueError('trusted_user_request_required')
