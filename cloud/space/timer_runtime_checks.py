"""Server timers use confirmed versions and temporary delivery claims only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest

from cloud.space.timers import TimerRuntime

async def observed_poll(scheduler):
    queued = await scheduler.poll()
    await scheduler.wait_deliveries()
    return queued


BASE = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()


def teaching(kind='delay', revision=1, **where):
    fields = {'delay': {'minutes': 1}, 'daily': {'time': '00:01'},
              'once': {'at': '2026-12-01T00:01'}}[kind]
    return {'unit_id': 'lamp', 'space_id': 'main', 'teaching_id': 'timer_teaching',
            'revision': revision, 'desired_status': 'enabled', 'updated_at': BASE,
            'definition': {'trigger': {'event_id': 'system.timer',
                'where': {'kind': kind, 'timezone': 'UTC', **fields, **where}}}}


def runtime(tmp_path, records, clock, sent, **kwargs):
    return TimerRuntime(sent.append, read_targets=lambda: deepcopy(records),
        clock=lambda: clock[0], directory=tmp_path / 'claims', goal_revision=lambda: 7, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['delay', 'daily', 'once'])
async def test_future_due_emits_one_fact_with_exact_version_and_no_device_call(tmp_path, kind):
    records, clock, sent = [teaching(kind)], [BASE + 1], []
    scheduler = runtime(tmp_path, records, clock, sent)
    assert await observed_poll(scheduler) == []
    clock[0] = BASE + 60
    assert len(await observed_poll(scheduler)) == 1
    assert len(sent) == 1
    assert sent[0]['target_unit_id'] == 'lamp'
    assert sent[0]['teaching_revision'] == 1
    assert sent[0]['due_at'] == BASE + 60
    assert sent[0]['goal_revision'] == 7
    await observed_poll(scheduler)
    assert len(sent) == 1
    claim = json.loads(next((tmp_path / 'claims').glob('*.json')).read_text())
    assert claim['status'] == 'dispatched'
    assert 'result' not in claim


@pytest.mark.asyncio
async def test_restart_and_late_wakeup_never_replay_missed_occurrences(tmp_path):
    records, clock, sent = [teaching('once')], [BASE + 61], []
    scheduler = runtime(tmp_path, records, clock, sent)
    await observed_poll(scheduler)
    assert sent == []
    records[:] = [teaching('daily')]
    clock[0] = BASE + 1
    scheduler = runtime(tmp_path, records, clock, sent)
    await observed_poll(scheduler)
    clock[0] = BASE + 70
    await observed_poll(scheduler)
    assert sent == []
    claims = list((tmp_path / 'claims').glob('*.json'))
    assert len(claims) == 1
    missed = json.loads(claims[0].read_text())
    assert missed['status'] == 'skipped'
    assert missed['reason'] == 'timer_event_expired'
    assert missed['delivery']['reason'] == 'timer_event_expired'
    assert missed['due_at'] == BASE + 60
    await observed_poll(scheduler)
    assert len(list((tmp_path / 'claims').glob('*.json'))) == 1
    clock[0] = BASE + 86400 + 60
    await observed_poll(scheduler)
    assert len(sent) == 1 and sent[0]['due_at'] == clock[0]


@pytest.mark.asyncio
async def test_edit_disable_delete_revoke_original_schedule(tmp_path):
    records, clock, sent = [teaching()], [BASE + 1], []
    scheduler = runtime(tmp_path, records, clock, sent)
    await observed_poll(scheduler)
    records[0] = {**teaching(revision=2), 'updated_at': BASE + 30}
    clock[0] = BASE + 30
    await observed_poll(scheduler)
    clock[0] = BASE + 60
    await observed_poll(scheduler)
    assert sent == []
    clock[0] = BASE + 90
    await observed_poll(scheduler)
    assert [item['teaching_revision'] for item in sent] == [2]
    records[0] = {**teaching(revision=3), 'updated_at': BASE + 90}
    await observed_poll(scheduler)
    records[0]['desired_status'] = 'disabled'
    clock[0] = BASE + 150
    await observed_poll(scheduler)
    records.clear()
    await observed_poll(scheduler)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_recheck_revocation_at_due_before_claim(tmp_path):
    clock, sent, reads = [BASE + 1], [], [0]

    def targets():
        reads[0] += 1
        return [teaching()] if reads[0] < 3 else []

    scheduler = TimerRuntime(sent.append, read_targets=targets, clock=lambda: clock[0],
        directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await observed_poll(scheduler)
    clock[0] = BASE + 60
    await observed_poll(scheduler)
    assert sent == []
    assert not (tmp_path / 'claims').exists()


@pytest.mark.asyncio
async def test_atomic_claim_deduplicates_two_instances_and_failed_delivery(tmp_path):
    records, clock, sent = [teaching()], [BASE + 1], []
    first = runtime(tmp_path, records, clock, sent)
    second = runtime(tmp_path, records, clock, sent)
    await asyncio.gather(observed_poll(first), observed_poll(second))
    clock[0] = BASE + 60
    await asyncio.gather(observed_poll(first), observed_poll(second))
    assert len(sent) == 1
    # Even if a process sees the same future schedule again, the durable claim
    # keeps the old delivery occupied rather than producing another action.
    clock[0] = BASE + 1
    third = runtime(tmp_path, records, clock, sent)
    await observed_poll(third)
    clock[0] = BASE + 60
    await observed_poll(third)
    assert len(sent) == 1

    def fail(_event):
        raise RuntimeError('delivery unavailable')

    records[0] = teaching(revision=2)
    clock[0] = BASE + 1
    failed = TimerRuntime(fail, read_targets=lambda: records, clock=lambda: clock[0],
        directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await observed_poll(failed)
    clock[0] = BASE + 60
    await observed_poll(failed)
    await observed_poll(failed)
    statuses = {json.loads(path.read_text())['status'] for path in (tmp_path / 'claims').glob('*.json')}
    assert statuses == {'dispatched', 'delivery_failed'}


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['blocked', 'skipped'])
async def test_delivery_summary_is_observable_and_never_becomes_physical_success(tmp_path, status):
    clock = [BASE + 1]
    calls = []

    async def emit(event):
        calls.append(event)
        return {'status': status, 'reason': 'current_device_gate'}

    scheduler = TimerRuntime(emit, read_targets=lambda: [teaching()], clock=lambda: clock[0],
        directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await observed_poll(scheduler)
    clock[0] = BASE + 60
    assert len(await observed_poll(scheduler)) == 1
    await observed_poll(scheduler)
    row = json.loads(next((tmp_path / 'claims').glob('*.json')).read_text())
    assert row['status'] == status and row['delivery']['reason'] == 'current_device_gate'
    assert len(calls) == 1 and 'result' not in row


@pytest.mark.asyncio
async def test_start_stop_is_idempotent_and_has_no_catchup(tmp_path):
    clock, sent = [BASE + 61], []
    scheduler = runtime(tmp_path, [teaching('once')], clock, sent, poll_interval=.05)
    task = scheduler.start()
    assert scheduler.start() is task
    await asyncio.sleep(.1)
    await scheduler.stop()
    assert task.done() and sent == []


@pytest.mark.asyncio
async def test_slow_graph_delivery_does_not_block_other_due_or_next_day(tmp_path):
    clock, records, sent = [BASE + 1], [{**teaching('daily'), 'teaching_id': 'slow'}], []
    entered, release, fast = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def emit(event):
        sent.append(event)
        if event['teaching_id'] == 'slow' and not entered.is_set():
            entered.set()
            await release.wait()
        else:
            fast.set()
        return {'status': 'dispatched'}

    scheduler = TimerRuntime(emit, read_targets=lambda: deepcopy(records), clock=lambda: clock[0],
        directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await scheduler.poll()
    clock[0] = BASE + 59
    records.append({**teaching(minutes=.05), 'teaching_id': 'fast', 'updated_at': clock[0]})
    await scheduler.poll()
    clock[0] = BASE + 60
    await asyncio.wait_for(scheduler.poll(), 1)
    await asyncio.wait_for(entered.wait(), 1)
    assert not release.is_set()
    clock[0] = BASE + 62
    await asyncio.wait_for(scheduler.poll(), 1)
    await asyncio.wait_for(fast.wait(), 1)
    assert any(event['teaching_id'] == 'fast' for event in sent)
    clock[0] = BASE + 86460
    await asyncio.wait_for(scheduler.poll(), 1)
    await asyncio.sleep(.01)
    assert len([event for event in sent if event['teaching_id'] == 'slow']) == 2
    release.set()
    await scheduler.wait_deliveries()
    await scheduler.stop()


@pytest.mark.asyncio
async def test_running_confirmation_short_delay_survives_first_scan_lag_but_restart_does_not_catch_up(tmp_path):
    clock, records, sent = [BASE], [], []
    scheduler = runtime(tmp_path, records, clock, sent)
    await observed_poll(scheduler)
    records.append({**teaching(minutes=.01), 'updated_at': BASE + 10})
    clock[0] = BASE + 10.8
    await observed_poll(scheduler)
    assert len(sent) == 1 and sent[0]['due_at'] == BASE + 10.6
    restarted_sent = []
    restarted = runtime(tmp_path / 'restarted', records, clock, restarted_sent)
    await observed_poll(restarted)
    assert restarted_sent == []


@pytest.mark.asyncio
async def test_stop_cancels_inflight_delivery_and_keeps_original_claim_occupied(tmp_path):
    clock, calls, entered = [BASE + 1], [], asyncio.Event()

    async def emit(event):
        calls.append(event)
        entered.set()
        await asyncio.Event().wait()

    scheduler = TimerRuntime(emit, read_targets=lambda: [teaching()], clock=lambda: clock[0],
        directory=tmp_path / 'claims', goal_revision=lambda: 7)
    await scheduler.poll()
    clock[0] = BASE + 60
    await scheduler.poll()
    await entered.wait()
    await asyncio.wait_for(scheduler.stop(), 1)
    row = json.loads(next((tmp_path / 'claims').glob('*.json')).read_text())
    assert row['status'] == 'delivery_cancelled' and len(calls) == 1
    clock[0] = BASE + 1
    another = runtime(tmp_path, [teaching()], clock, [])
    await observed_poll(another)
    clock[0] = BASE + 60
    assert await observed_poll(another) == []


@pytest.mark.asyncio
async def test_unexpected_scan_failure_does_not_permanently_end_server_clock(tmp_path):
    reads, recovered = [0], asyncio.Event()
    loop = asyncio.get_running_loop()

    def targets():
        reads[0] += 1
        if reads[0] == 1:
            raise RuntimeError('temporary reader failure')
        loop.call_soon_threadsafe(recovered.set)
        return []

    scheduler = TimerRuntime(lambda _event: None, read_targets=targets,
        directory=tmp_path / 'claims', poll_interval=.05)
    task = scheduler.start()
    await asyncio.wait_for(recovered.wait(), 1)
    assert not task.done() and reads[0] >= 2
    await scheduler.stop()
