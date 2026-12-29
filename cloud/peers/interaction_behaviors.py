"""Read-only adapter for reusable, unconditional device action chains."""
from cloud.agents.common.training import store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.events import execution_subjects_for
from cloud.agents.common.training.graph_definition import project_transition
from cloud.agents.common.training.policy import step_parameters
from cloud.agents.common.training.service import configuration_reasons
from cloud.space.registry import DEFAULT_SPACE_ID


def _sequence(record):
    """Follow the graph's unique unconditional path, never storage order."""
    definition = record['definition']
    graph = definition.get("graph")
    if not graph:
        return definition["steps"]
    if (set(graph.get("entries", [])) - {graph["entry"]}
            or any(d["mode"] != "fixed" for d in graph.get("decisions", []))):
        return []
    outgoing = {}
    for edge in graph["transitions"]:
        if (edge["source"] in outgoing or edge.get("behavior") or edge.get("trigger")
                or edge.get("conditions") or edge.get("situation")):
            return []
        outgoing[edge["source"]] = edge
    node = graph["entry"]
    steps = []
    while node not in graph["terminals"]:
        edge = outgoing.pop(node, None)
        if edge is None:
            return []
        segment = project_transition(record, edge["id"])
        steps.extend(segment["definition"]["steps"])
        if edge.get("completion") == "finish":
            break
        node = edge["target"]
    return [] if outgoing else steps


def chains_for(card):
    """Exclude board-owned graphs and any semantics a sequential caller cannot honor."""
    unit = card["unit_id"]
    data = store.read_partition_snapshot(unit, space_id=DEFAULT_SPACE_ID)
    if not data['records']:
        return
    catalog = catalog_for(card)
    edges = {edge["id"]: edge for edge in catalog["transitions"]}
    for subject in execution_subjects_for(unit, space_id=DEFAULT_SPACE_ID, data=data,
                                          capability_hash=catalog["hash"]):
        if subject["execution_kind"] != "behavior":
            continue
        record = data["records"][subject["teaching_id"]]
        definition = record["definition"]
        steps = _sequence(record)
        if (record["unit_id"] != unit or record["space_id"] != DEFAULT_SPACE_ID
                or not steps or len(steps) > 12 or definition.get("cooldown_s") is not None
                or any(s.get("conditions") or s.get("goal_state") for s in steps)
                or configuration_reasons(record, catalog, origin_kind="agent_autonomous")):
            continue
        projected = {**record, "definition": {**definition, "graph": None, "steps": steps}}
        chain = []
        for index in range(len(steps)):
            prepared = step_parameters(projected, catalog, index)
            sources = [edges[key] for key in prepared["transition_ids"]]
            chain.append({"action": prepared["action"], "params": prepared["params"],
                          "field": sources[0]["state_field"], "sources": [s["src"] for s in sources],
                          "parent": sources[0].get("parent")})
        yield {"unit_id": unit, "teaching_id": record["teaching_id"], "revision": record["revision"],
               "name": record["name"], "chain": chain}
