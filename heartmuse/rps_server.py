"""灵巧手猜拳 HTTP 接口（给 forest-picnic 的网页小游戏使用）。

9099 只做协议转换：把网页的 HTTP 请求转成 8765 桥接的 `pose` 命令。
不直接打开 CAN，也不另起一套手部 SDK，避免和桥接抢触觉/动作。

    GET  /api/health
    GET  /api/state
    POST /api/rps  {"pose": "ROCK"|"PAPER"|"SCISSORS"}
    POST /api/stop

运行（在 l6-vm 内）：
    python -m heartmuse.rps_server --host 0.0.0.0 --port 9099
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

try:
    from websockets.sync.client import connect as ws_connect
except Exception:  # pragma: no cover - 只在缺少依赖时触发
    ws_connect = None

POSES = {"ROCK", "PAPER", "SCISSORS"}
MIN_GAP_S = 0.8


class BridgeProxy:
    """用一条短连接完成一次 8765 请求/响应。"""

    def __init__(self, url: str, timeout_s: float = 5.0):
        self.url = url
        self.timeout_s = float(timeout_s)
        self._lock = threading.Lock()
        self._request_id = 0
        self._last_at = 0.0

    def _call(self, payload: Dict[str, Any], timeout_s: Optional[float] = None) -> Dict[str, Any]:
        if ws_connect is None:
            raise RuntimeError("websockets_not_installed")
        timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        request_id = str(payload.get("request_id") or "")
        with ws_connect(self.url, open_timeout=3, close_timeout=1) as ws:
            ws.send(json.dumps(payload))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    message = ws.recv(timeout=max(0.05, deadline - time.monotonic()))
                except Exception:
                    break
                try:
                    data = json.loads(message)
                except Exception:
                    continue
                kind = data.get("type")
                if kind == "error":
                    return {"type": "error", "error": data.get("error")}
                if kind == "health":
                    return data
                if request_id and data.get("request_id") not in (None, request_id):
                    continue
                if kind == "done":
                    return data
        return {"type": "timeout"}

    def health(self) -> Dict[str, Any]:
        return self._call({"cmd": "ping"}, timeout_s=3.0)

    def pose(self, name: str) -> Dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "error": "busy"}
        try:
            wait = MIN_GAP_S - (time.monotonic() - self._last_at)
            if wait > 0:
                time.sleep(wait)
            self._request_id += 1
            request_id = f"rps{self._request_id}"
            result = self._call({"cmd": "pose", "name": name,
                                 "request_id": request_id}, timeout_s=6.0)
            self._last_at = time.monotonic()
            if result.get("type") == "timeout":
                return {"ok": False, "error": "timeout"}
            return result
        finally:
            self._lock.release()

    def stop(self) -> None:
        try:
            self._call({"cmd": "stop"}, timeout_s=2.0)
        except Exception:
            pass
        self.pose("PAPER")


class Handler(BaseHTTPRequestHandler):
    server_version = "ForestRps/1.0"

    @property
    def bridge(self) -> BridgeProxy:
        return self.server.bridge  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[rps] " + fmt % args, flush=True)

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/api/health", "/api/state"):
            try:
                health = self.bridge.health()
            except Exception as exc:
                self._json(503, {"status": "error", "error": str(exc)})
                return
            detail = health.get("detail") or {}
            self._json(200, {
                "status": "success",
                "healthy": bool(health.get("data_healthy")),
                "busy": bool(health.get("busy")),
                "detail": detail,
            })
            return
        self._json(404, {"status": "error", "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/api/stop":
            try:
                self.bridge.stop()
                self._json(200, {"status": "success"})
            except Exception as exc:
                self._json(500, {"status": "error", "error": str(exc)})
            return
        if path != "/api/rps":
            self._json(404, {"status": "error", "error": "not_found"})
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 4096:
            self._json(400, {"status": "error", "error": "bad_body"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            pose = str(payload.get("pose") or "").upper()
        except Exception:
            self._json(400, {"status": "error", "error": "bad_json"})
            return
        if pose not in POSES:
            self._json(400, {"status": "error", "error": "pose_not_allowed"})
            return

        try:
            result = self.bridge.pose(pose)
        except Exception as exc:
            self._json(503, {"status": "error", "error": str(exc)})
            return
        if result.get("ok"):
            self._json(200, {"status": "success", "pose": pose,
                             "duration_ms": result.get("duration_ms")})
            return
        error = str(result.get("error") or "pose_failed")
        code = 409 if error == "busy" else 500
        self._json(code, {"status": "error", "error": error})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, bridge: BridgeProxy):
        super().__init__(addr, Handler)
        self.bridge = bridge


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="L6 rock-paper-scissors HTTP bridge")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9099)
    parser.add_argument("--bridge", default="ws://127.0.0.1:8765/hand")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    bridge = BridgeProxy(args.bridge)
    server = Server((args.host, args.port), bridge)
    print(f"rps hand api listening on http://{args.host}:{args.port} "
          f"(bridge={args.bridge})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
