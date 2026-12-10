"""Pure behavior-graph inspection and execution projections.

The saved graph owns every step. A transition projection is a short-lived view
for the existing ordered executor, retaining its parent's identity and version.
"""
from copy import deepcopy
import json


def is_graph(definition):
    return isinstance(definition, dict) and isinstance(definition.get('graph'), dict)


def iter_steps(definition):
    if is_graph(definition):
        return [step for edge in definition['graph']['transitions'] for step in edge['steps']]
    return list(definition.get('steps') or [])


def action_count(definition, records, *, path=()):
    """Count authored action invocations, not legal source-state alternatives."""
    count = len(iter_steps(definition))
    for edge in (definition.get('graph') or {}).get('transitions', []):
        reference = (edge.get('behavior') or {}).get('teaching_id')
        if reference and reference not in path and reference in records:
            count += action_count(records[reference]['definition'], records, path=(*path, reference))
    return count


def graph_transition(record_or_definition, transition_id):
    definition = record_or_definition.get('definition', record_or_definition)
    graph = definition.get('graph') or {}
    matches = [edge for edge in graph.get('transitions', []) if edge['id'] == transition_id]
    if len(matches) != 1:
        raise ValueError('behavior_transition_unknown')
    return matches[0]


def project_transition(record, transition_id):
    edge = graph_transition(record, transition_id)
    if edge.get('behavior') is not None:
        raise ValueError('behavior_call_requires_graph')
    projected = deepcopy(record)
    projected['definition'].update(graph=None, steps=deepcopy(edge['steps']),
                                   reusable=True, trigger=None, situation=None, emotion=None, cooldown_s=None)
    return projected


def execution_record(prepared, context):
    """Resolve progress identity from the same server-bound current frame."""
    record = prepared['record']
    if context.training_ref and context.training_ref != record['teaching_id']:
        from cloud.agents.common.training import store
        record = next(row for row in store.list_records(prepared['unit_id'], space_id=context.space_id)
                      if row['teaching_id'] == context.training_ref and row['revision'] == context.training_revision)
    return project_transition(record, context.training_transition_id) if context.training_transition_id else record


def decision_key(source, trigger):
    """A choice owns one exact source/event group, never neighbouring events."""
    return json.dumps([source, trigger], sort_keys=True, separators=(',', ':'))


def graph_decision(graph, edges):
    if not edges:
        return None
    keys = {decision_key(edge['source'], edge.get('trigger')) for edge in edges}
    if len(keys) != 1:
        return None
    key = next(iter(keys))
    return next((item for item in graph.get('decisions', [])
                 if decision_key(item['source'], item.get('trigger')) == key), None)


def reachable_nodes(graph, starts):
    outgoing = {node['id']: [] for node in graph['nodes']}
    for edge in graph['transitions']:
        outgoing[edge['source']].append(edge['target'])
    reachable, pending = set(), list(starts)
    while pending:
        key = pending.pop()
        if key not in reachable:
            reachable.add(key)
            pending.extend(outgoing[key])
    return reachable


def validate_graph(definition, catalog):
    from cloud.agents.common.training.policy import _conditions_valid, validate_definition, validate_trigger_definition

    definition = deepcopy(definition)
    graph = definition['graph']
    nodes = {node['id']: node for node in graph['nodes']}
    edges = graph['transitions']
    if len(nodes) != len(graph['nodes']) or len({edge['id'] for edge in edges}) != len(edges):
        raise ValueError('duplicate_behavior_identity')
    terminals = graph['terminals']
    entries = graph.get('entries', [])
    if (graph['entry'] not in nodes or len(set(terminals)) != len(terminals)
            or any(key not in nodes for key in terminals) or graph['entry'] in terminals):
        raise ValueError('invalid_behavior_entry_or_terminal')
    if (len(set(entries)) != len(entries) or any(key not in nodes or key in terminals for key in entries)):
        raise ValueError('invalid_behavior_entries')
    fields = catalog['state_fields']
    for node in nodes.values():
        if node['field'] not in fields or node['value'] not in fields[node['field']].get('enum', []):
            raise ValueError('unknown_behavior_state')
    transitions = {edge['id']: edge for edge in catalog['transitions']}
    decisions = {}
    for decision in graph.get('decisions', []):
        key = decision_key(decision['source'], decision.get('trigger'))
        if key in decisions or decision['source'] not in nodes:
            raise ValueError('invalid_behavior_decision')
        members = [edge for edge in edges
                   if decision_key(edge['source'], edge.get('trigger')) == key]
        if not members or (decision['mode'] == 'fixed' and len(members) != 1):
            raise ValueError('invalid_behavior_decision_branches')
        if decision['mode'] != 'agent' and decision['instructions'].strip():
            raise ValueError('semantic_preferences_require_agent_mode')
        decisions[key] = decision
    outgoing, automatic = {key: [] for key in nodes}, {key: [] for key in nodes}
    signatures = set()
    for edge in edges:
        if edge['source'] not in nodes or edge['target'] not in nodes:
            raise ValueError('unknown_behavior_endpoint')
        if edge['source'] in terminals:
            raise ValueError('terminal_behavior_node_has_outgoing_transition')
        if ((edge['trigger'] or {}).get('event_id') == 'system.timer'
                and edge['source'] not in {graph['entry'], *entries}):
            raise ValueError('graph_timer_requires_entry')
        probe = {**deepcopy(definition), 'graph': None, 'steps': edge['steps'],
                 'reusable': edge['trigger'] is None, 'trigger': edge['trigger']}
        # Internal events continue an already-authorized behavior. Reuse the
        # event schema/source validator without turning them into autonomous
        # start permissions or changing the parent's declared origins.
        if edge['trigger'] is not None:
            probe['origins'] = list(dict.fromkeys([*definition['origins'], 'agent_autonomous']))
        if edge.get('behavior') is None:
            checked = validate_definition(probe, catalog)
            edge['steps'], edge['trigger'] = checked['steps'], checked['trigger']
        else:
            if edge['behavior'].get('behavior_key') is not None:
                raise ValueError('unresolved_behavior_reference')
            validate_trigger_definition(edge['trigger'], catalog)
        _conditions_valid(edge['conditions'], catalog)
        source, target = nodes[edge['source']], nodes[edge['target']]
        if edge.get('behavior') is None:
            first = [transitions[key] for key in edge['steps'][0]['transition_ids']]
            last = [transitions[key] for key in edge['steps'][-1]['transition_ids']]
            if not any((item['state_field'], item['src']) == (source['field'], source['value']) for item in first):
                raise ValueError('behavior_source_mismatch')
            if any((item['state_field'], item.get('completion_state', item['dst']))
                   != (target['field'], target['value']) for item in last):
                raise ValueError('behavior_target_mismatch')
        # An exact duplicate has no deterministic event routing. More complex
        # overlapping guards are still checked against the real runtime facts.
        signature = json.dumps([edge['source'], edge['trigger'], edge['conditions']], sort_keys=True)
        decision = decisions.get(decision_key(edge['source'], edge.get('trigger')))
        if edge.get('situation', '').strip() and (not decision or decision['mode'] != 'agent'):
            raise ValueError('semantic_preferences_require_agent_mode')
        if signature in signatures and not decision:
            raise ValueError('ambiguous_behavior_transition')
        signatures.add(signature)
        outgoing[edge['source']].append(edge['target'])
        if (edge['trigger'] is None and edge.get('completion') != 'finish'
                and (edge.get('behavior') or {}).get('completion') != 'finish'):
            automatic[edge['source']].append(edge['target'])
    reachable = reachable_nodes(graph, [graph['entry'], *entries])
    if reachable != set(nodes):
        raise ValueError('unreachable_behavior_node')
    visiting, visited = set(), set()
    def visit(key):
        if key in visiting:
            raise ValueError('automatic_behavior_cycle')
        if key in visited:
            return
        visiting.add(key)
        for destination in automatic[key]:
            visit(destination)
        visiting.remove(key)
        visited.add(key)
    for key in nodes:
        visit(key)
    return definition


def validate_behavior_references(record, records, catalog, *, path=()):
    """Validate saved call relationships without copying child definitions."""
    indexed = records if isinstance(records, dict) else {row['teaching_id']: row for row in records}
    identity = record['teaching_id']
    if identity in path:
        raise ValueError('behavior_reference_cycle')
    if len(path) >= 16:
        raise ValueError('behavior_reference_depth')
    graph = record['definition'].get('graph')
    if not graph:
        return
    nodes = {node['id']: node for node in graph['nodes']}
    transitions = {edge['id']: edge for edge in catalog['transitions']}
    for edge in graph['transitions']:
        call = edge.get('behavior')
        if call is None:
            continue
        child = indexed.get(call['teaching_id'])
        if (child is None or child.get('desired_status') != 'enabled'
                or (child['unit_id'], child['space_id']) != (record['unit_id'], record['space_id'])
                or child.get('capability_hash') != catalog['hash']):
            raise ValueError('behavior_reference_unavailable')
        validate_behavior_references(child, indexed, catalog, path=(*path, identity))
        source, target = nodes[edge['source']], nodes[edge['target']]
        child_graph = child['definition'].get('graph')
        if child_graph:
            if any(member['source'] == child_graph['entry']
                   and (member.get('trigger') or {}).get('event_id') == 'system.timer'
                   for member in child_graph['transitions']):
                raise ValueError('timer_entry_requires_root_execution')
            entry = next(node for node in child_graph['nodes'] if node['id'] == child_graph['entry'])
            callable_nodes = reachable_nodes(child_graph, [child_graph['entry']])
            finish_targets = {edge['target'] for edge in child_graph['transitions']
                              if edge.get('completion') == 'finish'}
            ends = [node for node in child_graph['nodes'] if node['id'] in {*child_graph['terminals'], *finish_targets}
                    and node['id'] in callable_nodes]
            starts = {(entry['field'], entry['value'])}
            destinations = {(node['field'], node['value']) for node in ends}
        else:
            steps = child['definition']['steps']
            starts = {(transitions[key]['state_field'], transitions[key]['src'])
                      for key in steps[0]['transition_ids']}
            destinations = {(transitions[key]['state_field'],
                             transitions[key].get('completion_state', transitions[key]['dst']))
                            for key in steps[-1]['transition_ids']}
        if (source['field'], source['value']) not in starts:
            raise ValueError('behavior_reference_entry_mismatch')
        if destinations != {(target['field'], target['value'])}:
            raise ValueError('behavior_reference_exit_mismatch')
