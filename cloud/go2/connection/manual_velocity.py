"""Resample continuous controls; the connection owns all velocity deadlines."""

import asyncio
import logging

from cloud.go2.connection.fsm import CommandBlocked
from cloud.go2.motion import slew_velocity

logger = logging.getLogger(__name__)

_INTERVAL_S = 1 / 30


class ManualVelocityControl:
    def _init_manual_velocity(self):
        self._manual_velocity_handle = None
        self._manual_velocity_connection = None
        self._manual_velocity_current = (0.0, 0.0, 0.0)
        self._manual_velocity_target = (0.0, 0.0, 0.0)
        self._manual_velocity_guard = None
        self._manual_velocity_at = 0.0

    def _cancel_manual_velocity(self):
        active = self._manual_velocity_connection is not None
        if self._manual_velocity_handle is not None:
            self._manual_velocity_handle.cancel()
        self._init_manual_velocity()
        self._velocity_deadlines.input_at = None
        return active

    def _stop_manual_velocity(self):
        if self._manual_velocity_connection is self._conn and self._conn and self.is_connected:
            try:
                self.move_velocity(0, 0, 0)
                return
            except (ValueError, RuntimeError):
                logger.warning('manual velocity stop could not be sent before disconnect')
        self._cancel_manual_velocity()

    def manual_velocity(self, vx, vy, vyaw, *, can_continue, deadman_s=1.0):
        """Resample joystick targets using navigation's physical motion policy."""
        target = (vx, vy, vyaw)
        self._validate_velocity(*target)
        if not any(target):
            return self.move_velocity(0, 0, 0)
        if not self.is_connected or not self._conn:
            raise RuntimeError('Go2 not connected')
        if not self._move_control_active:
            raise CommandBlocked('请先进入移动控制')
        if not can_continue():
            raise CommandBlocked('control_lease_lost')
        body = self._validate_motion('Move', dict(zip(('x', 'y', 'z'), target)))
        if self.motion_preparation_required:
            raise CommandBlocked('gait_preparation_required')
        if self._command_lock.locked():
            raise CommandBlocked('command_in_flight')
        loop = asyncio.get_running_loop()
        self._velocity_deadlines.received(loop.time(), deadman_s)
        input_deadline = self._velocity_deadlines.input_at
        if self._manual_velocity_connection is None:
            first = slew_velocity((0, 0, 0), target, _INTERVAL_S)
            self.move_velocity(*first, source='joystick')
            self._manual_velocity_current = first
            self._manual_velocity_connection = self._conn
            self._manual_velocity_at = loop.time()
        self._manual_velocity_target = target
        self._manual_velocity_guard = can_continue
        # Input validity and physical output liveness are separate clocks,
        # managed by one connection-owned earliest-expiry watchdog.
        self._velocity_deadlines.input_at = input_deadline
        self._arm_velocity_watchdog()
        if self._manual_velocity_handle is None:
            self._manual_velocity_handle = loop.call_later(_INTERVAL_S, self._tick_manual_velocity)
        return {'result': 'accepted', 'confirmation': 'transport', 'body_state': body}

    def _tick_manual_velocity(self):
        self._manual_velocity_handle = None
        if not self.is_connected or self._conn is not self._manual_velocity_connection:
            self._cancel_manual_velocity()
            return
        try:
            if not self._move_control_active or not self._manual_velocity_guard():
                raise CommandBlocked('manual_control_ended')
            if self._command_lock.locked():
                raise CommandBlocked('command_in_flight')
            self._validate_motion('Move', dict(zip(('x', 'y', 'z'), self._manual_velocity_target)))
            if self.motion_preparation_required:
                raise CommandBlocked('gait_preparation_required')
            loop = asyncio.get_running_loop()
            # A stalled event loop must not turn elapsed time into a speed jump.
            dt = min(loop.time() - self._manual_velocity_at, 2 * _INTERVAL_S)
            self._manual_velocity_at = loop.time()
            velocity = slew_velocity(self._manual_velocity_current, self._manual_velocity_target, dt)
            self._write_velocity(*velocity, source='joystick', manual_tick=True)
            self._manual_velocity_current = velocity
            self._manual_velocity_handle = loop.call_later(_INTERVAL_S, self._tick_manual_velocity)
        except (ValueError, RuntimeError):
            # Losing posture evidence, ownership or transport ends the stream.
            # Stop bypasses the ramp and remains available without body evidence.
            try:
                self.move_velocity(0, 0, 0)
            except (ValueError, RuntimeError):
                self._cancel_manual_velocity()
                logger.warning('manual velocity stop could not be sent')
