"""手部桥接 WebSocket 服务：给桌面应用发送白名单动作。

运行（在 Linux 虚拟机/小主机上）：
    python -m heartmuse.bridge_server --host 127.0.0.1 --port 8765

协议：
    {"cmd":"action","name":"greet","request_id":"r1"}
    -> {"type":"ack","request_id":"r1","accepted":true}
    -> {"type":"done","request_id":"r1","ok":true,"duration_ms":1500}

    {"cmd":"stop"}  -> 立即停止当前动作
    {"cmd":"ping"}  -> {"type":"health","data_healthy":true,"busy":false}

动作白名单：greet / wave / open_palm / rest，其他一律拒绝。
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from typing import Optional

from .config import load_config
from .core.hand_io import open_hand_io
from .core.logger import EventLogger

OPEN = [255, 179, 255, 255, 255, 255]
PRE = [220, 170, 220, 220, 220, 220]
WAVE_A = [255, 179, 150, 150, 255, 255]
WAVE_B = OPEN

ALLOWED = {"greet", "wave", "open_palm", "rest"}


class Cancelled(RuntimeError):
    pass


class HandBridge:
    def __init__(self, config):
        self.config = config
        self.logger = EventLogger(
            self._resolve(config.system.get("logging", {}).get("path", "logs/events.jsonl")),
            echo_console=True,
        )
        hand_cfg = config.system.setdefault("hand", {})
        hand_cfg["backend"] = "real"
        self.hand = open_hand_io(config)
        self.speed = int(hand_cfg.get("speed", 20))
        self.torque = int(hand_cfg.get("torque", 10))
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.busy = False
        self.hand.start()

    def ready(self, timeout_s: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.hand.data_healthy():
                return True
            time.sleep(0.1)
        return False

    def _wait_healthy(self, timeout_s: float) -> bool:
        """动作前短暂等触觉恢复。

        L6 的触觉采集和动作下发共用 CAN 总线，动作结束时采集会被挤掉
        几百毫秒，data_healthy 会瞬时变 false。这不是真故障，等一下就恢复；
        直接判失败会让 wave 这类偶发动作用不了。
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.hand.data_healthy():
                return True
            time.sleep(0.05)
        return False

    # ---------- 动作 ----------
    def play(self, name: str) -> int:
        if name not in ALLOWED:
            raise ValueError("action_not_allowed")
        started = time.monotonic()
        with self.lock:
            self.busy = True
            self.cancel.clear()
            try:
                if not self._wait_healthy(3.5):
                    detail = self.hand.health_detail()
                    self.logger.log("bridge_unhealthy", action=name, **detail)
                    raise RuntimeError(f"hand_data_unhealthy({detail})")
                if name == "open_palm":
                    self._move(OPEN)
                    self._sleep(600)
                elif name == "greet":
                    self._move(PRE)
                    self._sleep(400)
                    self._move(OPEN)
                    self._sleep(700)
                elif name == "wave":
                    for _ in range(2):
                        self._move(WAVE_A)
                        self._sleep(450)
                        self._move(WAVE_B)
                        self._sleep(450)
                    self._move(OPEN)
                elif name == "rest":
                    self._move(OPEN)
                    self._sleep(400)
                self._move(OPEN)
            finally:
                self.busy = False
        return int((time.monotonic() - started) * 1000)

    def stop(self) -> None:
        self.cancel.set()
        try:
            self.hand.emergency_stop()
        except Exception:
            pass

    def _move(self, pose) -> None:
        if self.cancel.is_set():
            raise Cancelled("cancelled")
        self.hand._execute_pose(pose, self.speed, self.torque)

    def _sleep(self, ms: int) -> None:
        deadline = time.monotonic() + ms / 1000.0
        while time.monotonic() < deadline:
            if self.cancel.is_set():
                raise Cancelled("cancelled")
            time.sleep(0.02)

    def _resolve(self, path: str):
        from pathlib import Path
        p = Path(path)
        if p.is_absolute():
            return p
        return self.config.base_dir.parent / p


def make_handler(bridge: HandBridge):
    send_lock = threading.Lock()

    def send(websocket, payload: dict) -> None:
        with send_lock:
            try:
                websocket.send(json.dumps(payload))
            except Exception:
                pass

    def run_action(websocket, name: str, request_id: str) -> None:
        if bridge.busy:
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": "busy"})
            return
        send(websocket, {"type": "ack", "request_id": request_id,
                         "accepted": True, "action": name})
        send(websocket, {"type": "state", "busy": True, "action": name})
        try:
            duration = bridge.play(name)
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": True, "duration_ms": duration})
        except Cancelled:
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": "cancelled"})
        except Exception as exc:
            bridge.logger.log("bridge_action_error", action=name, error=str(exc))
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            send(websocket, {"type": "state", "busy": False, "action": name})

    def handler(websocket):
        for raw in websocket:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                send(websocket, {"type": "error", "error": "invalid_json"})
                continue
            cmd = str(data.get("cmd", ""))
            if cmd == "action":
                name = str(data.get("name", ""))
                request_id = str(data.get("request_id", ""))
                if name not in ALLOWED:
                    send(websocket, {"type": "done", "request_id": request_id,
                                     "ok": False, "error": "action_not_allowed"})
                    continue
                threading.Thread(target=run_action, args=(websocket, name, request_id),
                                 daemon=True).start()
            elif cmd == "stop":
                bridge.stop()
                send(websocket, {"type": "state", "busy": False, "reason": "stop"})
            elif cmd == "ping":
                detail = bridge.hand.health_detail()
                send(websocket, {
                    "type": "health",
                    "data_healthy": detail["healthy"],
                    "busy": bridge.busy,
                    "detail": detail,
                })
            else:
                send(websocket, {"type": "error", "error": f"unknown_cmd:{cmd}"})
    return handler


def run(host: str, port: int, config_dir: Optional[str] = None) -> None:
    from websockets.sync.server import serve

    config = load_config(config_dir)
    bridge = HandBridge(config)
    # L6 触觉线程启动后需要几秒才稳定；等久一点，避免客户端首个动作因
    # hand_data_unhealthy 直接失败。
    healthy = bridge.ready(15.0)
    print(f"hand bridge: healthy={healthy} speed={bridge.speed} torque={bridge.torque}")
    handler = make_handler(bridge)
    with serve(handler, host, port) as server:
        print(f"hand bridge listening on ws://{host}:{port}/hand")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            bridge.stop()
            bridge.hand.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="HeartMuse 手部桥接服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()
    run(args.host, args.port, args.config_dir)


if __name__ == "__main__":
    main()
