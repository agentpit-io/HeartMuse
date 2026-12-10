"""HandIO：唯一的硬件通信层。

- 后台线程持续读取五指触觉矩阵，给每帧打单调时钟时间戳；
- 业务层只拿带时间戳的帧，不读缓存值；
- 动作执行接口是 _execute_pose（下划线私有），只允许 MotionArbiter/Player 调用；
- 提供 MockHand，无硬件时也能跑完整对话与测试。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, List, Optional, Protocol, Sequence

from .types import TactileFrame, matrix_from_backend


class DataTimeout(RuntimeError):
    """触觉数据超时（断流）。"""


class HandIOError(RuntimeError):
    """硬件通信或动作执行失败。"""


def matrix_is_invalid(matrix) -> bool:
    """全 -1 表示手没有回传数据（固件卡死），不是“没有接触”。"""
    for finger_matrix in matrix:
        for row in finger_matrix:
            for value in row:
                if int(value) >= 0:
                    return False
    return True


def can_rx_packets(can: str) -> Optional[int]:
    """读 CAN 接口累计收到的帧数（/sys/class/net/<can>/statistics/rx_packets）。

    这是判断“手到底回没回话”的硬证据：L6 的触觉矩阵是 SDK 缓存，
    手不回传时照样能读到上一轮的值，只有接口 RX 计数能证明有新帧进来。
    读不到（非 Linux / 接口名错 / 权限不足）返回 None，不做判断。
    """
    try:
        path = Path(f"/sys/class/net/{can}/statistics/rx_packets")
        return int(path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _resolve_sdk_path(configured: str = "") -> str:
    """按顺序找 LinkerHand SDK：配置路径 → 环境变量 → 家目录默认位置。"""
    candidates = [
        configured,
        os.environ.get("HEARTMUSE_SDK_PATH", ""),
        str(Path.home() / "linkerhand-python-sdk"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_dir():
            return candidate
    return ""


class HandBackend(Protocol):
    def is_connected(self) -> bool: ...
    def read_joint_state(self) -> List[int]: ...
    def read_matrix(self) -> Any: ...
    def execute_pose(self, pose: Sequence[int], speed: int, torque: int) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


class RealL6Backend:
    """LinkerHand L6（CAN）后端。SDK 只在真正连接时导入。"""

    def __init__(
        self,
        hand_type: str = "left",
        hand_joint: str = "L6",
        can: str = "can0",
        sdk_path: str = "",
        speed: int = 35,
        torque: int = 50,
        open_on_start: bool = True,
        spread: bool = False,
    ):
        resolved = _resolve_sdk_path(sdk_path)
        if resolved:
            sys.path.insert(0, resolved)
        try:
            from LinkerHand.linker_hand_api import LinkerHandApi  # type: ignore
        except Exception as exc:  # pragma: no cover - 依赖真实硬件环境
            raise HandIOError(
                "无法导入 LinkerHand SDK。请先安装 linkerhand-python-sdk，"
                "或在 system.yaml 的 hand.sdk_path 指向 SDK 目录。"
            ) from exc

        self.speed = int(speed)
        self.torque = int(torque)
        self.can = str(can)
        self.spread = bool(spread)
        self._spread_index = 0
        self._spread_last_index: Optional[int] = None
        self._spread_invalid = 0
        self._spread_cache = [[[0] * 6 for _ in range(12)] for _ in range(5)]
        self._hand = LinkerHandApi(hand_type=hand_type, hand_joint=hand_joint, can=can)
        time.sleep(0.3)
        self._apply_limits()
        if open_on_start:
            self.execute_pose([255, 179, 255, 255, 255, 255], self.speed, self.torque)

    def _apply_limits(self) -> None:
        try:
            self._hand.set_joint_speed([self.speed] * 6)
        except Exception:
            pass
        try:
            self._hand.set_torque([self.torque] * 6)
        except Exception:
            pass

    def is_connected(self) -> bool:
        try:
            return self._hand is not None
        except Exception:
            return False

    def rx_packets(self) -> Optional[int]:
        """CAN 接口累计收到的帧数；手不回话时这个数不会涨。"""
        return can_rx_packets(self.can)

    def read_joint_state(self) -> List[int]:
        return [int(v) for v in self._hand.get_state()]

    def _stored_matrices(self):
        stored = self._hand.hand
        return [
            stored.thumb_matrix,
            stored.index_matrix,
            stored.middle_matrix,
            stored.ring_matrix,
            stored.little_matrix,
        ]

    def read_matrix(self) -> Any:
        if not self.spread:
            # 一次性连发 5 帧，返回 (5,12,6)
            return self._hand.get_matrix_touch()

        # 分散轮询：每次只发 1 帧，5 次凑齐五指，避免连续突发把触觉板刷死。
        # 缓存初始化为 0，避免 SDK 初始化时的 -1 被误判为“手不回传”。
        if self._spread_last_index is not None:
            last = self._spread_last_index
            last_matrix = self._stored_matrices()[last].tolist()
            if all(int(v) < 0 for row in last_matrix for v in row):
                self._spread_invalid += 1
            else:
                self._spread_invalid = 0
                self._spread_cache[last] = last_matrix

        getters = [
            self._hand.get_thumb_matrix_touch,
            self._hand.get_index_matrix_touch,
            self._hand.get_middle_matrix_touch,
            self._hand.get_ring_matrix_touch,
            self._hand.get_little_matrix_touch,
        ]
        idx = self._spread_index % 5
        getters[idx](sleep_time=0.005)
        self._spread_index += 1
        self._spread_last_index = idx

        # 连续一整轮（5 次）都没收到回复，才明确返回全 -1
        if self._spread_invalid >= 5:
            return [[[-1] * 6 for _ in range(12)] for _ in range(5)]
        return self._spread_cache

    def execute_pose(self, pose: Sequence[int], speed: int, torque: int) -> None:
        if speed != self.speed:
            self.speed = int(speed)
            self._hand.set_joint_speed([self.speed] * 6)
        if torque != self.torque:
            self.torque = int(torque)
            self._hand.set_torque([self.torque] * 6)
        self._hand.finger_move([int(v) for v in pose])

    def stop(self) -> None:
        """尽力停止：把当前关节位置重新作为目标，并降速。

        L6 SDK 没有独立的 stop 指令，因此这是“保持当前位置”的兜底，
        真正的急停应以物理断电为准（方案中已定义）。
        """
        try:
            self._hand.set_joint_speed([10] * 6)
            state = self.read_joint_state()
            self._hand.finger_move(state)
        except Exception:
            pass

    def close(self) -> None:
        try:
            if hasattr(self._hand, "close_can"):
                self._hand.close_can()
        except Exception:
            pass


class MockBackend:
    """无硬件模拟：触觉矩阵默认全 0，可通过 inject_touch 注入按压。"""

    def __init__(self, speed: int = 35, torque: int = 50):
        self.speed = speed
        self.torque = torque
        self._lock = threading.Lock()
        self._matrix = [[[0] * 6 for _ in range(12)] for _ in range(5)]
        self._state = [255, 179, 255, 255, 255, 255]
        self.pose_history: List[List[int]] = []

    def is_connected(self) -> bool:
        return True

    def rx_packets(self) -> Optional[int]:
        # 模拟后端没有真实 CAN 帧，返回 None 表示“不适用”，不参与健康判定。
        return None

    def read_joint_state(self) -> List[int]:
        with self._lock:
            return list(self._state)

    def read_matrix(self) -> Any:
        with self._lock:
            return [[list(row) for row in finger] for finger in self._matrix]

    def execute_pose(self, pose: Sequence[int], speed: int, torque: int) -> None:
        with self._lock:
            self._state = [int(v) for v in pose]
            self.pose_history.append(self._state)
        time.sleep(0.01)

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass

    # ---------- 测试/演示辅助 ----------
    def inject_touch(self, fingers: Sequence[int], value: int = 200, cells: int = 8) -> None:
        """在指定手指的阵列中心注入一片凸起。"""
        with self._lock:
            for finger in fingers:
                for r in range(2, 10):
                    for c in range(1, 5):
                        if cells <= 0:
                            break
                        self._matrix[finger][r][c] = value
                        cells -= 1

    def clear_touch(self) -> None:
        with self._lock:
            self._matrix = [[[0] * 6 for _ in range(12)] for _ in range(5)]


class HandIO:
    def __init__(
        self,
        backend: HandBackend,
        target_hz: float = 15.0,
        data_timeout_ms: int = 400,
        rx_timeout_ms: int = 3000,
        stuck_high_frames: int = 40,
        rest_every_s: float = 0.0,
        rest_s: float = 0.0,
    ):
        self.backend = backend
        self.target_hz = max(1.0, float(target_hz))
        self.data_timeout_ms = int(data_timeout_ms)
        # 手必须在这么久内至少回一帧，否则判“不回话”。比 data_timeout_ms
        # 宽：动作下发会挤占总线，实测恢复要 1-3 秒。
        self.rx_timeout_ms = max(500, int(rx_timeout_ms))
        self.stuck_high_frames = int(stuck_high_frames)
        self.rest_every_s = max(0.0, float(rest_every_s))
        self.rest_s = max(0.0, float(rest_s))
        self._next_rest = float("inf")

        self._lock = threading.Lock()
        self._latest: Optional[TactileFrame] = None
        self._last_ok_ms = 0.0
        # CAN 接口 RX 计数：只有手真的回帧，这个数才会变。
        self._rx_count: Optional[int] = None
        self._last_rx_change_ms = 0.0
        self._stuck_count = 0
        self._invalid_count = 0
        self._invalid_threshold = 10
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._error: Optional[str] = None

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, name="hand-io", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def close(self) -> None:
        self.stop()
        try:
            self.backend.close()
        except Exception:
            pass

    def replace_backend(self, new_backend: HandBackend) -> None:
        """恢复流程用：换掉底层后端并重启轮询线程。"""
        was_running = self._running
        self.stop()
        with self._lock:
            old = self.backend
            self.backend = new_backend
            self._latest = None
            self._last_ok_ms = 0.0
            self._rx_count = None
            self._last_rx_change_ms = 0.0
            self._stuck_count = 0
            self._invalid_count = 0
            self._error = None
        try:
            old.close()
        except Exception:
            pass
        if was_running:
            self.start()

    def _poll_loop(self) -> None:
        period = 1.0 / self.target_hz
        self._next_rest = time.monotonic() + self.rest_every_s if self.rest_every_s else float("inf")
        while self._running:
            # 周期性让触觉板休息，避免持续查询累积把固件刷死
            if time.monotonic() >= self._next_rest:
                time.sleep(self.rest_s)
                self._next_rest = time.monotonic() + self.rest_every_s
            started = time.monotonic()
            try:
                raw = self.backend.read_matrix()
                matrix = matrix_from_backend(raw)
                now_ms = time.monotonic() * 1000.0
                rx_ok = self._sample_rx(now_ms)
                if not rx_ok:
                    # 触觉矩阵是 SDK 缓存：手断电后旧值仍然可读，所以不能
                    # 只看矩阵。CAN 接口 RX 计数不动 = 手根本没回话。
                    with self._lock:
                        self._invalid_count += 1
                        self._error = "hand_not_responding(can_rx_stale)"
                    continue
                if matrix_is_invalid(matrix):
                    # 手没有回传（全 -1）：不更新有效帧时间戳，按断流处理
                    with self._lock:
                        self._invalid_count += 1
                        self._error = "hand_not_replying(all -1)"
                    continue
                frame = TactileFrame(timestamp_ms=now_ms, matrix=matrix)
                with self._lock:
                    self._latest = frame
                    self._last_ok_ms = now_ms
                    self._invalid_count = 0
                    self._error = None
                    if self._is_stuck(matrix):
                        self._stuck_count += 1
                    else:
                        self._stuck_count = 0
            except Exception as exc:  # 断流/通信异常
                with self._lock:
                    self._error = f"{type(exc).__name__}: {exc}"
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, period - elapsed))

    def _sample_rx(self, now_ms: float) -> bool:
        """刷新 CAN RX 计数，返回“最近 rx_timeout_ms 内手有没有回帧”。

        后端不提供计数（模拟后端 / 读不到 sysfs）时返回 True，不参与判定。
        """
        getter = getattr(self.backend, "rx_packets", None)
        count = None
        if callable(getter):
            try:
                count = getter()
            except Exception:
                count = None
        with self._lock:
            if count is None:
                return True
            if self._rx_count is None:
                # 第一次只记基线：之前静默多久无从得知，必须等计数变化。
                self._rx_count = count
                return False
            if count != self._rx_count:
                self._rx_count = count
                self._last_rx_change_ms = now_ms
                return True
            return (now_ms - self._last_rx_change_ms) <= self.rx_timeout_ms

    def _is_stuck(self, matrix) -> bool:
        # 五指同时全部顶满，几乎不可能是正常接触，判为传感器卡高
        for finger in matrix:
            if max(max(row) for row in finger) < 255:
                return False
        return True

    # ---------- 读取 ----------
    def latest_frame(self) -> Optional[TactileFrame]:
        with self._lock:
            return self._latest

    def read_tactile_frame(self, timeout_ms: Optional[int] = None) -> TactileFrame:
        timeout = self.data_timeout_ms * 2 if timeout_ms is None else timeout_ms
        with self._lock:
            frame = self._latest
            last_ok = self._last_ok_ms
            error = self._error
        age = time.monotonic() * 1000.0 - last_ok
        if frame is None or age > timeout:
            raise DataTimeout(f"触觉数据超过 {timeout}ms 未更新: {error or 'no frame'}")
        return frame

    def read_joint_state(self) -> List[int]:
        return self.backend.read_joint_state()

    def _rx_snapshot(self) -> dict:
        now = time.monotonic() * 1000.0
        with self._lock:
            count = self._rx_count
            changed_ms = self._last_rx_change_ms
        tracked = count is not None
        age = int(now - changed_ms) if tracked else None
        ok = (not tracked) or (age is not None and age <= self.rx_timeout_ms)
        return {
            "rx_packets": count,
            "rx_age_ms": age,
            "rx_timeout_ms": self.rx_timeout_ms,
            "rx_ok": ok,
        }

    def health_detail(self) -> dict:
        """健康判据的分解，排障用：能看出到底是断流、卡高还是回传无效。"""
        with self._lock:
            last_ok = self._last_ok_ms
            stuck = self._stuck_count
            invalid = self._invalid_count
            error = self._error
        age = time.monotonic() * 1000.0 - last_ok
        rx = self._rx_snapshot()
        return {
            "age_ms": int(age),
            "timeout_ms": self.data_timeout_ms,
            "stuck": stuck,
            "stuck_limit": self.stuck_high_frames,
            "invalid": invalid,
            "invalid_limit": self._invalid_threshold,
            **rx,
            "error": error,
            "healthy": (age <= self.data_timeout_ms
                        and stuck < self.stuck_high_frames
                        and invalid < self._invalid_threshold
                        and rx["rx_ok"]),
        }

    def data_healthy(self) -> bool:
        with self._lock:
            last_ok = self._last_ok_ms
            stuck = self._stuck_count
            invalid = self._invalid_count
        age = time.monotonic() * 1000.0 - last_ok
        return (
            age <= self.data_timeout_ms
            and stuck < self.stuck_high_frames
            and invalid < self._invalid_threshold
            and self._rx_snapshot()["rx_ok"]
        )

    def last_error(self) -> Optional[str]:
        with self._lock:
            return self._error

    # ---------- 动作（只允许仲裁器调用） ----------
    def _execute_pose(self, pose: Sequence[int], speed: int, torque: int) -> None:
        self.backend.execute_pose(pose, speed, torque)

    def emergency_stop(self) -> None:
        self.backend.stop()

    def is_connected(self) -> bool:
        try:
            return self.backend.is_connected()
        except Exception:
            return False


def open_hand_io(config) -> HandIO:
    """按配置创建 HandIO（auto 优先真机，失败回退 mock）。"""
    hand_cfg = config.system.get("hand", {})
    sampling = config.thresholds.get("sampling", {})
    backend_name = str(hand_cfg.get("backend", "auto")).lower()

    backend: HandBackend
    if backend_name == "mock":
        backend = MockBackend(speed=int(hand_cfg.get("speed", 35)), torque=int(hand_cfg.get("torque", 50)))
    elif backend_name == "real":
        backend = RealL6Backend(
            hand_type=str(hand_cfg.get("hand_type", "left")),
            hand_joint=str(hand_cfg.get("hand_joint", "L6")),
            can=str(hand_cfg.get("can", "can0")),
            sdk_path=str(hand_cfg.get("sdk_path", "")),
            speed=int(hand_cfg.get("speed", 35)),
            torque=int(hand_cfg.get("torque", 50)),
            open_on_start=bool(hand_cfg.get("open_on_start", True)),
            spread=bool(sampling.get("spread", False)),
        )
    else:  # auto
        try:
            backend = RealL6Backend(
                hand_type=str(hand_cfg.get("hand_type", "left")),
                hand_joint=str(hand_cfg.get("hand_joint", "L6")),
                can=str(hand_cfg.get("can", "can0")),
                sdk_path=str(hand_cfg.get("sdk_path", "")),
                speed=int(hand_cfg.get("speed", 35)),
                torque=int(hand_cfg.get("torque", 50)),
                open_on_start=bool(hand_cfg.get("open_on_start", True)),
                spread=bool(sampling.get("spread", False)),
            )
        except Exception as exc:
            print(f"[hand] 真机连接失败，回退 MockHand: {exc}")
            backend = MockBackend(speed=int(hand_cfg.get("speed", 35)), torque=int(hand_cfg.get("torque", 50)))

    return HandIO(
        backend,
        target_hz=float(sampling.get("target_hz", 15)),
        data_timeout_ms=int(sampling.get("data_timeout_ms", 400)),
        rx_timeout_ms=int(sampling.get("rx_timeout_ms", 3000)),
        stuck_high_frames=int(sampling.get("stuck_high_frames", 40)),
        rest_every_s=float(sampling.get("rest_every_s", 0)),
        rest_s=float(sampling.get("rest_s", 0)),
    )
