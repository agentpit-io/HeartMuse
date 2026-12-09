#!/usr/bin/env python3
"""传感器可行性测试：只读，不动手。

用法：
    python tools/sensor_probe.py --seconds 30          # 真机
    python tools/sensor_probe.py --seconds 10 --mock   # 无硬件自测

测试时请依次按压拇指、食指、中指、无名指、小指的指尖软垫，
每根按住约 1 秒、松开约 2 秒。结束后输出每指的峰值、活跃帧数和翻转次数。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.config import load_config
from heartmuse.core.hand_io import open_hand_io
from heartmuse.core.types import FINGER_NAMES, FINGER_ORDER


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--config-dir", default=None)
    parser.add_argument("--threshold", type=int, default=40, help="判定接触的峰值阈值")
    args = parser.parse_args()

    config = load_config(args.config_dir)
    config.system.setdefault("hand", {})["backend"] = "mock" if args.mock else "real"
    hand = open_hand_io(config)
    hand.start()

    out_dir = Path("logs")
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"sensor_probe_{int(time.time())}.jsonl"
    out = out_path.open("w", encoding="utf-8")

    state = {f: False for f in FINGER_ORDER}
    peak = {f: 0 for f in FINGER_ORDER}
    active_frames = {f: 0 for f in FINGER_ORDER}
    flips = {f: 0 for f in FINGER_ORDER}
    first_contact_ms = {f: None for f in FINGER_ORDER}
    frames = 0
    last_frame_ts = 0.0
    started = time.monotonic()

    print(f"只读探测 {args.seconds:.0f} 秒，阈值 {args.threshold}。请按拇指→食指→中指→无名指→小指。")
    try:
        while time.monotonic() - started < args.seconds:
            frame = hand.latest_frame()
            if frame is None or frame.timestamp_ms <= last_frame_ts:
                time.sleep(0.01)
                continue
            last_frame_ts = frame.timestamp_ms
            frames += 1
            row = {"t": round(time.monotonic() - started, 3)}
            for finger in FINGER_ORDER:
                name = FINGER_NAMES[finger]
                values = [v for matrix_row in frame.matrix[int(finger)] for v in matrix_row]
                finger_peak = max(values) if values else 0
                finger_sum = sum(values)
                peak[finger] = max(peak[finger], finger_peak)
                contact = finger_peak >= args.threshold
                if contact:
                    active_frames[finger] += 1
                if contact != state[finger]:
                    flips[finger] += 1
                    state[finger] = contact
                    row[name + "_edge"] = "down" if contact else "up"
                    row[name + "_peak"] = finger_peak
                row[name] = finger_peak
                row[name + "_sum"] = finger_sum
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    finally:
        hand.stop()
        hand.close()
        out.close()

    print(f"\n帧数 {frames}，数据已写入 {out_path}")
    print(f"{'手指':<6}{'峰值':>6}{'活跃帧':>8}{'接触翻转':>10}")
    for finger in FINGER_ORDER:
        print(f"{FINGER_NAMES[finger]:<6}{peak[finger]:>6}{active_frames[finger]:>8}{flips[finger]:>10}")
    print("\n判定：五根手指都有明显峰值、翻转 ≥2、互不串扰，才算通过。")


if __name__ == "__main__":
    main()
