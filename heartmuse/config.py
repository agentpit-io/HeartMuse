"""配置加载：所有阈值、姿态、消息、事件都从 config/*.yaml 读取。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Set

import yaml

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@dataclass
class AppConfig:
    base_dir: Path
    events: Dict[str, Any]
    messages: Dict[str, Any]
    poses: Dict[str, Any]
    thresholds: Dict[str, Any]
    system: Dict[str, Any]
    enabled_events: Set[str] = field(default_factory=set)

    # ---------- 便捷访问 ----------
    def threshold(self, *path: str, default: Any = None) -> Any:
        return _dig(self.thresholds, path, default)

    def pose(self, name: str) -> list:
        poses = self.poses.get("poses", {})
        if name not in poses:
            raise KeyError(f"poses.yaml 中缺少姿态: {name}")
        return [int(v) for v in poses[name]]

    def timing(self, name: str) -> int:
        return int(self.poses.get("timing_ms", {}).get(name, 0))

    def message(self, message_id: str) -> Dict[str, Any]:
        messages = self.messages.get("messages", {})
        if message_id not in messages:
            raise KeyError(f"messages.yaml 中缺少消息: {message_id}")
        return messages[message_id]

    def input_event_for(self, finger_name: str, gesture: str) -> str | None:
        mapping = self.events.get("input_map", {}).get(finger_name, {})
        return mapping.get(gesture)

    @property
    def long_press_event(self) -> str:
        return str(self.events.get("long_press", "HELP"))

    @property
    def double_tap_enabled(self) -> bool:
        return bool(self.events.get("double_tap_enabled", False))

    def event_label(self, event: str) -> str:
        return str(self.events.get("dictionary", {}).get(event, event))


def _dig(root: Dict[str, Any], path: tuple[str, ...], default: Any = None) -> Any:
    node: Any = root
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层必须是对象")
    return data


def load_config(config_dir: str | os.PathLike | None = None) -> AppConfig:
    base = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
    base = base.resolve()
    events = _load_yaml(base / "events.yaml")
    messages = _load_yaml(base / "messages.yaml")
    poses = _load_yaml(base / "poses.yaml")
    thresholds = _load_yaml(base / "thresholds.yaml")
    system = _load_yaml(base / "system.yaml")

    enabled = set(str(v) for v in events.get("enabled", []))
    return AppConfig(
        base_dir=base,
        events=events,
        messages=messages,
        poses=poses,
        thresholds=thresholds,
        system=system,
        enabled_events=enabled,
    )
