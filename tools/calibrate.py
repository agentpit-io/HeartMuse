#!/usr/bin/env python3
"""空载基线采集：手静止、无人接触时运行。

用法：
    python tools/calibrate.py --seconds 3
    python tools/calibrate.py --seconds 3 --mock

输出：
    config/baseline.json —— 每指 12×6 的逐格基线
    终端打印每指噪声峰值与建议阈值
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from heartmuse.config import load_config
from heartmuse.core.hand_io import open_hand_io
from heartmuse.core.tactile import TactileProcessor
from heartmuse.core.types import FINGER_NAMES, FINGER_ORDER


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()

    config = load_config(args.config_dir)
    config.system.setdefault("hand", {})["backend"] = "mock" if args.mock else "real"
    hand = open_hand_io(config)
    hand.start()

    frames = []
    last_ts = 0.0
    deadline = time.monotonic() + args.seconds
    print(f"采集空载基线 {args.seconds:.0f} 秒，请勿接触传感器…")
    while time.monotonic() < deadline:
        frame = hand.latest_frame()
        if frame is not None and frame.timestamp_ms > last_ts:
            last_ts = frame.timestamp_ms
            frames.append(frame)
        time.sleep(0.02)

    if not frames:
        print("没有采到触觉帧，检查连接。")
        hand.close()
        raise SystemExit(1)

    processor = TactileProcessor(config)
    processor.capture_baseline(frames)
    target = Path(args.config_dir) if args.config_dir else config.base_dir
    out = target / "baseline.json"
    processor.save_baseline(out)

    print(f"\n共 {len(frames)} 帧，基线写入 {out}")
    print(f"{'手指':<6}{'噪声峰值':>8}{'建议阈值':>8}")
    for finger in FINGER_ORDER:
        peak = 0
        for frame in frames:
            for row in frame.matrix[int(finger)]:
                peak = max(peak, max(row))
        suggested = max(20, peak * 4)
        print(f"{FINGER_NAMES[finger]:<6}{peak:>8}{suggested:>8}")
    hand.stop()
    hand.close()


if __name__ == "__main__":
    main()
