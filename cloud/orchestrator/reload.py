"""Reload the entire worker between jobs, including lazily imported roles."""

import logging
import threading
from pathlib import Path

from watchfiles import watch

logger = logging.getLogger(__name__)


def watch_sources(root: Path, changed: threading.Event, *, stop=None):
    def source(_change, path):
        file = Path(path)
        return file.suffix == ".py" or file == root / ".env"

    for batch in watch(root, watch_filter=source, stop_event=stop, step=300):
        if batch:
            logger.info("云端代码或配置已更新，等待已接收的任务完成后重载")
            changed.set()
            return


class WorkerReload:
    def __init__(self):
        self.changed = threading.Event()
        self._lock = threading.Lock()
        self._jobs = set()

    def track(self, future):
        with self._lock:
            self._jobs.add(future)
        future.add_done_callback(self._finished)

    def _finished(self, future):
        with self._lock:
            self._jobs.discard(future)

    def idle(self, queue):
        with self._lock:
            return not self._jobs and queue.empty()

    def ready(self, client, queue):
        if not self.changed.is_set() or not self.idle(queue):
            return False
        # Join the MQTT callback thread before the final idle check. A message
        # already being accepted can enqueue work as loop_stop drains packets.
        client.loop_stop()
        if not self.idle(queue):
            client.loop_start()
            return False
        return True
