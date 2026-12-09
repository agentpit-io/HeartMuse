"""MotionArbiter：所有主动运动的唯一出口。

业务模块不允许直接调用 HandIO._execute_pose；只能 request_output()。
- 输入模式（lock_for_input）期间，普通输出请求被拒绝；
- 离开输入必须等所有手指释放（unlock_after_release）；
- 急停优先级最高，立即取消当前动作并清空队列。
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

from .player import MotionPlayer
from .types import Pattern

# 数字越小优先级越高
PRIORITY_ESTOP = 0
PRIORITY_FAULT = 1
PRIORITY_HELP = 2
PRIORITY_NEED = 4
PRIORITY_REPEAT = 5
PRIORITY_NORMAL = 10


@dataclass(order=True)
class _Request:
    priority: int
    seq: int
    pattern: Pattern = field(compare=False)
    speed_scale: float = field(compare=False, default=1.0)
    pause_scale: float = field(compare=False, default=1.0)
    session_id: str = field(compare=False, default="")
    on_done: Optional[Callable[[bool], None]] = field(compare=False, default=None)


class MotionArbiter:
    def __init__(self, hand, player: MotionPlayer):
        self.hand = hand
        self.player = player

        self._queue: "queue.PriorityQueue[_Request]" = queue.PriorityQueue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._lock = threading.Lock()

        self._locked_for_input = False
        self._estop = False
        self._running = False
        self._current_cancel = threading.Event()
        self._busy = False
        self._worker: Optional[threading.Thread] = None

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker = threading.Thread(target=self._work_loop, name="motion-arbiter", daemon=True)
        self._worker.start()

    def close(self) -> None:
        self._running = False
        self._current_cancel.set()
        self._drain(on_done=False)
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=2.0)

    # ---------- 对外接口 ----------
    def request_output(
        self,
        pattern: Pattern,
        session_id: str = "",
        priority: int = PRIORITY_NORMAL,
        speed_scale: float = 1.0,
        pause_scale: float = 1.0,
        on_done: Optional[Callable[[bool], None]] = None,
    ) -> bool:
        with self._lock:
            if self._estop:
                return False
            if self._locked_for_input:
                return False
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        self._queue.put(
            _Request(
                priority=priority,
                seq=seq,
                pattern=pattern,
                speed_scale=speed_scale,
                pause_scale=pause_scale,
                session_id=session_id,
                on_done=on_done,
            )
        )
        return True

    def cancel_output(self, reason: str = "") -> None:
        self._current_cancel.set()
        self._drain(on_done=False)

    def lock_for_input(self) -> bool:
        """进入 INPUT 前调用；如果正在运动则拒绝。"""
        with self._lock:
            if self._busy or not self._queue.empty():
                return False
            self._locked_for_input = True
            return True

    def unlock_after_release(self, tactile) -> bool:
        """离开 INPUT、申请输出前调用；必须所有手指已释放。"""
        if not tactile.all_fingers_released():
            return False
        with self._lock:
            self._locked_for_input = False
        return True

    def emergency_stop(self, reason: str = "") -> None:
        with self._lock:
            self._estop = True
            self._locked_for_input = True
        self._current_cancel.set()
        self._drain(on_done=False)
        try:
            self.hand.emergency_stop()
        except Exception:
            pass

    def reset_estop(self, confirmed: bool = False) -> bool:
        if not confirmed:
            return False
        with self._lock:
            if not self._estop:
                return True
            self._estop = False
            self._locked_for_input = False
        return True

    # ---------- 状态 ----------
    @property
    def locked_for_input(self) -> bool:
        with self._lock:
            return self._locked_for_input

    @property
    def estop(self) -> bool:
        with self._lock:
            return self._estop

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    # ---------- 内部 ----------
    def _drain(self, on_done: bool) -> None:
        while True:
            try:
                req = self._queue.get_nowait()
            except queue.Empty:
                break
            if req.on_done:
                req.on_done(on_done)

    def _work_loop(self) -> None:
        while self._running:
            try:
                req = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            with self._lock:
                blocked = self._estop or self._locked_for_input
            if blocked:
                if req.on_done:
                    req.on_done(False)
                continue

            self._current_cancel = threading.Event()
            with self._lock:
                self._busy = True
            ok = False
            try:
                ok = self.player.play(
                    req.pattern,
                    speed_scale=req.speed_scale,
                    pause_scale=req.pause_scale,
                    cancel_event=self._current_cancel,
                )
            except Exception:
                ok = False
            finally:
                with self._lock:
                    self._busy = False
            if req.on_done:
                req.on_done(bool(ok))
