"""Transport adapter for the shared, finite collaboration policy."""

from cloud.peers.policy import permits_skill


def allows_step(task: dict, skill: dict, kind: str, origin_kind: str) -> bool:
    target = task.get("unit_id", "")
    skill_id = task.get("skill_id", "")
    expected = "http" if target == "go2" or skill_id == "adjust_lighting" else "mqtt"
    return kind == expected and permits_skill(
        target, skill_id, task.get("params") or {}, origin_kind, audience="steward")
