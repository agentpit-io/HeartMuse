"""共享类型与事件结构。"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any, Dict, Tuple


class Finger(IntEnum):
    THUMB = 0
    INDEX = 1
    MIDDLE = 2
    RING = 3
    LITTLE = 4


FINGER_ORDER = (Finger.THUMB, Finger.INDEX, Finger.MIDDLE, Finger.RING, Finger.LITTLE)
FINGER_NAMES = {
    Finger.THUMB: "thumb",
    Finger.INDEX: "index",
    Finger.MIDDLE: "middle",
    Finger.RING: "ring",
    Finger.LITTLE: "little",
}
NAME_TO_FINGER = {name: finger for finger, name in FINGER_NAMES.items()}

# 每根手指的传感器阵列是 12 行 × 6 列
MATRIX_ROWS = 12
MATRIX_COLS = 6


def matrix_from_backend(raw: Any) -> Tuple[Tuple[Tuple[int, ...], ...], ...]:
    """把 numpy 数组 / 嵌套列表统一成 5×12×6 的不可变元组。"""
    if hasattr(raw, "tolist"):
        raw = raw.tolist()
    fingers = []
    for finger_matrix in raw:
        rows = []
        for row in finger_matrix:
            rows.append(tuple(int(v) for v in row))
        fingers.append(tuple(rows))
    if len(fingers) != 5:
        raise ValueError(f"触觉矩阵应有 5 根手指，实际 {len(fingers)}")
    return tuple(fingers)


class Gesture(str, Enum):
    SINGLE = "single"
    DOUBLE = "double"
    LONG = "long"
    INVALID = "invalid"


class Pattern(str, Enum):
    T = "T"
    TT = "TT"
    H = "H"
    T_H = "T-H"


class DialogState(str, Enum):
    IDLE = "IDLE"
    READY = "READY"
    APPROACH = "APPROACH"
    SENDING = "SENDING"
    WAIT_ACK = "WAIT_ACK"
    INPUT = "INPUT"
    RETRY = "RETRY"
    CONFIRMED = "CONFIRMED"
    NEED_ALERT = "NEED_ALERT"
    HELP = "HELP"
    FAULT = "FAULT"
    ESTOP = "ESTOP"


PRIORITY = {
    DialogState.ESTOP: 0,
    DialogState.FAULT: 1,
    DialogState.HELP: 2,
    DialogState.NEED_ALERT: 4,
    DialogState.RETRY: 5,
    DialogState.READY: 9,
}


@dataclass(frozen=True)
class TactileFrame:
    """一帧五指触觉数据。timestamp_ms 使用 time.monotonic() 的毫秒值。"""

    timestamp_ms: float
    matrix: Tuple[Tuple[Tuple[int, ...], ...], ...]

    def finger(self, finger: Finger) -> Tuple[Tuple[int, ...], ...]:
        return self.matrix[int(finger)]


@dataclass(frozen=True)
class FingerFeatures:
    finger: Finger
    name: str
    total: int
    peak: int
    active_cells: int
    contact: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "finger": self.name,
            "total": self.total,
            "peak": self.peak,
            "active_cells": self.active_cells,
            "contact": self.contact,
        }


@dataclass(frozen=True)
class InputEvent:
    event: str
    source: str
    finger_id: str
    gesture: str
    duration_ms: int
    timestamp_ms: int
    session_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event": self.event,
            "source": self.source,
            "finger_id": self.finger_id,
            "gesture": self.gesture,
            "duration_ms": self.duration_ms,
            "timestamp_ms": self.timestamp_ms,
            "session_id": self.session_id,
        }


@dataclass(frozen=True)
class Message:
    message_id: str
    label: str
    pattern: Pattern

    @classmethod
    def from_config(cls, message_id: str, data: Dict[str, Any]) -> "Message":
        return cls(
            message_id=message_id,
            label=str(data.get("label", message_id)),
            pattern=Pattern(str(data["pattern"])),
        )
