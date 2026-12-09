from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from heartmuse.config import load_config  # noqa: E402
from heartmuse.core.types import FingerFeatures, FINGER_NAMES, FINGER_ORDER  # noqa: E402


def config():
    return load_config(ROOT / "config")


def features(contact_fingers=(), peak=200, active_cells=8):
    contact = set(contact_fingers)
    return [
        FingerFeatures(
            finger=f,
            name=FINGER_NAMES[f],
            total=peak * active_cells if f in contact else 0,
            peak=peak if f in contact else 0,
            active_cells=active_cells if f in contact else 0,
            contact=f in contact,
        )
        for f in FINGER_ORDER
    ]
