"""触觉处理：基线扣除、滤波、每指特征、接触确认。

两套独立检测：
  - TactileProcessor：用户输入（手静止，用户碰机器）——用 input 阈值；
  - ContactDetector：机器输出（机器碰用户）——用 output 阈值。

分开的原因：两者方向相反、基线不同、阈值不同，混在一起会互相污染。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from .types import (
    FINGER_NAMES,
    FINGER_ORDER,
    MATRIX_COLS,
    MATRIX_ROWS,
    Finger,
    FingerFeatures,
    TactileFrame,
)

Matrix = Tuple[Tuple[Tuple[int, ...], ...], ...]


def _empty_baseline() -> Matrix:
    return tuple(
        tuple(tuple(0 for _ in range(MATRIX_COLS)) for _ in range(MATRIX_ROWS))
        for _ in range(5)
    )


class TactileProcessor:
    def __init__(self, config):
        self.config = config
        tactile_cfg = config.thresholds.get("tactile", {})
        self.noise_floor = int(tactile_cfg.get("noise_floor", 5))
        self.confirm_frames = int(tactile_cfg.get("confirm_frames", 3))
        self.release_frames = int(tactile_cfg.get("release_frames", 3))
        self.release_ratio = float(tactile_cfg.get("release_ratio", 0.5))
        self.per_finger = tactile_cfg.get("per_finger", {})

        self._baseline: Matrix = _empty_baseline()
        self._features: List[FingerFeatures] = [
            FingerFeatures(f, FINGER_NAMES[f], 0, 0, 0, False) for f in FINGER_ORDER
        ]
        self._confirm = {f: 0 for f in FINGER_ORDER}
        self._release = {f: 0 for f in FINGER_ORDER}

    # ---------- 基线 ----------
    def capture_baseline(self, frames: Iterable[TactileFrame]) -> Matrix:
        """用多帧空载数据逐格取最小值作为基线（对偶发噪声更稳）。"""
        mins: Optional[List[List[List[int]]]] = None
        for frame in frames:
            if mins is None:
                mins = [
                    [[255 for _ in range(MATRIX_COLS)] for _ in range(MATRIX_ROWS)]
                    for _ in range(5)
                ]
            for f in range(5):
                for r in range(MATRIX_ROWS):
                    for c in range(MATRIX_COLS):
                        mins[f][r][c] = min(mins[f][r][c], int(frame.matrix[f][r][c]))
        if mins is None:
            return self._baseline
        self._baseline = tuple(
            tuple(tuple(int(v) for v in row) for row in finger_matrix)
            for finger_matrix in mins
        )
        return self._baseline

    def set_baseline(self, baseline: Matrix) -> None:
        self._baseline = baseline

    def baseline(self) -> Matrix:
        return self._baseline

    def load_baseline(self, path: str | Path) -> bool:
        p = Path(path)
        if not p.exists():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
        self._baseline = tuple(
            tuple(tuple(int(v) for v in row) for row in finger_matrix)
            for finger_matrix in data["baseline"]
        )
        return True

    def save_baseline(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"baseline": self._baseline, "captured_at": __import__("time").time()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ---------- 更新 ----------
    def update(self, frame: TactileFrame) -> List[FingerFeatures]:
        features: List[FingerFeatures] = []
        for finger in FINGER_ORDER:
            cfg = self.per_finger.get(FINGER_NAMES[finger], {})
            threshold = int(cfg.get("contact_threshold", 40))
            min_cells = int(cfg.get("min_cells", 3))

            total = 0
            peak = 0
            active_cells = 0
            for r in range(MATRIX_ROWS):
                for c in range(MATRIX_COLS):
                    value = int(frame.matrix[int(finger)][r][c]) - int(self._baseline[int(finger)][r][c])
                    value -= self.noise_floor
                    if value <= 0:
                        continue
                    total += value
                    active_cells += 1
                    if value > peak:
                        peak = value

            above = peak >= threshold and active_cells >= min_cells
            release_threshold = threshold * self.release_ratio
            below = peak < release_threshold or active_cells < min_cells

            was_contact = self._features[int(finger)].contact
            contact = was_contact
            if above:
                self._confirm[finger] += 1
                self._release[finger] = 0
                if self._confirm[finger] >= self.confirm_frames:
                    contact = True
            elif below:
                self._release[finger] += 1
                self._confirm[finger] = 0
                if self._release[finger] >= self.release_frames:
                    contact = False
            # 介于两者之间：保持原状态

            features.append(
                FingerFeatures(
                    finger=finger,
                    name=FINGER_NAMES[finger],
                    total=total,
                    peak=peak,
                    active_cells=active_cells,
                    contact=contact,
                )
            )
        self._features = features
        return features

    def get_finger_features(self) -> List[FingerFeatures]:
        return list(self._features)

    def contacts(self) -> List[Finger]:
        return [f.finger for f in self._features if f.contact]

    def all_fingers_released(self) -> bool:
        return not any(f.contact for f in self._features)

    def is_data_healthy(self, frame: TactileFrame, max_age_ms: int) -> bool:
        import time

        return (time.monotonic() * 1000.0 - frame.timestamp_ms) <= max_age_ms


class ContactDetector:
    """机器输出阶段的接触检测（方向与用户输入相反）。"""

    def __init__(self, config):
        cfg = config.thresholds.get("output_contact", {})
        self.threshold = int(cfg.get("contact_threshold", 60))
        self.min_cells = int(cfg.get("min_cells", 4))
        self.confirm_frames = int(cfg.get("confirm_frames", 2))
        self._count = 0
        self._contact = False

    def reset(self) -> None:
        self._count = 0
        self._contact = False

    def update(self, frame: TactileFrame) -> bool:
        peak = 0
        cells = 0
        for finger_matrix in frame.matrix:
            for row in finger_matrix:
                for value in row:
                    if value > 0:
                        cells += 1
                        if value > peak:
                            peak = value
        above = peak >= self.threshold and cells >= self.min_cells
        if above:
            self._count += 1
            if self._count >= self.confirm_frames:
                self._contact = True
        else:
            self._count = 0
        return self._contact

    @property
    def contact(self) -> bool:
        return self._contact
