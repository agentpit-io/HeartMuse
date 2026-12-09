#!/usr/bin/env python3
"""最小联调探针：只读 + 现场识别，不连对话状态机、不发动作、不设力矩。

用法：
    python tools/live_detect_probe.py --seconds 60

输出：
    每 0.2 秒一行：五指峰值 + 接触状态
    [识别] 行：真正跑通 TactileProcessor + InputGestureDetector 时产生的事件
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.config import load_config
from heartmuse.core.input_detector import InputGestureDetector
from heartmuse.core.tactile import TactileProcessor
from heartmuse.core.types import FINGER_ORDER, TactileFrame, matrix_from_backend


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()

    sdk_path = os.environ.get("HEARTMUSE_SDK_PATH") or os.path.expanduser("~/linkerhand-python-sdk")
    sys.path.insert(0, sdk_path)
    from LinkerHand.linker_hand_api import LinkerHandApi  # type: ignore

    config = load_config(args.config_dir)
    config.thresholds.setdefault("input", {})["session_timeout_ms"] = int(args.seconds * 1000) + 5000
    processor = TactileProcessor(config)

    def on_event(event):
        print(f"[识别] {event.event} finger={event.finger_id} gesture={event.gesture} "
              f"duration={event.duration_ms}ms", flush=True)

    detector = InputGestureDetector(config, on_event)
    detector.start_session("probe")

    hand = LinkerHandApi(hand_type="left", hand_joint="L6", can="can0")
    time.sleep(0.5)
    print(f"只读探针 {args.seconds:.0f} 秒：请按拇指/食指/中指，每次按住 1-2 秒", flush=True)

    started = time.monotonic()
    last_print = 0.0
    while time.monotonic() - started < args.seconds:
        raw = hand.get_matrix_touch()
        now_ms = time.monotonic() * 1000.0
        frame = TactileFrame(timestamp_ms=now_ms, matrix=matrix_from_backend(raw))
        features = processor.update(frame)
        detector.update(features, now_ms)

        if time.monotonic() - last_print >= 0.2:
            last_print = time.monotonic()
            peaks = [f.peak for f in features]
            contacts = [f.name for f in features if f.contact]
            print(f"  peaks={peaks} contacts={contacts}", flush=True)
        time.sleep(0.05)


if __name__ == "__main__":
    main()
