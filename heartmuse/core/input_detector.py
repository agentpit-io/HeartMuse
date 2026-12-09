"""InputGestureDetector：把每指接触特征变成统一输入事件。

P0-B 只识别：
  - 拇指短按 → ACK_YES
  - 食指短按 → REPEAT
  - 中指短按 → NEED_WATER
  - 任意手指长按 → HELP（达到时间立即触发，不等释放）

异常处理：
  - 两指及以上同时接触：本轮判无效，等全部释放后才重新开始；
  - 释放后极短时间内又出现接触：判为滑动/不确定；
  - 一次动作后有冷却期，避免连击产生超额事件；
  - 长按只触发一次，直到全部释放。
"""
from __future__ import annotations

import threading
from typing import Callable, Dict, List, Optional

from .types import FINGER_NAMES, Finger, FingerFeatures, Gesture, InputEvent


class InputGestureDetector:
    def __init__(self, config, on_event: Callable[[InputEvent], None]):
        self.config = config
        self.on_event = on_event
        cfg = config.thresholds.get("input", {})
        self.tap_max_ms = int(cfg.get("tap_max_ms", 400))
        self.tap_min_ms = int(cfg.get("tap_min_ms", 40))
        self.long_press_ms = int(cfg.get("long_press_ms", 800))
        self.cooldown_ms = int(cfg.get("cooldown_ms", 350))
        self.slide_window_ms = int(cfg.get("slide_window_ms", 150))
        self.max_contact_fingers = int(cfg.get("max_contact_fingers", 1))
        self.session_timeout_ms = int(cfg.get("session_timeout_ms", 60000))

        self._lock = threading.Lock()
        self._active: Dict[Finger, float] = {}
        self._invalid = False
        self._help_sent = False
        self._last_release_ms: Optional[float] = None
        self._cooldown_until_ms = 0.0
        self._session_id = ""
        self._running = False
        self._started_ms = 0.0

    # ---------- 会话 ----------
    def start_session(self, session_id: str, now_ms: Optional[float] = None) -> None:
        import time

        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        with self._lock:
            self._reset_locked()
            self._session_id = session_id
            self._running = True
            self._started_ms = now

    def stop_session(self) -> None:
        with self._lock:
            self._running = False
            self._reset_locked()

    def cancel(self, reason: str = "") -> None:
        self.stop_session()

    def busy(self, now_ms: Optional[float] = None) -> bool:
        import time

        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        with self._lock:
            return bool(self._active) or now < self._cooldown_until_ms

    # ---------- 更新 ----------
    def update(self, features: List[FingerFeatures], now_ms: float) -> None:
        events: List[InputEvent] = []
        with self._lock:
            if not self._running:
                return
            if now_ms - self._started_ms > self.session_timeout_ms:
                self._running = False
                self._reset_locked()
                return

            current = {f.finger for f in features if f.contact}

            # 1) 多指同时接触：本轮判无效
            if len(current) > self.max_contact_fingers:
                self._invalid = True

            # 2) 新接触
            for finger in current - set(self._active):
                if self._invalid:
                    self._active[finger] = now_ms
                    continue
                if self._last_release_ms is not None and (now_ms - self._last_release_ms) < self.slide_window_ms:
                    # 释放后马上又碰到（或滑到另一根）：判不确定
                    self._invalid = True
                    self._active[finger] = now_ms
                    continue
                self._active[finger] = now_ms

            # 3) 长按：达到阈值立即触发 HELP，一次会话只触发一次
            if not self._help_sent and not self._invalid:
                for finger, start in list(self._active.items()):
                    if now_ms - start >= self.long_press_ms:
                        event_name = self.config.long_press_event
                        if self._enabled(event_name):
                            events.append(
                                InputEvent(
                                    event=event_name,
                                    source="l6_touch",
                                    finger_id=FINGER_NAMES[finger],
                                    gesture=Gesture.LONG.value,
                                    duration_ms=int(now_ms - start),
                                    timestamp_ms=int(now_ms),
                                    session_id=self._session_id,
                                )
                            )
                        self._help_sent = True
                        self._cooldown_until_ms = now_ms + self.cooldown_ms
                        break

            # 4) 释放
            for finger in set(self._active) - current:
                start = self._active.pop(finger)
                duration = now_ms - start
                self._last_release_ms = now_ms
                if self._invalid or self._help_sent:
                    continue
                if now_ms < self._cooldown_until_ms:
                    continue
                if not (self.tap_min_ms <= duration <= self.tap_max_ms):
                    continue
                event_name = self.config.input_event_for(FINGER_NAMES[finger], Gesture.SINGLE.value)
                if event_name and self._enabled(event_name):
                    events.append(
                        InputEvent(
                            event=event_name,
                            source="l6_touch",
                            finger_id=FINGER_NAMES[finger],
                            gesture=Gesture.SINGLE.value,
                            duration_ms=int(duration),
                            timestamp_ms=int(now_ms),
                            session_id=self._session_id,
                        )
                    )
                    self._cooldown_until_ms = now_ms + self.cooldown_ms

            # 5) 全部释放后清空本轮异常状态
            if not self._active:
                self._invalid = False
                self._help_sent = False

        for event in events:
            self.on_event(event)

    def _enabled(self, event_name: str) -> bool:
        return event_name in self.config.enabled_events

    def _reset_locked(self) -> None:
        self._active.clear()
        self._invalid = False
        self._help_sent = False
        self._last_release_ms = None
        self._cooldown_until_ms = 0.0
