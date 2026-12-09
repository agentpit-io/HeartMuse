"""自动恢复：断流 / 全 -1 / USB 掉线时的恢复阶梯。

顺序（每一步失败才进入下一步）：
  1. 重建 CAN 接口 + 重新打开 SDK
  2. 软件复位 USB 转 CAN（解绑/重绑 peak_usb 驱动）+ 重建 CAN
  3. 执行配置好的断电重启命令（继电器 / 智能插座 / 任意 shell 命令）
  4. 仍失败：进入 FAULT，提示人工处理

没有配置断电钩子时，第 3 步跳过；前两步能解决适配器掉线，
但解决不了手固件静默（那种情况需要真的断电）。
"""
from __future__ import annotations

import subprocess
import threading
import time
from typing import Optional


class RecoveryManager:
    def __init__(self, config, hand, dialog, logger, arbiter=None, backend_factory=None):
        cfg = config.system.get("recovery", {})
        self.config = config
        self.hand = hand
        self.dialog = dialog
        self.logger = logger
        self.arbiter = arbiter
        self._backend_factory = backend_factory or _open_real_backend

        self.enabled = bool(cfg.get("enabled", True))
        self.auto_recover = bool(cfg.get("auto_recover", True))
        self.can_reset_cmd = str(cfg.get("can_reset_cmd", ""))
        self.usb_reset = bool(cfg.get("usb_reset", False))
        self.usb_vendor = str(cfg.get("usb_vendor", "0c72")).lower()
        self.power_cycle_cmd = str(cfg.get("power_cycle_cmd", ""))
        self.power_off_cmd = str(cfg.get("power_off_cmd", ""))
        self.power_on_cmd = str(cfg.get("power_on_cmd", ""))
        self.power_off_wait_s = float(cfg.get("power_off_wait_s", 5.0))
        self.boot_wait_s = float(cfg.get("boot_wait_s", 10.0))
        self.verify_timeout_s = float(cfg.get("verify_timeout_s", 4.0))
        self.max_attempts = int(cfg.get("max_attempts", 2))
        self.cooldown_s = float(cfg.get("cooldown_s", 15.0))

        self._lock = threading.Lock()
        self._in_progress = False
        self._last_attempt = 0.0
        self._failures = 0

    # ---------- 入口 ----------
    def on_unhealthy(self, reason: str) -> None:
        if not self.enabled:
            self.dialog.fault(reason)
            return
        now = time.monotonic()
        with self._lock:
            if self._in_progress:
                return
            if now - self._last_attempt < self.cooldown_s:
                return
            self._in_progress = True
            self._last_attempt = now

        # 先冻结业务，避免用无效数据继续跑
        self.dialog.fault(reason)
        self.logger.log("recovery_start", reason=reason)
        threading.Thread(target=self._run, args=(reason,), daemon=True).start()

    def _run(self, reason: str) -> None:
        ok = False
        try:
            ok = self._attempt(reason)
        except Exception as exc:
            self.logger.log("recovery_error", error=f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._in_progress = False

        if ok:
            self._failures = 0
            self.logger.log("recovery_ok", reason=reason)
            self.dialog.recover_from_fault("auto_recovery")
        else:
            self._failures += 1
            self.logger.log("recovery_failed", reason=reason, failures=self._failures)
            self.dialog.fault(reason + "（自动恢复失败，请断电重启）")

    # ---------- 恢复阶梯 ----------
    def _attempt(self, reason: str) -> bool:
        # 1) 重建 CAN + 重开 SDK
        self._run_cmd(self.can_reset_cmd, "can_reset")
        self._restart_backend()
        if self._wait_healthy(self.verify_timeout_s):
            return True

        # 2) 软件复位 USB 转 CAN
        if self.usb_reset:
            self._usb_reset()
            self._run_cmd(self.can_reset_cmd, "can_reset_after_usb")
            self._restart_backend()
            if self._wait_healthy(self.verify_timeout_s):
                return True

        # 3) 断电重启（必须真的能切电，否则这一步无效）
        if self.power_cycle_cmd:
            self._run_cmd(self.power_cycle_cmd, "power_cycle")
        elif self.power_off_cmd and self.power_on_cmd:
            self._run_cmd(self.power_off_cmd, "power_off")
            time.sleep(self.power_off_wait_s)
            self._run_cmd(self.power_on_cmd, "power_on")
        else:
            return False

        time.sleep(self.boot_wait_s)
        self._run_cmd(self.can_reset_cmd, "can_reset_after_power")
        self._restart_backend()
        return self._wait_healthy(10.0)

    # ---------- 基础动作 ----------
    def _run_cmd(self, command: str, tag: str) -> bool:
        if not command:
            return True
        try:
            result = subprocess.run(
                command, shell=True, timeout=30,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.logger.log(
                "recovery_cmd", tag=tag, command=command,
                returncode=result.returncode,
                stderr=result.stderr.strip()[:300],
            )
            return result.returncode == 0
        except Exception as exc:
            self.logger.log("recovery_cmd_error", tag=tag, error=str(exc))
            return False

    def _usb_reset(self) -> None:
        script = f"""
set -e
for d in /sys/bus/usb/devices/*; do
  [ -f "$d/idVendor" ] || continue
  [ "$(cat "$d/idVendor")" = "{self.usb_vendor}" ] || continue
  dev=$(basename "$d")
  echo "${{dev}}:1.0" > /sys/bus/usb/drivers/peak_usb/unbind 2>/dev/null || true
  sleep 1
  echo "${{dev}}:1.0" > /sys/bus/usb/drivers/peak_usb/bind 2>/dev/null || true
done
"""
        self._run_cmd(f"sudo -n sh -c '{script.strip()}'", "usb_reset")

    def _restart_backend(self) -> bool:
        try:
            new_backend = self._backend_factory(self.config)
            self.hand.replace_backend(new_backend)
            self.logger.log("recovery_backend_restarted")
            return True
        except Exception as exc:
            self.logger.log("recovery_backend_failed", error=f"{type(exc).__name__}: {exc}")
            return False

    def _wait_healthy(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.hand.data_healthy():
                return True
            time.sleep(0.2)
        return False


def _open_real_backend(config):
    """恢复时强制用真机后端，绝不能静默回退到 Mock。"""
    from .hand_io import RealL6Backend

    hand_cfg = config.system.get("hand", {})
    sampling = config.thresholds.get("sampling", {})
    return RealL6Backend(
        hand_type=str(hand_cfg.get("hand_type", "left")),
        hand_joint=str(hand_cfg.get("hand_joint", "L6")),
        can=str(hand_cfg.get("can", "can0")),
        sdk_path=str(hand_cfg.get("sdk_path", "")),
        speed=int(hand_cfg.get("speed", 35)),
        torque=int(hand_cfg.get("torque", 50)),
        open_on_start=False,
        spread=bool(sampling.get("spread", False)),
    )
