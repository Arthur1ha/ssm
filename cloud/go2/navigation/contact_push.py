"""Scoped contact motion for an observed cargo, using the existing Move tool.

Only the cargo executor enters this scope. It is not a model/browser parameter,
does not edit the shared map, and cannot outlive its original device session.
"""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass

from cloud.go2.connection import go2
from cloud.go2.control import control_lease
from cloud.observability import emit_agent_event


_contact = ContextVar('go2_contact_push', default=None)


@dataclass
class ContactMotion:
    context: object
    connection: object
    odom_session: str
    lease_generation: int
    active: bool = True

    def owns_lease(self):
        owner = control_lease.snapshot()
        return (owner is not None and owner.owner_session_id == self.context.session_id
                and owner.generation == self.lease_generation)

    def owns_connection(self):
        return (go2.is_connected and go2._conn is self.connection
                and go2._odom_session_id == self.odom_session)

    def owns_goal(self):
        from cloud.space.user_goals import get_goal_registry
        return get_goal_registry().is_current(self.context.goal_revision)

    def check(self):
        from cloud.go2.tools.executor import validate_execution_context
        validate_execution_context(self.context)
        if not self.active or not self.owns_connection() or not self.owns_lease() or not self.owns_goal():
            raise ValueError('contact_push_ownership_changed')


def current_contact_motion(context, direction):
    scope = _contact.get()
    if scope is None:
        return None
    if direction != 'forward' or context is not scope.context:
        raise ValueError('contact_push_requires_original_forward_motion')
    scope.check()
    return scope


async def execute_contact_push(context, operation):
    """Disable avoidance for one forward operation, stop, then restore it.

    The operation retains the normal tool's training, ledger and physical receipts.
    Cancellation waits for cleanup; late cleanup never writes a replacement device
    connection. A timed-out SET may have changed the robot, so restoration is
    attempted even when disabling never returns a successful response.
    """
    from cloud.go2.navigation.navigator import navigator
    from cloud.go2.tools.executor import validate_execution_context

    validate_execution_context(context)
    lease = control_lease.heartbeat(context)
    scope = ContactMotion(context, go2._conn, go2._odom_session_id, lease.generation)
    scope.check()
    expected = getattr(go2, '_avoidance_restore_expected', None)
    if expected is not None:
        await go2.set_avoidance_switch(expected, connection=scope.connection)
        scope.check()
        go2._avoidance_restore_expected = None
    before = await go2.read_avoidance_switch()
    scope.check()
    if before.get('result') != 'ok' or type(before.get('enabled')) is not bool:
        return {'result': 'blocked', 'reason': 'avoidance_switch_unknown',
                'message': '未能读取原避障设置，本次推送未开始。'}
    report = {'before': before['enabled'], 'disabled': False, 'restored': False}
    movement, changed, token = None, False, None
    try:
        if before['enabled']:
            changed = True
            await go2.set_avoidance_switch(False, connection=scope.connection)
        scope.check()
        report['disabled'] = True
        token = _contact.set(scope)
        emit_agent_event('navigation.progress', phase='contact_push_started', avoidance=report.copy())
        movement = await operation()
    except (ValueError, RuntimeError, TimeoutError) as exc:
        movement = {'result': 'blocked', 'reason': str(exc) or type(exc).__name__,
                    'message': '本次接触推送已停止，保留避障切换与运动的实际结果。'}
    finally:
        scope.active = False
        if token is not None:
            _contact.reset(token)

        async def cleanup():
            owned = scope.owns_connection() and scope.owns_lease() and scope.owns_goal()
            if owned:
                if movement is None or (movement.get('stop') or {}).get('result') != 'ok':
                    try:
                        report['stop'] = await navigator.stop_and_confirm(owner_session_id=context.session_id,
                            lease_generation=scope.lease_generation)
                    except (ValueError, RuntimeError, TimeoutError) as exc:
                        report['stop'] = {'result': 'accepted', 'reason': 'stop_unconfirmed',
                                          'error': str(exc) or type(exc).__name__}
            # Stop confirmation yields. Never let an old cleanup restore the
            # switch, clear pending recovery, or freeze a replacement lease.
            owned = scope.owns_connection() and scope.owns_lease() and scope.owns_goal()
            if changed and owned:
                try:
                    await go2.set_avoidance_switch(before['enabled'], connection=scope.connection)
                    if scope.owns_connection() and scope.owns_lease() and scope.owns_goal():
                        report['restored'] = True
                        go2._avoidance_restore_expected = None
                    else:
                        report['restore_error'] = 'contact_push_ownership_changed'
                except (ValueError, RuntimeError, TimeoutError) as exc:
                    report['restore_error'] = str(exc) or type(exc).__name__
                    if scope.owns_connection() and scope.owns_lease():
                        go2._avoidance_restore_expected = before['enabled']
            elif not changed:
                report['restored'] = True
            else:
                report['restore_error'] = ('avoidance_connection_changed' if not scope.owns_connection()
                                           else 'contact_push_ownership_changed')
                if scope.owns_connection() and scope.owns_lease():
                    go2._avoidance_restore_expected = before['enabled']
            stop = (movement or {}).get('stop') or report.get('stop') or {}
            if not report['restored'] or stop.get('result') != 'ok':
                control_lease.hold_for_handoff(lease)
            emit_agent_event('navigation.progress', phase='contact_push_finished', avoidance=report.copy())

        cleanup_task = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            await cleanup_task
            raise
    movement = {**movement, 'avoidance': report}
    if not movement.get('stop') and report.get('stop'):
        movement['stop'] = report['stop']
    if not report['restored']:
        return {**movement, 'result': 'unknown', 'reason': 'avoidance_restore_unconfirmed',
                'message': '本次运动回执已保留，但原避障设置尚未确认恢复。'}
    if (movement.get('stop') or {}).get('result') != 'ok':
        return {**movement, 'result': 'unknown', 'reason': 'stop_unconfirmed'}
    return movement
