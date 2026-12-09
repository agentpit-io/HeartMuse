"""DialogController：对话状态机、重发、求助、确认、输入输出互斥。"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

from .input_detector import InputGestureDetector
from .motion_arbiter import MotionArbiter
from .types import DialogState, InputEvent, Message


class DialogController:
    def __init__(self, config, hand, tactile, arbiter: MotionArbiter,
                 input_detector: InputGestureDetector, logger):
        self.config = config
        self.hand = hand
        self.tactile = tactile
        self.arbiter = arbiter
        self.input_detector = input_detector
        self.logger = logger

        self._lock = threading.RLock()
        self.state = DialogState.IDLE
        self.message: Optional[Message] = None
        self.repeat_count = 0
        self.session_id = ""

        self._badge: Dict[str, str] = {"text": "待机", "level": "info"}
        self._pending_unlock = False
        self._pending_resend = False
        self._confirmed_until = 0.0
        self._input_started_ms = 0.0
        self._last_input_event: Optional[InputEvent] = None
        self._fault_reason = ""
        self._state_since_ms = time.monotonic() * 1000.0

    # ---------- 状态 ----------
    def _set_state(self, state: DialogState, reason: str = "") -> None:
        old = self.state
        self.state = state
        self._state_since_ms = time.monotonic() * 1000.0
        self.logger.log("state_change", old=old.value, new=state.value, reason=reason)

    def state_age_ms(self) -> float:
        return time.monotonic() * 1000.0 - self._state_since_ms

    def fault(self, reason: str) -> None:
        """供 SafetySupervisor 调用。"""
        with self._lock:
            if self.state in (DialogState.ESTOP, DialogState.FAULT):
                return
            self._fault(reason)

    def _set_badge(self, text: str, level: str = "info") -> None:
        self._badge = {"text": text, "level": level}
        self.logger.log("badge", text=text, level=level)

    # ---------- 消息与发送 ----------
    def select_message(self, message_id: str) -> bool:
        with self._lock:
            if self.arbiter.estop:
                return False
            if self.state is DialogState.INPUT:
                self._stop_input("staff_select", return_state=DialogState.IDLE)
            if self.state not in (
                DialogState.IDLE,
                DialogState.READY,
                DialogState.CONFIRMED,
                DialogState.NEED_ALERT,
            ):
                return False
            data = self.config.message(message_id)
            self.message = Message.from_config(message_id, data)
            self.repeat_count = 0
            self.session_id = self._new_session_id()
            self._set_state(DialogState.READY, f"select:{message_id}")
            self._set_badge(f"已选择：{self.message.label}", "info")
            self.logger.log(
                "message_selected",
                message_id=message_id,
                label=self.message.label,
                pattern=self.message.pattern.value,
                session_id=self.session_id,
            )
            return True

    def send(self) -> bool:
        with self._lock:
            if self.state is not DialogState.READY or self.message is None:
                return False
            if self.arbiter.estop:
                return False
            if not self.hand.data_healthy():
                self.logger.log("send_rejected", reason="data_unhealthy")
                return False
            if self.config.system.get("safety", {}).get("require_release_before_output", True):
                if not self.tactile.all_fingers_released():
                    self.logger.log("send_rejected", reason="fingers_not_released")
                    return False
            if self.arbiter.locked_for_input:
                if not self.arbiter.unlock_after_release(self.tactile):
                    self.logger.log("send_rejected", reason="input_lock")
                    return False
            return self._request_output_locked()

    def _request_output_locked(self, fallback_state: DialogState = DialogState.READY) -> bool:
        assert self.message is not None
        scales = self.config.messages.get("repeat", {})
        speeds = scales.get("speed_scale", [1.0])
        pauses = scales.get("pause_scale", [1.0])
        idx = min(self.repeat_count, len(speeds) - 1, len(pauses) - 1)
        speed_scale = float(speeds[idx])
        pause_scale = float(pauses[idx])
        pattern = self.message.pattern
        # 先置为 APPROACH 再提交：on_done 可能同步回调（测试/快速路径）
        self._set_state(DialogState.APPROACH, f"send:{pattern.value}")
        accepted = self.arbiter.request_output(
            pattern,
            session_id=self.session_id,
            speed_scale=speed_scale,
            pause_scale=pause_scale,
            on_done=self._on_output_done,
        )
        if not accepted:
            self._set_state(fallback_state, "request_rejected")
            return False
        self.logger.log(
            "output_requested",
            message_id=self.message.message_id,
            pattern=pattern.value,
            repeat=self.repeat_count,
            speed_scale=speed_scale,
            pause_scale=pause_scale,
            session_id=self.session_id,
        )
        return True

    def _on_output_done(self, ok: bool) -> None:
        with self._lock:
            if self.arbiter.estop or self.state in (DialogState.ESTOP, DialogState.FAULT, DialogState.HELP):
                self.logger.log("output_done_ignored", ok=ok, state=self.state.value)
                return
            if self.state is not DialogState.APPROACH:
                # 迟到的回调（例如已被取消或已进入其他状态），不能覆盖当前状态
                self.logger.log("output_done_ignored", ok=ok, state=self.state.value, reason="stale")
                return
            if not ok:
                self.logger.log("output_failed", state=self.state.value)
                self._set_state(DialogState.IDLE, "output_failed")
                self._set_badge("发送失败，请重试", "alert")
                return
            self.logger.log("output_done", message_id=self.message.message_id if self.message else "")
            self._set_state(DialogState.WAIT_ACK, "output_done")
            self.start_input()

    # ---------- 输入会话 ----------
    def start_input(self) -> bool:
        with self._lock:
            if self.state not in (DialogState.IDLE, DialogState.WAIT_ACK, DialogState.CONFIRMED):
                return False
            if self.arbiter.estop or self.arbiter.busy:
                return False
            if not self.hand.data_healthy():
                # 瞬时数据异常由 SafetySupervisor/RecoveryManager 统一处理，
                # 这里只拒绝本次进入，避免误进 FAULT。
                self.logger.log("input_start_rejected", reason="data_unhealthy")
                return False
            if not self.tactile.all_fingers_released():
                self.logger.log("input_start_rejected", reason="fingers_not_released")
                return False
            if not self.arbiter.lock_for_input():
                self.logger.log("input_start_rejected", reason="motion_busy")
                return False
            self.input_detector.start_session(self.session_id)
            self._pending_unlock = False
            self._input_started_ms = time.monotonic() * 1000.0
            self._set_state(DialogState.INPUT, "listen")
            self._set_badge("等待触摸输入", "input")
            self.logger.log("input_session_started", session_id=self.session_id)
            return True

    def stop_input(self, reason: str = "staff") -> None:
        with self._lock:
            self._stop_input(reason, return_state=DialogState.IDLE)

    def _stop_input(self, reason: str, return_state: DialogState) -> None:
        if self.state is not DialogState.INPUT:
            return
        self.input_detector.stop_session()
        self.logger.log("input_session_stopped", reason=reason, session_id=self.session_id)
        if self.tactile.all_fingers_released():
            self.arbiter.unlock_after_release(self.tactile)
            self._pending_unlock = False
        else:
            self._pending_unlock = True
        self._set_state(return_state, f"stop_input:{reason}")

    # ---------- 输入事件 ----------
    def handle_input(self, event: InputEvent) -> None:
        with self._lock:
            if self.state is not DialogState.INPUT:
                self.logger.log("input_ignored", reason="not_in_input", input=event.to_dict())
                return
            if event.event not in self.config.enabled_events:
                self.logger.log("input_ignored", reason="event_disabled", input=event.to_dict())
                return

            self._last_input_event = event
            self.logger.log("input_event", input=event.to_dict())

            if event.event == "HELP":
                self.arbiter.cancel_output("help")
                self._stop_input("help", return_state=DialogState.HELP)
                self._set_badge("需要帮助！", "alarm")
                return

            if event.event == "ACK_YES":
                label = self.message.label if self.message else "当前消息"
                self._stop_input("ack", return_state=DialogState.CONFIRMED)
                self._set_badge(f"已确认：{label}", "success")
                self._confirmed_until = time.monotonic() * 1000.0 + 1500.0
                return

            if event.event == "REPEAT":
                max_repeat = int(self.config.messages.get("repeat", {}).get("max_auto_repeat", 3))
                if self.repeat_count + 1 >= max_repeat:
                    self._stop_input("repeat_exhausted", return_state=DialogState.NEED_ALERT)
                    self._set_badge("用户仍未确认，请工作人员介入", "alert")
                    return
                self.repeat_count += 1
                self._stop_input("repeat", return_state=DialogState.RETRY)
                self._set_badge(f"重发第 {self.repeat_count} 次（减速）", "info")
                self._pending_resend = True
                return

            if event.event == "NEED_WATER":
                self._stop_input("need_water", return_state=DialogState.NEED_ALERT)
                self._set_badge("对方需要喝水", "alert")
                return

            # 其他白名单事件（未来扩展）：只记录，不动作
            self.logger.log("input_no_action", event=event.event)

    # ---------- 周期任务 ----------
    def tick(self, now_ms: Optional[float] = None) -> None:
        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        with self._lock:
            if self._pending_unlock and self.tactile.all_fingers_released():
                self.arbiter.unlock_after_release(self.tactile)
                self._pending_unlock = False
                self.logger.log("motion_unlocked", reason="fingers_released")

            if self._pending_resend and not self._pending_unlock and self.state is DialogState.RETRY:
                if self.tactile.all_fingers_released() and not self.arbiter.busy:
                    self._pending_resend = False
                    if not self._request_output_locked(fallback_state=DialogState.RETRY):
                        self._set_state(DialogState.IDLE, "resend_rejected")
                        self._set_badge("重发被拒绝", "alert")

            if self.state is DialogState.CONFIRMED and now >= self._confirmed_until:
                self._set_state(DialogState.IDLE, "confirmed_timeout")
                self._set_badge("待机", "info")

            if self.state is DialogState.INPUT:
                timeout = int(self.config.thresholds.get("input", {}).get("session_timeout_ms", 60000))
                if now - self._input_started_ms >= timeout:
                    self._stop_input("timeout", return_state=DialogState.IDLE)
                    self._set_badge("输入等待超时", "info")

    # ---------- 员工操作 ----------
    def clear_alert(self) -> bool:
        with self._lock:
            if self.state not in (DialogState.NEED_ALERT, DialogState.CONFIRMED, DialogState.HELP):
                return False
            self._set_state(DialogState.IDLE, "staff_clear_alert")
            self._set_badge("待机", "info")
            return True

    def emergency_stop(self, reason: str = "staff") -> None:
        with self._lock:
            self.arbiter.emergency_stop(reason)
            self.input_detector.stop_session()
            self._set_state(DialogState.ESTOP, reason)
            self._set_badge("急停锁定", "alarm")
            self.logger.log("estop", reason=reason)

    def recover_from_fault(self, reason: str = "auto_recovery") -> bool:
        """自动恢复成功后的解冻：仅允许从 FAULT 回到 IDLE。"""
        with self._lock:
            if self.state is not DialogState.FAULT:
                return False
            self.arbiter.reset_estop(confirmed=True)
            self._pending_unlock = False
            self._pending_resend = False
            self._set_state(DialogState.IDLE, reason)
            self._set_badge("传感器已恢复，待机", "success")
            self.logger.log("fault_recovered", reason=reason)
            return True

    def reset_after_estop(self, confirmed: bool = False) -> bool:
        with self._lock:
            if not confirmed:
                return False
            if not self.arbiter.reset_estop(confirmed=True):
                return False
            self._pending_unlock = False
            self._pending_resend = False
            self._set_state(DialogState.IDLE, "manual_reset")
            self._set_badge("已复位，待机", "info")
            self.logger.log("estop_reset", confirmed=True)
            return True

    def _fault(self, reason: str) -> None:
        self._fault_reason = reason
        self.arbiter.emergency_stop("fault")
        self.input_detector.stop_session()
        self._set_state(DialogState.FAULT, reason)
        self._set_badge("故障：" + reason, "alarm")
        self.logger.log("fault", reason=reason)

    # ---------- 状态快照 ----------
    def status(self) -> Dict[str, Any]:
        with self._lock:
            features = [f.to_dict() for f in self.tactile.get_finger_features()]
            return {
                "state": self.state.value,
                "message": (
                    {
                        "id": self.message.message_id,
                        "label": self.message.label,
                        "pattern": self.message.pattern.value,
                    }
                    if self.message
                    else None
                ),
                "repeat_count": self.repeat_count,
                "badge": dict(self._badge),
                "session_id": self.session_id,
                "estop": self.arbiter.estop,
                "locked_for_input": self.arbiter.locked_for_input,
                "motion_busy": self.arbiter.busy,
                "fingers": features,
                "contacts": [f["finger"] for f in features if f["contact"]],
                "data_healthy": self.hand.data_healthy(),
                "last_input_event": self._last_input_event.to_dict() if self._last_input_event else None,
            }

    @staticmethod
    def _new_session_id() -> str:
        return f"demo_{int(time.time() * 1000)}"
