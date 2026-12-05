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


def graph_transition(record_or_definition, transition_id):
    definition = record_or_definition.get('definition', record_or_definition)
    graph = definition.get('graph') or {}
    matches = [edge for edge in graph.get('transitions', []) if edge['id'] == transition_id]
    if len(matches) != 1:
        raise ValueError('behavior_transition_unknown')
    return matches[0]


def project_transition(record, transition_id):
    edge = graph_transition(record, transition_id)
    projected = deepcopy(record)
    projected['definition'].update(graph=None, steps=deepcopy(edge['steps']),
                                   reusable=True, trigger=None, situation=None, emotion=None, cooldown_s=None)
    return projected


def validate_graph(definition, catalog):
    from cloud.agents.common.training.policy import _conditions_valid, validate_definition

    definition = deepcopy(definition)
    graph = definition['graph']
    nodes = {node['id']: node for node in graph['nodes']}
    edges = graph['transitions']
    if len(nodes) != len(graph['nodes']) or len({edge['id'] for edge in edges}) != len(edges):
        raise ValueError('duplicate_behavior_identity')
    terminals = graph['terminals']
    if (graph['entry'] not in nodes or len(set(terminals)) != len(terminals)
            or any(key not in nodes for key in terminals) or graph['entry'] in terminals):
        raise ValueError('invalid_behavior_entry_or_terminal')
    fields = catalog['state_fields']
    for node in nodes.values():
        if node['field'] not in fields or node['value'] not in fields[node['field']].get('enum', []):
            raise ValueError('unknown_behavior_state')
    transitions = {edge['id']: edge for edge in catalog['transitions']}
    outgoing, automatic = {key: [] for key in nodes}, {key: [] for key in nodes}
    signatures = set()
    for edge in edges:
        if edge['source'] not in nodes or edge['target'] not in nodes:
            raise ValueError('unknown_behavior_endpoint')
        if edge['source'] in terminals:
            raise ValueError('terminal_behavior_node_has_outgoing_transition')
        if (edge['trigger'] or {}).get('event_id') == 'system.timer':
            raise ValueError('graph_timer_requires_start_rule')
        probe = {**deepcopy(definition), 'graph': None, 'steps': edge['steps'],
                 'reusable': edge['trigger'] is None, 'trigger': edge['trigger']}
        # Internal events continue an already-authorized behavior. Reuse the
        # event schema/source validator without turning them into autonomous
        # start permissions or changing the parent's declared origins.
        if edge['trigger'] is not None:
            probe['origins'] = list(dict.fromkeys([*definition['origins'], 'agent_autonomous']))
        checked = validate_definition(probe, catalog)
        edge['steps'], edge['trigger'] = checked['steps'], checked['trigger']
        _conditions_valid(edge['conditions'], catalog)
        source, target = nodes[edge['source']], nodes[edge['target']]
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
        if signature in signatures:
            raise ValueError('ambiguous_behavior_transition')
        signatures.add(signature)
        outgoing[edge['source']].append(edge['target'])
        if edge['trigger'] is None:
            automatic[edge['source']].append(edge['target'])
    reachable, pending = set(), [graph['entry']]
    while pending:
        key = pending.pop()
        if key not in reachable:
            reachable.add(key)
            pending.extend(outgoing[key])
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
