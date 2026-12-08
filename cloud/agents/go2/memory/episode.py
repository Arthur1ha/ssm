"""情节记忆：事件流的读写与持久化（按天 JSONL 文件）。"""
import json
import logging
import math
import time
import fcntl
import threading
from collections import deque
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import NotRequired, Optional, TypedDict

from cloud.go2.paths import MEMORY_DIR
from cloud.space.execution import ExecutionContext, current_context

logger = logging.getLogger(__name__)

_EPISODES_DIR = MEMORY_DIR / "episodes"
_RETENTION_DAYS = 7
_UNSUMMARIZED_RETENTION_DAYS = 30
_BUFFER_SIZE = 20


class EventType(str, Enum):
    ACTION_TAKEN   = "ACTION_TAKEN"
    USER_COMMAND   = "USER_COMMAND"
    OBSERVATION    = "OBSERVATION"
    AGENT_RESPONSE = "AGENT_RESPONSE"
    IDENTITY_CHANGE = "IDENTITY_CHANGE"
    DIALOGUE = "DIALOGUE"


class MemoryEntry(TypedDict):
    ts:         float
    event_type: str
    content:    str
    run_id:     NotRequired[str]


def _fmt_ts(ts: float) -> str:
    """将 Unix 时间戳转为人类可读的相对时间标签。"""
    now = time.time()
    dt = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    diff = now - ts
    if dt.date() == today:
        if diff < 60:
            return f"{int(diff)}秒前"
        if diff < 3600:
            return f"{int(diff // 60)}分钟前"
        return f"今天 {dt.strftime('%H:%M')}"
    if dt.date() == today - timedelta(days=1):
        return f"昨天 {dt.strftime('%H:%M')}"
    return dt.strftime("%m-%d %H:%M")


def _day_file(date_str: str, episodes_dir: Path) -> Path:
    return episodes_dir / f"{date_str}.jsonl"


def read_day(date_str: str, episodes_dir: Optional[Path] = None) -> list[MemoryEntry]:
    """读取指定日期文件的全部事件，无文件返回空列表。供 daily_summary 调用。"""
    d = Path(episodes_dir) if episodes_dir else _EPISODES_DIR
    f = _day_file(date_str, d)
    if not f.exists():
        return []
    out: list[MemoryEntry] = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            entry = json.loads(line)
            if (not isinstance(entry, dict)
                    or type(entry.get('ts')) not in (int, float)
                    or not math.isfinite(entry['ts'])
                    or not isinstance(entry.get('event_type'), str)
                    or not isinstance(entry.get('content'), str)):
                raise ValueError('invalid episode entry')
            out.append(entry)
    return out


class EpisodeMemory:
    """情节记忆：内存缓冲 + 按天 JSONL 持久化，跨会话保留 7 天。"""

    def __init__(self, episodes_dir: Optional[Path] = None) -> None:
        self._dir = Path(episodes_dir) if episodes_dir else _EPISODES_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        self._buffer: deque[MemoryEntry] = deque(maxlen=_BUFFER_SIZE)
        self._write_lock = threading.RLock()
        self._cleanup_old()
        self._load_recent()

    @property
    def episodes_dir(self) -> Path:
        return self._dir

    def _cleanup_old(self) -> None:
        today = datetime.now().date()
        cutoff = today - timedelta(days=_RETENTION_DAYS)
        hard_cutoff = today - timedelta(days=_UNSUMMARIZED_RETENTION_DAYS)
        deleted = 0
        for f in self._dir.glob("*.jsonl"):
            try:
                d = datetime.strptime(f.stem, "%Y-%m-%d").date()
            except ValueError:
                continue
            summary = self._dir.parent / "summaries" / f"{f.stem}.md"
            summarized = summary.exists() and summary.stat().st_size > 0
            if d < hard_cutoff or (d < cutoff and summarized):
                f.unlink()
                deleted += 1
        if deleted:
            logger.info("[EpisodeMemory] 清理已摘要或超过保留期的文件 %d 个", deleted)

    def _load_recent(self) -> None:
        today = datetime.now().date()
        entries: list[MemoryEntry] = []
        for offset in (1, 0):  # 先昨天再今天，保证时间升序
            date_str = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
            try:
                entries.extend(read_day(date_str, self._dir))
            except (OSError, ValueError):
                logger.warning("[EpisodeMemory] 近期事件不可读，保留原文件 date=%s", date_str)
        for e in entries[-_BUFFER_SIZE:]:
            self._buffer.append(e)
        logger.info("[EpisodeMemory] 加载历史记录 %d 条", len(self._buffer))

    def add(self, event_type: EventType, content: str) -> bool:
        """写入一条事件，同时追加到当天 JSONL 文件。"""
        # Recording a user-delegated experience is independent of device/write
        # permissions. Background autonomous callbacks do not become user facts.
        if current_context().origin_kind not in {"user_delegated", "system"}:
            return False
        entry: MemoryEntry = {
            "ts":         time.time(),
            "event_type": event_type.value,
            "content":    content,
        }
        self._append_entry(entry)
        logger.debug("[EpisodeMemory] +%s %s", event_type.value, content)
        return True

    def add_dialogue(self, run_id: str, user_text: str, response: str,
                     context: ExecutionContext) -> bool:
        """Save one completed user dialogue, keyed by its durable run ID."""
        if (context.origin_kind != "user_delegated" or not run_id
                or not user_text.strip() or not response.strip()):
            return False
        entry: MemoryEntry = {
            "ts": time.time(), "event_type": EventType.DIALOGUE.value,
            "content": f"用户：{user_text.strip()[:700]}\nGo2：{response.strip()[:700]}",
            "run_id": run_id,
        }
        return self._append_entry(entry, deduplicate=True)

    def _append_entry(self, entry: MemoryEntry, *, deduplicate: bool = False) -> bool:
        day = datetime.fromtimestamp(entry["ts"]).strftime("%Y-%m-%d")
        path = _day_file(day, self._dir)
        with self._write_lock:
            with (self._dir / f"{day}.lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    if deduplicate and path.exists():
                        for row in read_day(day, self._dir):
                            if (row.get("run_id") == entry.get("run_id")
                                    and row.get("event_type") == entry["event_type"]):
                                return False
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                        stream.flush()
                    self._buffer.append(entry)
                    return True
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def entries(self) -> list[MemoryEntry]:
        """返回内存缓冲中的最近事件列表。"""
        return list(self._buffer)

    def format_context(self) -> str:
        """最近 N 条事件的文本摘要，供 reactive/drive 即时决策使用。接口不变。"""
        if not self._buffer:
            return "（暂无近期事件）"
        lines = [f"[{_fmt_ts(e['ts'])}] {e['content']}" for e in reversed(self._buffer)]
        return "最近事件（最新在前）：\n" + "\n".join(lines)

    def format_today(self) -> str:
        """今天所有事件的文本摘要，供 agent 回答用户问题使用。"""
        today = datetime.now().strftime("%Y-%m-%d")
        rows = read_day(today, self._dir)
        if not rows:
            return "（今天暂无记录）"
        lines = [f"[{_fmt_ts(r['ts'])}] {r['content']}" for r in rows]
        return "今天的事件记录：\n" + "\n".join(lines)


episode_memory = EpisodeMemory()
