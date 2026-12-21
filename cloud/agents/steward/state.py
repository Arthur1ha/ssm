"""Trusted steward intent context."""

import time


def intent_deadline(expires_at: float | None) -> float:
    from cloud.agents.go2.workflows.search import SEARCH_SERVER_TIMEOUT_S
    bound = time.time() + SEARCH_SERVER_TIMEOUT_S + 30
    return min(float(expires_at or bound), bound)


def build_intent_run_context(trusted: dict) -> dict:
    """Carry every authenticated intent field into the worker, including trace_id."""
    return {**trusted, "requirements": [], "route": trusted.get("intent_hint", ""),
            "planned_tasks": [], "rule": {}, "task_results": {},
            "response_text": "", "early_exit": False}
