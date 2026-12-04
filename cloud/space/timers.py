"""Server clock delivery for confirmed teachings; no second rule store.

Upcoming deadlines are derived from the current teaching versions. A small
atomic claim records delivery ownership, never physical execution success.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import inspect
import logging
import os
from pathlib import Path
import time

from cloud.storage.json_files import locked_directory, read_record, record_path, write_record

logger = logging.getLogger(__name__)


def _current_targets():
    from cloud.agents.common.training import service, store
    from cloud.agents.common.training.catalog import capability_matches, catalog_for
    from cloud.agents.common.training.policy import validate_definition
    from cloud.agents.common.training.responses.validation import validate_policy_definition

    records = []
    for unit_id, card in service._targets('main').items():
        catalog = catalog_for(card)
        with store.partition_lock(unit_id, space_id='main') as data:
            teachings = deepcopy(list(data['records'].values()))
            policies = deepcopy(list(data['response_policies'].values()))
        for record in teachings:
            trigger = record['definition'].get('trigger') or {}
            if (record.get('desired_status') != 'enabled' or trigger.get('event_id') != 'system.timer'
                    or record.get('unit_id') != unit_id or record.get('space_id') != 'main'
                    or not capability_matches(record, catalog)):
                continue
            try:
                validate_definition(record['definition'], catalog)
            except ValueError:
                continue
            records.append(record)
        for policy in policies:
            trigger = policy['definition']['trigger']
            if (policy['desired_status'] != 'enabled' or trigger['event_id'] != 'system.timer'
                    or policy['unit_id'] != unit_id or policy['space_id'] != 'main'
                    or policy['capability_hash'] != catalog['hash']):
                continue
            try:
                validate_policy_definition(policy['definition'], teachings, catalog)
            except ValueError:
                continue
            records.append(policy)
    return records


def _target_key(record):
    if 'policy_id' in record:
        return (record.get('unit_id'), 'response_policy', record.get('policy_id'), record.get('revision'))
    return (record.get('unit_id'), 'teaching', record.get('teaching_id'), record.get('revision'))


def _revision():
    from cloud.space.user_goals import get_goal_registry
    return get_goal_registry().current()['revision']


class TimerRuntime:
    """Emit each current version/due occurrence at most once across restarts.

    ``emit`` delivers to the existing role Graph; it must not execute hardware.
    A restart establishes a fresh future baseline, so missed occurrences never
    become catch-up actions. Tests inject records, clock and a temporary path.
    """

    def __init__(self, emit, *, read_targets=None, clock=time.time, directory=None,
                 goal_revision=None, poll_interval=.25):
        self.emit = emit
        self.read_targets = read_targets or _current_targets
        self.clock = clock
        self.goal_revision = goal_revision or _revision
        root = Path(os.getenv('SPACE_DATA_DIR', str(Path(__file__).parent / 'data')))
        self.directory = Path(directory) if directory is not None else root / 'timer_claims'
        self.poll_interval = max(.05, float(poll_interval))
        self._baseline = None
        self._pending = {}
        self._task = None
        self._deliveries = set()
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

    def start(self):
        if self._task is not None and not self._task.done():
            return self._task
        self._baseline = self.clock()
        self._pending.clear()
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name='confirmed-teaching-timers')
        return self._task

    async def stop(self):
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None
        deliveries = tuple(self._deliveries)
        for task in deliveries:
            task.cancel()
        if deliveries:
            await asyncio.gather(*deliveries, return_exceptions=True)

    async def wait_deliveries(self):
        """Observe current delivery results without stopping the server clock."""
        deliveries = tuple(self._deliveries)
        if deliveries:
            await asyncio.gather(*deliveries, return_exceptions=True)

    async def _deliver(self, event, claim):
        from cloud.agents.common.runner import invoke_blocking
        try:
            result = self.emit(deepcopy(event))
            if inspect.isawaitable(result):
                result = await result
        except asyncio.CancelledError:
            await invoke_blocking(self._settle, claim, 'delivery_cancelled')
            raise
        except Exception:
            await invoke_blocking(self._settle, claim, 'delivery_failed')
            logger.exception('Timer occurrence delivery failed: %s', event['event_id'])
        else:
            status = 'dispatched'
            if result is False:
                status = 'blocked'
            elif isinstance(result, dict):
                requested = result.get('status') or result.get('result')
                if requested in {'blocked', 'rejected', 'cancelled', 'error', 'unknown'}:
                    status = 'blocked'
                elif requested == 'skipped' or result.get('matched') is False:
                    status = 'skipped'
            await invoke_blocking(self._settle, claim, status, result)

    def _start_delivery(self, event, claim):
        task = asyncio.create_task(self._deliver(event, claim), name='timer-delivery:' + event['event_id'])
        self._deliveries.add(task)

        def finished(done):
            self._deliveries.discard(done)
            if not done.cancelled() and done.exception() is not None:
                logger.error('Timer delivery result unavailable', exc_info=done.exception())

        task.add_done_callback(finished)

    async def _read(self):
        from cloud.agents.common.runner import invoke_blocking
        if inspect.iscoroutinefunction(self.read_targets):
            return await self.read_targets()
        return await invoke_blocking(self.read_targets)

    def _claim(self, event, now):
        if 'response_policy_id' in event:
            reference = {'response_policy_id': event['response_policy_id'],
                         'response_policy_revision': event['response_policy_revision']}
            identity = (event['target_unit_id'], 'response_policy', event['response_policy_id'],
                        event['response_policy_revision'], event['due_at'])
        else:
            reference = {'teaching_id': event['teaching_id'], 'teaching_revision': event['teaching_revision']}
            identity = (event['target_unit_id'], event['teaching_id'], event['teaching_revision'], event['due_at'])
        key = hashlib.sha256('\0'.join(map(str, identity)).encode()).hexdigest()
        with locked_directory(self.directory):
            path = record_path(self.directory, key)
            if read_record(path) is not None:
                return None
            write_record(path, {'schema_version': 1, 'event_id': event['event_id'],
                'target_unit_id': event['target_unit_id'], **reference, 'due_at': event['due_at'],
                'status': 'claimed', 'claimed_at': now}, exclusive=True)
            return key

    def _settle(self, key, status, delivery=None):
        with locked_directory(self.directory):
            path = record_path(self.directory, key)
            row = read_record(path)
            if row is not None:
                if isinstance(delivery, dict):
                    row['delivery'] = {name: value for name, value in delivery.items()
                        if name in {'status', 'result', 'reason', 'error', 'matched', 'target_unit_id'}
                        and isinstance(value, (str, bool, int, float))}
                    if isinstance(delivery.get('reason'), str):
                        row['reason'] = delivery['reason']
                write_record(path, {**row, 'status': status, 'updated_at': self.clock()})

    async def poll(self):
        """Read current configuration and deliver due facts, never catch up."""
        from cloud.agents.common.runner import invoke_blocking
        from cloud.agents.common.training.timers import next_due, timer_event

        async with self._lock:
            now = self.clock()
            if self._baseline is None:
                self._baseline = now
            try:
                records = await self._read()
            except (OSError, ValueError):
                logger.warning('Timer teaching configuration unavailable', exc_info=True)
                return []
            current = {}
            for record in records:
                trigger = record.get('definition', {}).get('trigger') or {}
                if (record.get('desired_status') == 'enabled' and record.get('space_id', 'main') == 'main'
                        and trigger.get('event_id') == 'system.timer'):
                    key = _target_key(record)
                    current[key] = record
            self._pending = {key: pending for key, pending in self._pending.items() if key in current}
            emitted = []
            for key, record in current.items():
                if key not in self._pending:
                    try:
                        due = next_due(record['definition']['trigger'], record,
                                       max(record['updated_at'], self._baseline))
                    except (TypeError, ValueError):
                        continue
                    self._pending[key] = due
                else:
                    due = self._pending[key]
                if due is None or due > now:
                    continue
                # Advance first; an exception cannot repeatedly claim the same
                # occurrence, and late wakeups skip rather than replay actions.
                self._pending[key] = next_due(record['definition']['trigger'], record,
                                               max(now, due))
                if due <= self._baseline:
                    continue
                try:
                    # Re-read after waking: an edited/deleted teaching must not
                    # be dispatched from the scheduler's earlier snapshot.
                    latest = next((row for row in await self._read() if
                        _target_key(row) == key
                        and row.get('desired_status') == 'enabled'), None)
                    if latest is None or latest['definition'] != record['definition']:
                        continue
                    event = timer_event(latest, due, goal_revision=self.goal_revision(), now=now)
                    claim = await invoke_blocking(self._claim, event, now)
                    if claim is None:
                        continue
                    if now - due >= 5:
                        await invoke_blocking(self._settle, claim, 'skipped',
                                              {'reason': 'timer_event_expired'})
                        continue
                    if self._stop.is_set():
                        await invoke_blocking(self._settle, claim, 'skipped', {'reason': 'runtime_stopped'})
                        continue
                    self._start_delivery(event, claim)
                    emitted.append(event)
                except (OSError, ValueError):
                    logger.warning('Timer occurrence unavailable', exc_info=True)
            return emitted

    async def _run(self):
        while not self._stop.is_set():
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:
                # A transient reader/delivery bookkeeping fault must not end
                # the server clock. Claimed occurrences remain occupied.
                logger.exception('Timer scheduling pass failed')
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass
