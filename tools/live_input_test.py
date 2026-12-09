#!/usr/bin/env python3
"""真机联调：只进入输入模式，不做任何主动动作。

用法：
    python tools/live_input_test.py --seconds 60          # 真机
    python tools/live_input_test.py --seconds 20 --mock   # mock 自测

操作：
    拇指短按 → 应识别 ACK_YES
    食指短按 → 应识别 REPEAT
    中指短按 → 应识别 NEED_WATER
    任意手指长按 0.8 秒以上 → 应识别 HELP

注意：本工具不发送运动指令；手保持静止。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.core.engine import Engine
from heartmuse.core.types import DialogState


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()

    engine = Engine.build(config_dir=args.config_dir, backend="mock" if args.mock else "real", start=True)

    # 在事件发生时打印出来（同时保持原有对话处理）
    original = engine.input_detector.on_event

    def on_event(event):
        print(f"[识别] {event.timestamp_ms} {event.event} finger={event.finger_id} "
              f"gesture={event.gesture} duration={event.duration_ms}ms", flush=True)
        original(event)

    engine.input_detector.on_event = on_event

    if not engine.dialog.start_input():
        status = engine.status()
        print(f"无法进入输入模式：state={status['state']} data_healthy={status['data_healthy']} "
              f"contacts={status['contacts']}")
        engine.close()
        raise SystemExit(2)

    print(f"已进入输入模式，持续 {args.seconds:.0f} 秒。请按：拇指/食指/中指短按、任意手指长按。")
    started = time.monotonic()
    try:
        while time.monotonic() - started < args.seconds:
            time.sleep(5.0)
            status = engine.status()
            print(
                f"  state={status['state']} contacts={status['contacts']} "
                f"badge={status['badge']['text']} data={'OK' if status['data_healthy'] else 'BAD'}",
                flush=True,
            )
    finally:
        engine.stop_input()
        engine.close()
        print("输入会话结束。")


if __name__ == "__main__":
    main()
