"""Engine：把 HandIO / 触觉 / 仲裁 / 输入识别 / 对话状态机接成一个可运行系统。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import AppConfig, load_config
from .dialog import DialogController
from .hand_io import open_hand_io
from .input_detector import InputGestureDetector
from .logger import EventLogger
from .motion_arbiter import MotionArbiter
from .player import MotionPlayer
from .recovery import RecoveryManager
from .safety import SafetySupervisor
from .tactile import TactileProcessor
from .types import DialogState, InputEvent, TactileFrame


class Engine:
    def __init__(self, config: AppConfig):
        self.config = config
        self.logger = EventLogger(
            self._resolve(config.system.get("logging", {}).get("path", "logs/events.jsonl")),
            echo_console=bool(config.system.get("logging", {}).get("echo_console", True)),
        )
        self.hand = open_hand_io(config)
        self.tactile = TactileProcessor(config)
        baseline_path = config.base_dir / "baseline.json"
        if self.tactile.load_baseline(baseline_path):
            self.logger.log("baseline_loaded", path=str(baseline_path))

        self.player = MotionPlayer(self.hand, config)
        self.arbiter = MotionArbiter(self.hand, self.player)
        self.input_detector = InputGestureDetector(config, on_event=self._on_input_event)
        self.dialog = DialogController(
            config, self.hand, self.tactile, self.arbiter, self.input_detector, self.logger
        )
        self.recovery = RecoveryManager(config, self.hand, self.dialog, self.logger, arbiter=self.arbiter)
        self.safety = SafetySupervisor(
            self.hand,
            self.dialog,
            self.logger,
            watchdog_ms=int(config.system.get("safety", {}).get("watchdog_ms", 6000)),
            recovery=self.recovery,
        )

        self._running = False
        self._brain: Optional[threading.Thread] = None
        self._last_frame_ts = 0.0

    # ---------- 构建 ----------
    @classmethod
    def build(
        cls,
        config_dir: Optional[str] = None,
        backend: Optional[str] = None,
        start: bool = True,
    ) -> "Engine":
        config = load_config(config_dir)
        if backend:
            config.system.setdefault("hand", {})["backend"] = backend
        engine = cls(config)
        if start:
            engine.start()
        return engine

    def start(self) -> None:
        if self._running:
            return
        if not self.hand.is_connected():
            raise RuntimeError("手部未连接")
        self.hand.start()
        # 等第一帧触觉数据，避免启动即判断流
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and self.hand.latest_frame() is None:
            time.sleep(0.05)
        self.arbiter.start()
        self.safety.start()
        self._running = True
        self._brain = threading.Thread(target=self._brain_loop, name="brain", daemon=True)
        self._brain.start()
        self.logger.log(
            "engine_started",
            backend=type(self.hand.backend).__name__,
            version=__import__("heartmuse").__version__,
        )

    def close(self) -> None:
        self._running = False
        if self._brain and self._brain.is_alive():
            self._brain.join(timeout=2.0)
        self.safety.stop()
        self.arbiter.close()
        try:
            if self.config.system.get("hand", {}).get("open_on_close", True):
                self.hand._execute_pose(self.config.pose("release"), 20, self.config.poses.get("torque", 50))
        except Exception:
            pass
        self.hand.close()
        self.logger.log("engine_closed")

    # ---------- 主循环 ----------
    def _brain_loop(self) -> None:
        interval = int(self.config.system.get("brain", {}).get("poll_interval_ms", 20)) / 1000.0
        while self._running:
            frame = self.hand.latest_frame()
            if frame is not None and frame.timestamp_ms > self._last_frame_ts:
                self._last_frame_ts = frame.timestamp_ms
                features = self.tactile.update(frame)
                if self.dialog.state is DialogState.INPUT:
                    self.input_detector.update(features, frame.timestamp_ms)
                self.dialog.tick(frame.timestamp_ms)
            else:
                self.dialog.tick()
            time.sleep(interval)

    def _on_input_event(self, event: InputEvent) -> None:
        self.dialog.handle_input(event)

    # ---------- 员工操作 ----------
    def select_message(self, message_id: str) -> bool:
        return self.dialog.select_message(message_id)

    def send(self) -> bool:
        return self.dialog.send()

    def start_input(self) -> bool:
        return self.dialog.start_input()

    def stop_input(self) -> None:
        self.dialog.stop_input("staff")

    def clear_alert(self) -> bool:
        return self.dialog.clear_alert()

    def emergency_stop(self, reason: str = "staff") -> None:
        self.dialog.emergency_stop(reason)

    def reset(self, confirmed: bool = False) -> bool:
        return self.dialog.reset_after_estop(confirmed=confirmed)

    def capture_baseline(self, seconds: float = 2.0) -> bool:
        """采集空载基线并写入 config/baseline.json。运行前手必须静止且无人接触。"""
        if self.dialog.state not in (DialogState.IDLE, DialogState.WAIT_ACK):
            self.logger.log("baseline_rejected", reason=f"state={self.dialog.state.value}")
            return False
        if not self.tactile.all_fingers_released():
            self.logger.log("baseline_rejected", reason="fingers_touching")
            return False
        frames: List[TactileFrame] = []
        last_ts = 0.0
        deadline = time.monotonic() + max(0.5, seconds)
        while time.monotonic() < deadline:
            frame = self.hand.latest_frame()
            if frame is not None and frame.timestamp_ms > last_ts:
                frames.append(frame)
                last_ts = frame.timestamp_ms
            time.sleep(0.02)
        if not frames:
            return False
        self.tactile.capture_baseline(frames)
        self.tactile.save_baseline(self.config.base_dir / "baseline.json")
        self.logger.log("baseline_captured", frames=len(frames), seconds=seconds)
        return True

    # ---------- 状态 ----------
    def status(self) -> Dict[str, Any]:
        payload = self.dialog.status()
        payload.update(
            {
                "backend": type(self.hand.backend).__name__,
                "connected": self.hand.is_connected(),
                "log_seq": self.logger.last_seq,
                "last_error": self.hand.last_error(),
            }
        )
        return payload

    def events(self, since_seq: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
        return self.logger.recent(limit=limit, since_seq=since_seq)

    # ---------- 内部 ----------
    def _resolve(self, path: str) -> Path:
        p = Path(path)
        if p.is_absolute():
            return p
        return self.config.base_dir.parent / p
