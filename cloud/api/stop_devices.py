"""Physical cleanup of a revoked goal through existing device adapters."""

import asyncio
from dataclasses import replace

from cloud.space.execution import ExecutionContext


def _stop_lamps(context: ExecutionContext, stopped_revision: int) -> dict:
    from cloud.api.intents import _configured_card, _dispatch_mqtt_task
    from cloud.api.main import _esp32_state
    from cloud.esp32.physical_tasks import latest_dispatches, stable_task_id
    from cloud.esp32.tool_executor import execute_physical
    from cloud.space.user_goals import get_goal_registry

    devices = {}
    for unit_id, original in latest_dispatches().items():
        if (original.get("action") != "BLINK"
                or (original.get("training") or {}).get("goal_revision") != stopped_revision
                or ((original.get("params") or {}).get("count", 0) > 0
                    and (original.get("result") or {}).get("result") == "ok")):
            continue
        get_goal_registry().check(context.goal_revision)
        card = _configured_card(unit_id)
        if card is None:
            devices[unit_id] = {"result": "unknown", "physical_stop": "unknown",
                                "error": "lamp_unavailable"}
            continue

        def preflight(_current, _params):
            latest = latest_dispatches().get(unit_id) or {}
            if latest.get("task_id") != original["task_id"]:
                return "lamp_output_changed"

        def dispatch(uid, action, params, trusted, source, *, task_id):
            get_goal_registry().check(trusted.goal_revision)
            return _dispatch_mqtt_task(uid, action, params, {
                "session_id": trusted.session_id, "actor": trusted.actor,
                "persist": False, "goal_revision": trusted.goal_revision,
            }, source=source, task_id=task_id)

        # Stopping a continuing effect is a native control, not a new taught
        # behavior. The executor still checks authority, Card and goal revision.
        receipt = execute_physical(state=_esp32_state, unit_id=unit_id,
            action="TURN_OFF", params={}, context=replace(context, direct_control=True),
            dispatch=dispatch, preflight=preflight, source="user_stop", card=card,
            task_id=stable_task_id(unit_id, f"stop_{stopped_revision}", "TURN_OFF"))
        devices[unit_id] = {**receipt, "physical_stop": (
            "confirmed" if receipt.get("result") == "ok" else
            "not_required" if receipt.get("error") == "lamp_output_changed" else "unknown")}
    return devices


async def stop_goal_devices(context: ExecutionContext, stopped_revision: int) -> dict:
    """Cleanup uses the fresh stop revision; newer goals revoke its dispatches."""
    from cloud.go2.service import prepare_user_goal

    async def motion():
        try:
            return await prepare_user_goal(context)
        except Exception as exc:
            return {"result": "unknown", "physical_stop": "unknown",
                    "error": type(exc).__name__}

    async def lighting():
        try:
            return await asyncio.to_thread(_stop_lamps, context, stopped_revision)
        except Exception as exc:
            return {"lamp": {"result": "unknown", "physical_stop": "unknown",
                             "error": type(exc).__name__}}

    go2, lamps = await asyncio.gather(motion(), lighting())
    devices = {"go2": go2, **lamps}
    statuses = [receipt.get("physical_stop", "unknown") for receipt in devices.values()]
    physical_stop = ("unknown" if "unknown" in statuses else
                     "confirmed" if "confirmed" in statuses else "not_required")
    return {"physical_stop": physical_stop, "devices": devices}
