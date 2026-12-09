"""MotionPlayer：把 T / TT / H / T-H 编码播放成动作。

动作是“接近 → 首次接触后停住 → 停留 → 释放”。
接触检测使用独立的一套阈值（输出方向），只在接近阶段生效；
如果没接触到，到达 approach_max 后按“到达标定位即停”处理。
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from .tactile import ContactDetector
from .types import Pattern


class MotionPlayer:
    def __init__(self, hand, config):
        self.hand = hand
        self.config = config
        self.base_speed = int(config.poses.get("speed", 35))
        self.torque = int(config.poses.get("torque", 50))
        self.contact_detector = ContactDetector(config)

    def play(
        self,
        pattern: Pattern,
        speed_scale: float = 1.0,
        pause_scale: float = 1.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        speed = max(5, int(round(self.base_speed * max(0.1, speed_scale))))
        pause_scale = max(0.1, float(pause_scale))
        if cancel_event is None:
            cancel_event = threading.Event()

        if pattern is Pattern.T:
            return self._play_t(speed, pause_scale, cancel_event)
        if pattern is Pattern.TT:
            if not self._play_t(speed, pause_scale, cancel_event):
                return False
            if not self._wait(self.config.timing("between_contacts") * pause_scale, cancel_event):
                return False
            return self._play_t(speed, pause_scale, cancel_event)
        if pattern is Pattern.H:
            return self._play_h(speed, pause_scale, cancel_event)
        if pattern is Pattern.T_H:
            if not self._play_t(speed, pause_scale, cancel_event):
                return False
            if not self._wait(self.config.timing("between_contacts") * pause_scale, cancel_event):
                return False
            return self._play_h(speed, pause_scale, cancel_event)
        raise ValueError(f"未知动作编码: {pattern}")

    # ---------- 原语 ----------
    def _play_t(self, speed: int, pause_scale: float, cancel: threading.Event) -> bool:
        contacted = self._approach(speed, cancel)
        if cancel.is_set():
            return False
        if contacted:
            self._hold_current(speed)
        if not self._wait(self.config.timing("contact_stop_hold") * pause_scale, cancel):
            return False
        return self._release(speed, pause_scale, cancel)

    def _play_h(self, speed: int, pause_scale: float, cancel: threading.Event) -> bool:
        contacted = self._approach(speed, cancel)
        if cancel.is_set():
            return False
        if contacted:
            self._hold_current(speed)
        if not self._wait(self.config.timing("long_hold") * pause_scale, cancel):
            return False
        return self._release(speed, pause_scale, cancel)

    # ---------- 步骤 ----------
    def _approach(self, speed: int, cancel: threading.Event) -> bool:
        """移动到接近位，并在移动过程中检测首次接触。"""
        started_ms = time.monotonic() * 1000.0
        self.contact_detector.reset()
        self.hand._execute_pose(self.config.pose("approach"), speed, self.torque)
        if not self._wait(self.config.timing("settle"), cancel):
            return False

        deadline = started_ms + self.config.timing("approach_max")
        while time.monotonic() * 1000.0 < deadline:
            if cancel.is_set():
                return False
            frame = self.hand.latest_frame()
            if frame is not None and frame.timestamp_ms > started_ms:
                if self.contact_detector.update(frame):
                    self._hold_current(speed)
                    return True
            time.sleep(0.02)
        return False

    def _hold_current(self, speed: int) -> None:
        """首次接触后停止继续闭合：把当前关节位置重新作为目标。"""
        try:
            state = self.hand.read_joint_state()
            self.hand._execute_pose(state, max(5, speed // 2), self.torque)
        except Exception:
            pass

    def _release(self, speed: int, pause_scale: float, cancel: threading.Event) -> bool:
        self.hand._execute_pose(self.config.pose("release"), speed, self.torque)
        return self._wait(self.config.timing("release_hold") * pause_scale, cancel)

    def _wait(self, ms: float, cancel: threading.Event) -> bool:
        deadline = time.monotonic() + max(0.0, ms) / 1000.0
        while time.monotonic() < deadline:
            if cancel.is_set():
                return False
            time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
        return not cancel.is_set()
