"""工作人员界面服务：标准库 HTTP + 轮询，不依赖 FastAPI。

启动：
    python -m heartmuse.ui.server --config-dir config [--mock] [--port 8765]

页面能力：
    - 选择并发送 4 条消息
    - 开始/停止触觉输入
    - 显示当前状态、五指接触、吧唧提示
    - 急停（需确认）与人工复位
    - 事件日志（JSONL 同源）
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlparse, parse_qs

from ..core.engine import Engine

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    server_version = "HeartMuse/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # 静默访问日志
        return

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html)
            return
        if parsed.path == "/api/status":
            self._send_json(self.engine.status())
            return
        if parsed.path == "/api/messages":
            messages = self.engine.config.messages.get("messages", {})
            self._send_json(
                {
                    "messages": {
                        mid: {"label": data.get("label", mid), "pattern": data.get("pattern", "")}
                        for mid, data in messages.items()
                    }
                }
            )
            return
        if parsed.path == "/api/events":
            query = parse_qs(parsed.query)
            since = int(query.get("since", ["0"])[0])
            self._send_json(
                {
                    "events": self.engine.events(since_seq=since),
                    "last_seq": self.engine.logger.last_seq,
                }
            )
            return
        self._send_json({"error": "not found"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/action":
            self._send_json({"error": "not found"}, status=404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY:
            self._send_json({"error": "body too large"}, status=413)
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send_json({"error": "invalid json"}, status=400)
            return

        action = str(payload.get("action", ""))
        ok = False
        detail = ""
        if action == "select":
            ok = self.engine.select_message(str(payload.get("message_id", "")))
        elif action == "send":
            ok = self.engine.send()
        elif action == "input_start":
            ok = self.engine.start_input()
        elif action == "input_stop":
            self.engine.stop_input()
            ok = True
        elif action == "clear_alert":
            ok = self.engine.clear_alert()
        elif action == "estop":
            self.engine.emergency_stop("staff_ui")
            ok = True
        elif action == "reset":
            ok = self.engine.reset(confirmed=bool(payload.get("confirmed", False)))
            if not ok:
                detail = "复位需要勾选人工检查确认"
        elif action == "baseline":
            ok = self.engine.capture_baseline()
        else:
            detail = f"未知 action: {action}"
        self._send_json({"ok": ok, "detail": detail, "status": self.engine.status()})


def run(config_dir: str | None = None, mock: bool = False, host: str | None = None, port: int | None = None) -> None:
    engine = Engine.build(config_dir=config_dir, backend="mock" if mock else None, start=True)
    ui_cfg = engine.config.system.get("ui", {})
    host = host or str(ui_cfg.get("host", "127.0.0.1"))
    port = int(port or ui_cfg.get("port", 8765))

    Handler.engine = engine
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"HeartMuse 工作人员界面: http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        engine.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="HeartMuse 工作人员界面")
    parser.add_argument("--config-dir", default=None)
    parser.add_argument("--mock", action="store_true", help="使用 MockHand，不连接真机")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    run(args.config_dir, args.mock, args.host, args.port)


if __name__ == "__main__":
    main()
