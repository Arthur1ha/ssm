"""Recorded lamp experiences shared by the role across user sessions."""

import json
import math
import threading
import time
import fcntl
from collections import deque

from cloud.esp32.paths import EPISODES_FILE
from cloud.space.execution import ExecutionContext

_lock = threading.RLock()


def _entry(line: str) -> dict:
    row = json.loads(line)
    if (not isinstance(row, dict) or type(row.get('ts')) not in (int, float)
            or not math.isfinite(row['ts'])
            or not all(isinstance(row.get(key), str) for key in ('kind', 'detail', 'result'))):
        raise ValueError('invalid lamp episode')
    return row


def recent(limit: int = 20) -> list[dict]:
    """Read the same role history regardless of request actor/persist flags."""
    limit = max(1, min(limit, 50))
    with _lock:
        try:
            with EPISODES_FILE.open(encoding="utf-8") as stream:
                lines = deque(stream, maxlen=limit)
            return [_entry(line) for line in lines if line.strip()]
        except (OSError, ValueError):
            return []


def add_dialogue(run_id: str, user_text: str, response: str, context: ExecutionContext) -> bool:
    """Append one completed user conversation; replay keeps its original row."""
    if (context.origin_kind != "user_delegated" or not run_id
            or not user_text.strip() or not response.strip()):
        return False
    entry = {"ts": time.time(), "kind": "DIALOGUE", "run_id": run_id,
             "detail": f"用户：{user_text.strip()[:700]}\n灯：{response.strip()[:700]}",
             "result": "completed"}
    with _lock:
        EPISODES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with EPISODES_FILE.with_suffix('.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if EPISODES_FILE.exists():
                    with EPISODES_FILE.open(encoding='utf-8') as existing:
                        for line in existing:
                            if line.strip():
                                row = _entry(line)
                                if row.get('kind') == 'DIALOGUE' and row.get('run_id') == run_id:
                                    return False
                with EPISODES_FILE.open('a', encoding='utf-8') as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
                    stream.flush()
                return True
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
