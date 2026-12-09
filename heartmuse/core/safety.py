"""SafetySupervisor：watchdog、断流/卡高、动作超时。"""
from __future__ import annotations

import threading
import time

from .types import DialogState


class SafetySupervisor:
    def __init__(self, hand, dialog, logger, watchdog_ms: int = 6000, interval_s: float = 0.5,
                 recovery=None):
        self.hand = hand
        self.dialog = dialog
        self.logger = logger
        self.recovery = recovery
        self.watchdog_ms = int(watchdog_ms)
        self.interval_s = float(interval_s)
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="safety", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while self._running:
            time.sleep(self.interval_s)
            try:
                self.check()
            except Exception as exc:  # watchdog 自身不能把系统带崩
                self.logger.log("safety_check_error", error=f"{type(exc).__name__}: {exc}")

    def check(self) -> None:
        state = self.dialog.state
        if state in (DialogState.ESTOP, DialogState.FAULT, DialogState.HELP):
            return
        if not self.hand.data_healthy():
            reason = "触觉数据异常（断流 / 全 -1 / 卡高）"
            if self.recovery is not None:
                self.recovery.on_unhealthy(reason)
            else:
                self.dialog.fault(reason + "，请断电重上电")
            return
        if state in (DialogState.APPROACH, DialogState.SENDING):
            if self.dialog.state_age_ms() > self.watchdog_ms:
                self.dialog.fault("动作超时")
