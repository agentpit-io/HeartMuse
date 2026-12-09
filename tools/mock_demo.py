#!/usr/bin/env python3
"""无硬件全链路演示：模拟工作人员选消息 + 用户触摸手指。

用法：
    python tools/mock_demo.py

演示内容：
    1. 选「请稍等」→ 发送 → 模拟拇指短按 → 确认
    2. 选「有人来了」→ 发送 → 模拟食指短按 → 减速重发 → 拇指短按 → 确认
    3. 选「帮助已收到」→ 发送 → 模拟中指短按 → 需要喝水
    4. 进入输入模式 → 模拟任意手指长按 → 求助
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.core.engine import Engine
from heartmuse.core.hand_io import MockBackend
from heartmuse.core.types import FINGER_NAMES, Finger


def wait_until(engine: Engine, predicate, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate(engine.status()):
            return True
        time.sleep(0.05)
    return False


def wait_state(engine: Engine, state: str, timeout: float = 12.0) -> bool:
    return wait_until(engine, lambda s: s["state"] == state, timeout)


def tap(engine: Engine, finger: Finger, hold_ms: int = 250) -> None:
    backend = engine.hand.backend
    assert isinstance(backend, MockBackend)
    backend.inject_touch([int(finger)], value=200, cells=8)
    time.sleep(hold_ms / 1000.0)
    backend.clear_touch()


def scenario(engine: Engine) -> None:
    print("\n== 场景 1：请稍等 → 拇指短按确认")
    assert engine.select_message("WAIT")
    assert engine.send()
    assert wait_state(engine, "INPUT"), engine.status()
    tap(engine, Finger.THUMB)
    assert wait_state(engine, "CONFIRMED"), engine.status()
    print("   state =", engine.status()["state"], "| badge =", engine.status()["badge"]["text"])

    print("\n== 场景 2：有人来了 → 食指短按重复 → 拇指确认")
    assert engine.select_message("SOMEONE")
    assert engine.send()
    assert wait_state(engine, "INPUT"), engine.status()
    tap(engine, Finger.INDEX)
    # 等重发真正发生并再次进入输入状态（而不是停留在上一次的 INPUT）
    assert wait_until(
        engine,
        lambda s: s["repeat_count"] >= 1 and s["state"] == "INPUT",
        timeout=12.0,
    ), engine.status()
    status = engine.status()
    print("   重发次数 =", status["repeat_count"], "| state =", status["state"])
    tap(engine, Finger.THUMB)
    assert wait_state(engine, "CONFIRMED"), engine.status()
    print("   state =", engine.status()["state"], "| badge =", engine.status()["badge"]["text"])

    print("\n== 场景 3：帮助已收到 → 中指短按 → 需要喝水")
    assert engine.select_message("HELP_RECEIVED")
    assert engine.send()
    assert wait_state(engine, "INPUT"), engine.status()
    tap(engine, Finger.MIDDLE)
    assert wait_state(engine, "NEED_ALERT"), engine.status()
    status = engine.status()
    print("   state =", status["state"], "| badge =", status["badge"]["text"])
    assert engine.clear_alert()

    print("\n== 场景 4：任意手指长按 → 求助")
    assert engine.start_input(), engine.status()
    backend = engine.hand.backend
    assert isinstance(backend, MockBackend)
    backend.inject_touch([int(Finger.RING)], value=200, cells=8)
    time.sleep(1.1)
    backend.clear_touch()
    assert wait_state(engine, "HELP"), engine.status()
    status = engine.status()
    print("   state =", status["state"], "| badge =", status["badge"]["text"])


def main() -> None:
    engine = Engine.build(backend="mock", start=True)
    try:
        scenario(engine)
        print("\n演示完成。事件日志见 logs/events.jsonl")
    finally:
        engine.close()


if __name__ == "__main__":
    main()
