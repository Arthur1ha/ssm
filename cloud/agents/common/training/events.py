"""Shared-event declarations and trusted provenance for existing role graphs.

No event queue or device state is stored here. Source options are a bounded
projection of the same space Cards already used by shared context.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache
import math
import time

from cloud.cards.registry import device_online
from cloud.personality.names import display_name
from cloud.agents.common.training.colors import COLOR_IDS, color_category


DEVICE_EVENT_IDS = frozenset({
    'device.state_changed', 'device.parameter_changed',
    'device.action_started', 'device.action_completed', 'peer.message', 'device.execution',
})
SHARED_EVENT_IDS = DEVICE_EVENT_IDS | {'system.timer'}
COLOR_EVENT_IDS = frozenset({'device.parameter_changed', 'device.action_started', 'device.action_completed'})
EXECUTION_PHASES = ('started', 'ended', 'failed', 'cancelled')
EXECUTION_KINDS = ('behavior', 'task')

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
    {'id': 'peer.message', 'name': '收到消息',
     'fields': {'source_unit_id': 'string', 'content': 'string'}},
    {'id': 'device.execution', 'name': '执行过程',
     'fields': {'source_unit_id': 'string', 'execution_kind': 'string',
                'execution_id': 'string', 'phase': 'string'},
     'parameter_labels': {'source_unit_id': '来源设备', 'execution_id': '行为／任务', 'phase': '阶段'},
     'params_schema': {'type': 'object', 'properties': {
         'source_unit_id': {'type': 'string', 'minLength': 1, 'title': '来源设备'},
         'execution_kind': {'type': 'string', 'enum': list(EXECUTION_KINDS)},
         'execution_id': {'type': 'string', 'minLength': 1, 'title': '行为／任务'},
         'phase': {'type': 'string', 'enum': list(EXECUTION_PHASES), 'title': '阶段',
                   'x-enum-labels': {'started': '开始', 'ended': '结束', 'failed': '失败', 'cancelled': '取消'}}},
         'required': ['source_unit_id', 'execution_kind', 'execution_id', 'phase'],
         'additionalProperties': False}},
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


def _execution_subjects(data, *, capability_hash=None):
    records = data.get('records') or {}
    boards = data.get('workboards') or {}
    owned = {row['behavior_id'] for row in boards.values() if row.get('behavior_id')}

    def enabled(record):
        return bool(record and record.get('desired_status') == 'enabled'
                    and record.get('definition', {}).get('reusable') is True
                    and (capability_hash is None or record.get('capability_hash') == capability_hash))

    result = [{'unit_id': row['unit_id'], 'space_id': row['space_id'],
               'execution_kind': 'behavior', 'execution_id': row['teaching_id'],
               'name': row['name'], 'revision': row['revision'],
               'teaching_id': row['teaching_id'], 'teaching_revision': row['revision']}
              for row in records.values() if row['teaching_id'] not in owned and enabled(row)]
    for board in boards.values():
        record = records.get(board.get('behavior_id'))
        if (board.get('desired_status') != 'enabled' or board.get('source_transition_id')
                or not enabled(record) or not record['definition'].get('graph')):
            continue
        result.append({'unit_id': board['unit_id'], 'space_id': board['space_id'],
                       'execution_kind': 'task', 'execution_id': board['board_id'],
                       'name': board['name'], 'revision': board['revision'],
                       'teaching_id': record['teaching_id'], 'teaching_revision': record['revision']})
    return sorted(result, key=lambda row: (row['execution_kind'], row['execution_id']))


@lru_cache(maxsize=32)
def _execution_subjects_version(path_name, unit_id, space_id, signature, capability_hash):
    from cloud.agents.common.training.store import read_partition_snapshot
    return _execution_subjects(read_partition_snapshot(unit_id, space_id=space_id),
                               capability_hash=capability_hash)


def execution_subjects_for(unit_id, *, space_id='main', data=None, capability_hash=None):
    """Project committed user objects without nesting cross-device locks.

    Exact file identities bound the small projection cache; each call checks
    the current signature, so rename, disable, removal and replacement are
    visible immediately. Nothing is written and absence never revives an old
    object. ``data`` supplies an already-owned partition snapshot or fixture.
    """
    if data is not None:
        if data.get('unit_id') != unit_id or data.get('space_id') != space_id:
            raise ValueError('execution_source_partition_mismatch')
        return _execution_subjects(data, capability_hash=capability_hash)
    from cloud.agents.common.training.store import _path, StorageError
    try:
        path = _path(unit_id, space_id)
        status = path.stat()
        signature = (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)
        return deepcopy(_execution_subjects_version(str(path.resolve()), unit_id, space_id,
                                                    signature, capability_hash))
    except (OSError, StorageError):
        return []


def resolve_execution_subject(record, *, space_id='main', data=None):
    """Bind a validated execution's exact version before retaining its events."""
    return next((row for row in execution_subjects_for(record['unit_id'], space_id=space_id, data=data)
                 if row['teaching_id'] == record['teaching_id']
                 and row['teaching_revision'] == record['revision']), None)


def event_sources_for(target, cards=None, *, source_partitions=None):
    """Project source declarations; online state and names never affect hashes."""
    live_sources = cards is None
    if live_sources:
        from cloud.cards.registry import get_registry
        from cloud.space.registry import get_space_cards, get_space_registry
        registered = get_registry().get_all_cards()
        cards = get_space_cards(registered, get_space_registry())
        # Shared peer context also includes registered internal decision roles.
        cards.update({unit_id: card for unit_id, card in registered.items()
                      if card.get('agent_type') == 'decision'})
    values = cards.values() if isinstance(cards, dict) else cards
    sources = []
    now = time.time()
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
        executions = []
        if live_sources or source_partitions is not None:
            from cloud.agents.common.training.catalog import _declared_catalog, declaration_key
            source_hash = _declared_catalog(declaration_key(card))['hash']
            supplied = ((source_partitions or {}).get(card['unit_id'], {
                'unit_id': card['unit_id'], 'space_id': 'main', 'records': {}, 'workboards': {}})
                if source_partitions is not None else None)
            executions = execution_subjects_for(card['unit_id'], capability_hash=source_hash, data=supplied)
        uid = card['unit_id']
        sources.append({'unit_id': uid, 'name': display_name(uid, card.get('name') or uid),
                        'online': device_online(card, now), 'state_fields': state_fields,
                        'parameters': parameters, 'actions': list(actions.values()), 'executions': executions})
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
    if event_id == 'device.execution':
        if (set(where) != {'source_unit_id', 'execution_kind', 'execution_id', 'phase'}
                or where.get('phase') not in EXECUTION_PHASES
                or where.get('execution_kind') not in EXECUTION_KINDS):
            raise ValueError('invalid_source_execution_condition')
        if not any(row.get('execution_kind') == where['execution_kind']
                   and row.get('execution_id') == where['execution_id']
                   for row in source.get('executions', [])):
            raise ValueError('unknown_source_execution')
    elif event_id == 'device.state_changed':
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
    elif event_id == 'peer.message':
        if set(where) - {'source_unit_id', 'content'}:
            raise ValueError('invalid_peer_message_condition')
        if 'content' in where:
            content = where['content']
            if (not isinstance(content, str) or not 1 <= len(content) <= 1000
                    or content != content.strip()):
                raise ValueError('invalid_peer_message_content')


def event_matches(trigger, event):
    if trigger.get('event_id') != event.get('id'):
        return False
    values = event.get('values') or {}
    if not isinstance(values, dict):
        return False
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
    if event.get('id') == 'device.execution' and event.get('simulation') is not True:
        values = event.get('values') or {}
        source = next(row for row in catalog['event_sources']
                      if row['unit_id'] == event.get('source_unit_id'))
        subject = next(row for row in source.get('executions', [])
                       if row['execution_kind'] == values.get('execution_kind')
                       and row['execution_id'] == values.get('execution_id'))
        if (type(values.get('revision')) is not int or values['revision'] < 1
                or type(values.get('teaching_revision')) is not int or values['teaching_revision'] < 1
                or not isinstance(values.get('teaching_id'), str) or not values['teaching_id']
                or subject.get('teaching_id') != values['teaching_id']
                or any(not isinstance(values.get(key), str) or not values[key]
                       for key in ('run_id', 'root_run_id'))
                or ('parent_run_id' in values and (not isinstance(values['parent_run_id'], str)
                                                   or not values['parent_run_id']))
                or event.get('source_request_id') != values['run_id']):
            raise ValueError('invalid_execution_event_evidence')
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
