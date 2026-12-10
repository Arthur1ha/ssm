"""Pure policy checks shared by configuration and role runtime adapters."""
from copy import deepcopy

from cloud.agents.common.training.catalog import capability_matches
from cloud.agents.common.training.colors import color_category
from cloud.agents.common.training.events import COLOR_EVENT_IDS, event_matches
from cloud.agents.common.training.policy import _conditions_valid, step_parameters, validate_definition
from cloud.agents.common.training.responses.models import ResponseDefinition


class ResponsePolicyError(ValueError):
    def __init__(self, code: str, status_code: int = 422, *, details=None):
        super().__init__(code)
        self.code, self.status_code, self.details = code, status_code, details


def selected_candidate(policy, teaching_id, entry_node=None):
    matches = [row for row in policy['definition']['candidates']
               if row['teaching_id'] == teaching_id and row.get('entry_node') == entry_node]
    if len(matches) != 1:
        raise ResponsePolicyError('response_candidate_not_selected', 409)
    return matches[0]


def resolve_policy_references(policy, records):
    """Project references onto current behaviors without editing policy history.

    The behavior ID is the configured relationship. A candidate revision is
    the server-resolved version for this snapshot, never a pinned version.
    Availability and capability checks remain the validator's responsibility.
    """
    indexed = records if isinstance(records, dict) else {row['teaching_id']: row for row in records}
    resolved = deepcopy(policy)
    for candidate in resolved['definition']['candidates']:
        record = indexed.get(candidate['teaching_id'])
        if record and (record['unit_id'], record['space_id']) == (policy['unit_id'], policy['space_id']):
            candidate['revision'] = record['revision']
    return resolved


def validate_policy_definition(definition, records, catalog):
    definition = ResponseDefinition.model_validate(definition).model_dump()
    trigger = definition['trigger']
    if trigger['event_id'] == 'user.request':
        raise ResponsePolicyError('user_request_is_not_automatic_start')
    from cloud.agents.common.training.policy import validate_trigger_definition
    try:
        trigger = validate_trigger_definition(trigger, catalog)
    except ValueError as exc:
        raise ResponsePolicyError('invalid_response_policy', details=str(exc)) from exc
    indexed = records if isinstance(records, dict) else {row['teaching_id']: row for row in records}
    for candidate in definition['candidates']:
        record = indexed.get(candidate['teaching_id'])
        if not record or record.get('desired_status') != 'enabled' or record.get('unit_id') != catalog['unit_id']:
            raise ResponsePolicyError('candidate_unavailable', details=candidate['teaching_id'])
        candidate['revision'] = record['revision']
        if not capability_matches(record, catalog):
            raise ResponsePolicyError('candidate_capability_changed', 409, details=candidate['teaching_id'])
        behavior = record['definition']
        if (not behavior.get('reusable') or behavior.get('trigger') or behavior.get('emotion') is not None
                or behavior.get('situation') or 'agent_autonomous' not in behavior['origins']):
            raise ResponsePolicyError('candidate_requires_pure_behavior', details=candidate['teaching_id'])
        try:
            # A rule starts the whole behavior. Internal graph events remain
            # part of that behavior and never become rule-selected paths.
            checked_behavior = validate_definition(behavior, catalog)
            entry_node = candidate.get('entry_node')
            graph = checked_behavior.get('graph')
            if entry_node is not None and (graph is None or entry_node not in {
                    graph['entry'], *graph.get('entries', [])}):
                raise ValueError('response_entry_unavailable')
            if checked_behavior.get('graph'):
                from cloud.agents.common.training.entry_compiler import validate_graph_policy
                validate_graph_policy({'trigger': trigger, 'candidates': [candidate]}, indexed)
                from cloud.agents.common.training.graph_definition import validate_behavior_references
                validate_behavior_references(record, indexed, catalog)
                from cloud.agents.common.training.graph_definition import project_transition
                direct = next((edge for edge in checked_behavior['graph']['transitions']
                               if edge.get('behavior') is None), None)
                if direct is None:
                    from cloud.agents.common.training.policy import validate_trigger_definition
                    validate_trigger_definition(trigger, catalog)
                    _conditions_valid(candidate['conditions'], catalog)
                    continue
                projected = project_transition(record, direct['id'])
                probe_behavior = projected['definition']
            else:
                projected = record
                probe_behavior = checked_behavior
            # Reuse the event schema/source validator without persisting the
            # temporary combination or binding the event to a device action.
            probe = {**deepcopy(probe_behavior), 'reusable': False, 'trigger': deepcopy(trigger)}
            checked = validate_definition(probe, catalog)
            trigger = checked['trigger']
            _conditions_valid(candidate['conditions'], catalog)
            for index in range(len(projected['definition']['steps'])):
                step_parameters(projected, catalog, index)
        except ValueError as exc:
            raise ResponsePolicyError('invalid_response_policy', details=str(exc)) from exc
    definition['trigger'] = trigger
    return definition


def triggers_overlap(first, second):
    """Conservatively reject overlapping event predicates before enabling."""
    if first['event_id'] != second['event_id']:
        return False

    def overlap(a, b):
        for key in a.keys() & b.keys():
            if isinstance(a[key], dict) and isinstance(b[key], dict):
                if not overlap(a[key], b[key]):
                    return False
            elif type(a[key]) is not type(b[key]) or a[key] != b[key]:
                return False
        return True

    a, b = first['where'], second['where']
    if not overlap(a, b):
        return False
    if first['event_id'] in COLOR_EVENT_IDS:
        for category, exact in ((a, b), (b, a)):
            rgb = exact if first['event_id'] == 'device.parameter_changed' else exact.get('params', {})
            if 'color' in category and all(key in rgb for key in ('r', 'g', 'b')):
                if color_category(rgb) != category['color']:
                    return False
    return True


def match_policy(event, policies):
    matched = [row for row in policies if row['desired_status'] == 'enabled'
               and event_matches(row['definition']['trigger'], event)
               and (event.get('id') != 'system.timer' or
                    (event.get('response_policy_id') == row['policy_id'] and
                     event.get('response_policy_revision') == row['revision'] and
                     event.get('target_unit_id') == row['unit_id']))]
    if len(matched) > 1:
        raise ResponsePolicyError('response_policy_conflict', 409,
                                  details=[row['policy_id'] for row in matched])
    return deepcopy(matched[0]) if matched else None
