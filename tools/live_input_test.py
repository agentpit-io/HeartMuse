#!/usr/bin/env python3
"""真机联调：只读识别测试，不做任何主动动作。

用法：
    python tools/live_input_test.py --seconds 60          # 真机
    python tools/live_input_test.py --seconds 20 --mock   # mock 自测

操作：
    拇指短按 → 应识别 ACK_YES
    食指短按 → 应识别 REPEAT
    中指短按 → 应识别 NEED_WATER
    任意手指长按 0.8 秒以上 → 应识别 HELP

安全说明：本工具只打印识别结果，不把事件交给对话状态机，
因此不会触发任何重发或运动。启动时会低速张开一次到已知姿态，
之后手保持静止。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.config import load_config
from heartmuse.core.engine import Engine
from heartmuse.core.types import DialogState


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()

    config = load_config(args.config_dir)
    config.system.setdefault("hand", {})["backend"] = "mock" if args.mock else "real"
    # 启动时张开到已知姿态；之后只读，不再发送动作
    config.system.setdefault("hand", {})["open_on_start"] = True
    # 让输入会话覆盖整个测试时段，避免中途超时退出
    config.thresholds.setdefault("input", {})["session_timeout_ms"] = int(args.seconds * 1000) + 5000
    engine = Engine(config)
    engine.start()

    def on_event(event):
        print(f"[识别] {event.timestamp_ms} {event.event} finger={event.finger_id} "
              f"gesture={event.gesture} duration={event.duration_ms}ms", flush=True)

    # 只打印，不交给对话状态机：保证本工具不会触发任何动作
    engine.input_detector.on_event = on_event

    if not engine.dialog.start_input():
        status = engine.status()
        print(f"无法进入输入模式：state={status['state']} data_healthy={status['data_healthy']} "
              f"contacts={status['contacts']}")
        engine.close()
        raise SystemExit(2)

    print(f"已进入输入模式，持续 {args.seconds:.0f} 秒。请按：拇指/食指/中指短按、任意手指长按。")
    started = time.monotonic()
    last_status = 0.0
    try:
        while time.monotonic() - started < args.seconds:
            time.sleep(1.0)
            status = engine.status()
            # 数据已恢复但状态仍停在 FAULT：自动解冻（只读联调场景）
            if status["state"] == "FAULT" and status["data_healthy"]:
                engine.dialog.recover_from_fault("data_recovered")
            # 会话若意外退出（超过内部超时等），自动重新进入
            if engine.dialog.state is not DialogState.INPUT and not engine.arbiter.estop:
                engine.dialog.start_input()
            if time.monotonic() - last_status >= 5.0:
                last_status = time.monotonic()
                status = engine.status()
                peaks = [f["peak"] for f in status["fingers"]]
                print(
                    f"  state={status['state']} contacts={status['contacts']} peaks={peaks} "
                    f"badge={status['badge']['text']} data={'OK' if status['data_healthy'] else 'BAD'}",
                    flush=True,
                )
    finally:
        engine.stop_input()
        engine.close()
        print("输入会话结束。")


if __name__ == "__main__":
    main()
