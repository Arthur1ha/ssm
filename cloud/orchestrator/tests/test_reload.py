"""Exercise the real source watcher without starting a broker or device service."""

import queue
import threading
from concurrent.futures import Future
from unittest.mock import Mock

import pytest

from cloud.orchestrator.reload import WorkerReload, watch_sources


@pytest.mark.parametrize("filename", ["agents/profile.py", ".env"])
def test_reload_cloud_code_and_configuration_only(tmp_path, filename):
    (tmp_path / "agents").mkdir()
    changed, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=watch_sources, args=(tmp_path, changed),
                              kwargs={"stop": stop}, daemon=True)
    thread.start()
    try:
        for _ in range(5):
            (tmp_path / "agents" / "data.json").write_text("{}")
            (tmp_path / ".env.example").touch()
            assert not changed.wait(0.15)
        (tmp_path / filename).touch()
        assert changed.wait(5)
    finally:
        stop.set()
        thread.join(6)


def test_wait_for_async_and_queued_work_and_recheck_last_callback():
    gate, client, events = WorkerReload(), Mock(), queue.Queue()
    assert not gate.ready(client, events)
    jobs = [Future(), Future()]
    for job in jobs:
        gate.track(job)
    gate.changed.set()
    jobs[0].set_result(None)
    assert not gate.ready(client, events)
    jobs[1].cancel()
    events.put("intent")
    assert not gate.ready(client, events)
    client.loop_stop.assert_not_called()
    events.get_nowait()
    client.loop_stop.side_effect = lambda: events.put("last intent")
    assert not gate.ready(client, events)
    client.loop_start.assert_called_once()
    events.get_nowait()
    client.loop_stop.side_effect = None
    assert gate.ready(client, events)
