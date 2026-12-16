"""Validation and evaluation of confirmed, ordered device teachings."""
from copy import deepcopy
import math

from cloud.agents.common.training.models import Definition
from cloud.agents.common.training.graph_definition import is_graph, iter_steps
from cloud.peers.gateway import _validate_schema
from cloud.agents.common.training.events import validate_shared_trigger


def definition_transition_ids(definition: dict) -> list[str]:
    return list(dict.fromkeys(key for step in iter_steps(definition) for key in step['transition_ids']))


def _partial_params(schema, params, *, fragment=False):
    partial = deepcopy(schema)
    partial['required'] = []
    # Destination variants require the complete merged goal, while defaults
    # and overrides may each contain only part of that goal.
    partial.pop('oneOf', None)
    # A partial override may replace one field of a complete saved RGB group.
    # Cross-field constraints apply to the final merged parameters below.
    if fragment:
        partial.pop('dependentRequired', None)
        partial.pop('not', None)
    _validate_schema(partial, params)


def _conditions_valid(conditions, catalog):
    for condition in conditions:
        spec = catalog['state_fields'].get(condition['field'])
        values = condition['value'] if condition['op'] == 'in' else [condition['value']]
        if (not spec or not isinstance(values, list) or not values
                or any((spec['type'] == 'boolean' and type(value) is not bool)
                       or (spec['type'] == 'string' and (not isinstance(value, str) or value not in spec.get('enum', [])))
                       for value in values)):
            raise ValueError('unknown condition field or value')


def _navigation_parameters(edge, params, catalog):
    if edge['action'] != 'NAVIGATE' or catalog.get('unit_id') != 'go2':
        return
    from cloud.go2.navigation.contract import validate_navigation_goal
    validate_navigation_goal(params, require_localization_session=True)
    if params['target_type'] == 'coordinate':
        session = (catalog.get('bindings') or {}).get('localization_session_id')
        if not session or params['localization_session_id'] != session:
            raise ValueError('localization_session_changed')


def step_parameters(record: dict, catalog: dict, step_index: int, overrides: dict | None = None,
                    *, transition_id: str | None = None) -> dict:
    """Resolve saved parameters without claiming a current source state."""
    if is_graph(record['definition']):
        raise ValueError('behavior_transition_required')
    steps = record['definition']['steps']
    if type(step_index) is not int or not 0 <= step_index < len(steps):
        raise ValueError('training_step_invalid')
    step = steps[step_index]
    edges = [edge for edge in catalog['transitions'] if edge['id'] in step['transition_ids']]
    if len(edges) != len(step['transition_ids']):
        raise ValueError('training_transition_unknown')
    first = edges[0] if transition_id is None else next((edge for edge in edges if edge['id'] == transition_id), None)
    if first is None:
        raise ValueError('training_transition_mismatch')
    overrides = overrides or {}
    for edge in edges:
        if edge.get('cloud_action') and overrides:
            raise ValueError('message_parameters_require_revision')
        if set(overrides) & set(edge['fixed_params']):
            raise ValueError('cannot override fixed transition parameters')
        _partial_params(edge['params_schema'], overrides, fragment=True)
    params = {**step['defaults'], **first['selector_params'], **overrides}
    for edge in edges:
        _validate_schema(edge['params_schema'], params)
        _navigation_parameters(edge, params, catalog)
    return {'step_index': step_index, 'action': first['action'], 'params': params,
            'transition_ids': list(step['transition_ids']), 'goal_state': step.get('goal_state'),
            'conditions': deepcopy(step['conditions']), 'defaults': deepcopy(step['defaults'])}


def validate_trigger_definition(trigger, catalog):
    if trigger is None:
        return None
    if trigger['event_id'] == 'user.request':
        if trigger.get('where') != {}:
            raise ValueError('user_request_has_no_observation_fields')
        return trigger
    if trigger['event_id'] == 'system.timer':
        from cloud.agents.common.training.timers import normalize_timer
        trigger['where'] = normalize_timer(trigger['where'])
    event = next((item for item in catalog['events'] if item['id'] == trigger['event_id']), None)
    if event is None:
        raise ValueError('unknown trigger event')
    validate_shared_trigger(trigger, catalog)
    if event.get('params_schema'):
        _validate_schema(event['params_schema'], trigger['where'])
    if trigger['event_id'] == 'vision.target_presence':
        target = trigger['where'].get('target')
        if (not isinstance(target, str) or not target.strip() or target != target.strip()
                or len(target) > 200 or trigger['where'].get('detected') is not True):
            raise ValueError('target_presence_requires_target_and_detected')
    if (trigger['event_id'] == 'vision.stranger_recognized'
            and trigger['where'].get('recognized') is not True):
        raise ValueError('stranger_recognized_requires_positive_observation')
    for key, value in trigger['where'].items():
        kind = event['fields'].get(key)
        if (kind is None or (kind == 'boolean' and type(value) is not bool)
                or (kind == 'string' and not isinstance(value, str))
                or (kind == 'integer' and type(value) is not int)
                or (kind == 'object' and not isinstance(value, dict))
                or (kind == 'number' and (type(value) not in (int, float) or not math.isfinite(value)))):
            raise ValueError('invalid event field')
    return trigger


def validate_definition(definition: dict, catalog: dict) -> dict:
    definition = Definition.model_validate(definition).model_dump()
    if len(set(definition['origins'])) != len(definition['origins']):
        raise ValueError('duplicate origin')
    trigger = definition['trigger']
    if definition.get('reusable') and (trigger or definition.get('situation')
                                       or definition.get('emotion') is not None):
        raise ValueError('reusable_behavior_cannot_define_trigger_or_situation_or_emotion')
    if is_graph(definition):
        from cloud.agents.common.training.graph_definition import validate_graph
        if definition['cooldown_s'] is not None:
            raise ValueError('graph_cooldown_requires_start_rule')
        return validate_graph(definition, catalog)
    if trigger and trigger['event_id'] == 'system.timer':
        from cloud.agents.common.training.timers import normalize_timer
        trigger['where'] = normalize_timer(trigger['where'])
    if trigger and definition.get('emotion') is not None:
        raise ValueError('emotion_cannot_be_observation_trigger')
    if trigger and trigger['event_id'] != 'user.request' and 'agent_autonomous' not in definition['origins']:
        raise ValueError('event_trigger_requires_agent_autonomous')
    if not trigger and definition.get('situation') and any(
            condition['field'] == 'requester_is_owner'
            for step in definition['steps'] for condition in step['conditions']):
        raise ValueError('requester_guard_requires_global_scope: keep the owner condition and use situation=null; the transition source state already scopes wake from rest')
    edges = {edge['id']: edge for edge in catalog['transitions']}
    previous_states = {}
    for index, step in enumerate(definition['steps']):
        ids = step['transition_ids']
        if len(set(ids)) != len(ids):
            raise ValueError('duplicate transition')
        selected = [edges.get(key) for key in ids]
        if any(edge is None or not edge['trainable'] for edge in selected):
            raise ValueError('unknown or untrainable transition')
        first = selected[0]
        goal = step.get('goal_state')
        if any((edge['state_field'], edge['selector_params']) !=
               (first['state_field'], first['selector_params']) for edge in selected):
            raise ValueError('step alternatives require the same state region and fixed parameters')
        if goal is None and any(edge['action'] != first['action'] for edge in selected):
            raise ValueError('a command step requires one action with equivalent source-state alternatives')
        parent = first.get('parent')
        if parent and previous_states.get(parent['state_field']) not in (None, {parent['state']}):
            raise ValueError('step_parent_state_unavailable: restore the parent lifecycle state explicitly')
        for edge in selected:
            if edge.get('cloud_action'):
                _validate_schema(edge['params_schema'], step['defaults'])
                content = step['defaults']['content']
                if content != content.strip():
                    raise ValueError('invalid_message_content')
            if set(step['defaults']) & set(edge['fixed_params']):
                raise ValueError('cannot override fixed transition parameters')
            _partial_params(edge['params_schema'], step['defaults'])
            if (trigger or definition.get('reusable') or definition.get('emotion') is not None
                    or len(definition['steps']) > 1):
                # Autonomous and ordered behaviors cannot ask a later raw
                # caller to invent missing action parameters.
                _validate_schema(edge['params_schema'], {**step['defaults'], **edge['selector_params']})
                _navigation_parameters(edge, {**step['defaults'], **edge['selector_params']}, catalog)
        _conditions_valid(step['conditions'], catalog)
        if goal is not None and any(not edge.get('goal_eligible') or edge['dst'] != goal for edge in selected):
            raise ValueError('goal_state must be the explicit stable destination of this step')
        field = first['state_field']
        known = previous_states.get(field)
        sources = {edge['src'] for edge in selected}
        if known is not None and any(state not in sources and state != goal for state in known):
            raise ValueError('step_source_state_unreachable: explicitly include any required preparation action')
        previous_states[field] = {edge.get('completion_state', edge['dst']) for edge in selected}
        if trigger and index == 0:
            validate_trigger_definition(trigger, catalog)
    cooldown = definition['cooldown_s']
    limits = catalog['limits']['cooldown_s']
    if cooldown is not None and (not math.isfinite(cooldown) or not limits['minimum'] <= cooldown <= limits['maximum']):
        raise ValueError('cooldown out of range')
    return definition


def conflicts(definition: dict, records: list[dict]) -> list[dict]:
    """Independent behaviors coexist; only response policies own event conflicts."""
    return []


def evaluate_conditions(conditions, facts, *, now):
    reasons = []
    for condition in conditions:
        field = condition['field']
        if field == 'requester_is_owner':
            requester = facts.get('requester') or {}
            value = requester.get('is_owner') if requester.get('verified') is True and requester.get('expires_at', 0) > now else None
        else:
            value = facts.get('state', {}).get(field) if facts.get('state_fresh') is True else None
        if value is None:
            reasons.append({'code': 'condition_unknown', 'field': field})
        elif not any(type(value) is type(candidate) and value == candidate for candidate in
                     (condition['value'] if condition['op'] == 'in' else [condition['value']])):
            reasons.append({'code': 'condition_unsatisfied', 'field': field})
    return reasons


def evaluate(records: list[dict], request: dict, facts: dict, *, now: float) -> dict:
    """Saved conditions and parameters apply only to an explicitly selected behavior."""
    reasons, refs, defaults = [], [], {}
    for record in records:
        if (record.get('desired_status') != 'enabled'
                or record.get('loaded_revision') != record.get('revision')
                or record['teaching_id'] != request.get('training_ref')
                or request['origin'] not in record['definition']['origins']):
            continue
        step_index = request.get('step_index')
        for index, step in enumerate(record['definition']['steps']):
            if index != step_index or request['transition_id'] not in step['transition_ids']:
                continue
            reasons.extend(evaluate_conditions(step['conditions'], facts, now=now))
            defaults.update(step['defaults'])
            refs.append({'teaching_id': record['teaching_id'], 'revision': record['revision']})
    return {'allowed': not reasons, 'params': {**defaults, **request['params']},
            'reasons': reasons, 'teaching_refs': refs}
