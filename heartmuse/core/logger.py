"""事件日志：JSONL 落盘 + 内存最近记录（供工作人员界面读取）。

每次演示必须能还原：选了哪条消息、何时接触、哪根手指、重发参数、求助/故障/急停。
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List


class EventLogger:
    def __init__(self, path: str | Path, echo_console: bool = True, memory_limit: int = 500):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo_console = echo_console
        self._lock = threading.Lock()
        self._recent: Deque[Dict[str, Any]] = deque(maxlen=memory_limit)
        self._seq = 0

    def log(self, name: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            self._seq += 1
            record = {
                "seq": self._seq,
                "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
                "monotonic_ms": int(time.monotonic() * 1000),
                "event": name,
            }
            data = dict(fields)
            if "event" in data:  # 防止业务字段覆盖日志类型
                data["event_value"] = data.pop("event")
            record.update(data)
            self._recent.append(record)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.echo_console:
            print(f"[{record['ts']}] {name} {fields if fields else ''}")
        return record

    def recent(self, limit: int = 100, since_seq: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            items = [r for r in self._recent if r["seq"] > since_seq]
        return items[-limit:]

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq
