"""手部桥接 WebSocket 服务：给桌面应用发送白名单动作。

运行（在 Linux 虚拟机/小主机上）：
    python -m heartmuse.bridge_server --host 127.0.0.1 --port 8765

协议：
    {"cmd":"action","name":"greet","request_id":"r1"}
    -> {"type":"ack","request_id":"r1","accepted":true}
    -> {"type":"done","request_id":"r1","ok":true,"duration_ms":1500}

    {"cmd":"stop"}  -> 立即停止当前动作
    {"cmd":"ping"}  -> {"type":"health","data_healthy":true,"busy":false}

    击掌（阶段一 H09）：
    {"cmd":"action","name":"high_five","request_id":"r1"}
    -> ack / state{busy:true}
    -> state{phase:"waiting_touch"}（张掌定格，等待儿童接触）
    -> touch{event:"high_five",fingers,peak,duration_ms}（检测到接触）
    -> done{touched:true|false}

动作白名单：greet / wave / open_palm / rest / high_five，其他一律拒绝。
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
from .core.tactile import TactileProcessor

OPEN = [255, 179, 255, 255, 255, 255]
PRE = [220, 170, 220, 220, 220, 220]
WAVE_A = [255, 179, 150, 150, 255, 255]
WAVE_B = OPEN
# 击掌邀请：食指/中指/无名指/小指一起缓慢伸收一点（拇指不动）；不合拢、不抓握。
BECKON = [255, 179, 205, 215, 225, 235]
# OK 手势：拇指/食指靠近，其余三指张开。非接触动作，真机前需在软垫上标定。
OK_SIGN = [165, 120, 175, 255, 255, 255]
# 软拳：五指缓慢收拢后停住。等待孩子碰拳期间保持不动，避免夹手。
FIST = [140, 120, 90, 90, 90, 90]

ALLOWED = {"greet", "wave", "open_palm", "rest", "high_five",
           "ok_sign", "fist_bump"}
# 猜拳姿势：只保存并保持，不自动回 OPEN；由 9099 的 /api/rps 调用。
RPS_POSES = {
    "ROCK": FIST,
    "PAPER": OPEN,
    "SCISSORS": [230, 179, 255, 255, 120, 120],
}
HIGH_FIVE_WAIT_S = 10.0
FIST_BUMP_WAIT_S = 10.0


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
        # 猜拳姿势单独用更强的速度和力矩：默认配置里的 speed=20、torque=10
        # 只够轻轻保持姿态，摆不出可辨认的石头/布/剪刀（SDK 默认力矩是 200）。
        self.pose_speed = int(hand_cfg.get("pose_speed", 100))
        self.pose_torque = int(hand_cfg.get("pose_torque", 180))
        # 击掌是接触类动作：四指往掌心方向伸收，孩子的手可能正放在掌上，
        # 所以不用猜拳那档 180，取 SDK 默认的三成（60）——看得清，但夹手力
        # 有限。默认配置的 10 只够轻轻顶住，动作几乎看不见。
        self.high_five_speed = int(hand_cfg.get("high_five_speed", 60))
        self.high_five_torque = int(hand_cfg.get("high_five_torque", 60))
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
    @staticmethod
    def _clamp_level(value) -> int:
        try:
            return max(0, min(255, int(value)))
        except (TypeError, ValueError):
            return 0

    def play(self, name: str, speed: Optional[int] = None,
             torque: Optional[int] = None) -> int:
        if name not in ALLOWED:
            raise ValueError("action_not_allowed")
        # 非接触动作允许调用方指定档位（检测时要看得见手在动）；
        # 击掌/碰拳有接触风险，固定走各自的专用档位，不接受覆盖。
        if name in ("high_five", "fist_bump"):
            speed = None
            torque = None
        spd = self.speed if speed is None else self._clamp_level(speed)
        trq = self.torque if torque is None else self._clamp_level(torque)
        started = time.monotonic()
        with self.lock:
            self.busy = True
            self.cancel.clear()
            try:
                # 动作下发不依赖触觉回传：L6 已知会「能收、能 ACK、能动、
                # 不回话」，若把触觉新鲜度当作出手前提，所有奖励手势都会
                # 被拦在门外。触觉只用于接触判定，不用于放行动作。
                if not self.hand.data_healthy():
                    detail = self.hand.health_detail()
                    self.logger.log("bridge_action_unhealthy", action=name,
                                    **detail)
                self.logger.log("bridge_action_start", action=name,
                                speed=spd, torque=trq)
                move = lambda pose: self._move(pose, speed=spd, torque=trq)
                if name == "open_palm":
                    move(OPEN)
                    self._sleep(600)
                elif name == "ok_sign":
                    move(OK_SIGN)
                    self._sleep(900)
                elif name == "greet":
                    move(PRE)
                    self._sleep(400)
                    move(OPEN)
                    self._sleep(700)
                elif name == "wave":
                    for _ in range(2):
                        move(WAVE_A)
                        self._sleep(450)
                        move(WAVE_B)
                        self._sleep(450)
                    move(OPEN)
                elif name == "rest":
                    move(OPEN)
                    self._sleep(400)
                move(OPEN)
            finally:
                self.busy = False
        return int((time.monotonic() - started) * 1000)

    def play_pose(self, name: str) -> int:
        """摆出猜拳姿势并保持，不自动回到张开位。"""
        pose = RPS_POSES.get(name)
        if pose is None:
            raise ValueError("pose_not_allowed")
        started = time.monotonic()
        with self.lock:
            self.busy = True
            self.cancel.clear()
            try:
                # 猜拳只下发动作、不依赖触觉；L6 触觉偶发“只收不回”时
                # 仍然允许出拳，避免整局卡住。
                if not self.hand.data_healthy():
                    detail = self.hand.health_detail()
                    self.logger.log("bridge_pose_unhealthy", action=f"rps_{name}",
                                    **detail)
                self._move(pose, speed=self.pose_speed, torque=self.pose_torque)
                self.logger.log("bridge_pose_sent", action=f"rps_{name}",
                                pose=list(pose), speed=self.pose_speed,
                                torque=self.pose_torque)
                self._sleep(400)
            finally:
                self.busy = False
        return int((time.monotonic() - started) * 1000)

    def play_high_five(self, send) -> dict:
        """张掌等待击掌：四指一起缓慢伸收邀请，拇指不动、不合拢、不靠近。

        安全前提由部署方保证（软包覆掌面、限力矩、成人陪同）；
        本方法不做任何抓握动作，等待期间只接受 stop。
        """
        started = time.monotonic()
        with self.lock:
            self.busy = True
            self.cancel.clear()
            try:
                # 击掌邀请不需要触觉也能做：手照常张掌、四指邀请。
                # 触觉只负责判定「碰到了没有」；触觉不可用时退化为
                # 盲邀请，到时由游戏侧按超时回退到屏幕虚拟击掌。
                tactile_ok = self.hand.data_healthy()
                if not tactile_ok:
                    detail = self.hand.health_detail()
                    self.logger.log("bridge_high_five_degraded",
                                    action="high_five", **detail)

                # 击掌全程用「接触档」速度/力矩，保证伸收看得见又不至于夹手。
                h5 = {"speed": self.high_five_speed,
                      "torque": self.high_five_torque}

                # 1) 到固定掌位并停稳
                self._move(OPEN, **h5)
                self._sleep(600)

                # 2) 触觉基线：优先用标定文件，没有就现场采几帧空载
                tactile: Optional[TactileProcessor] = None
                if tactile_ok:
                    tactile = TactileProcessor(self.config)
                    baseline_path = self.config.base_dir / "baseline.json"
                    if not tactile.load_baseline(baseline_path):
                        frames = []
                        for _ in range(6):
                            try:
                                frames.append(
                                    self.hand.read_tactile_frame(timeout_ms=200))
                            except Exception:
                                break
                        if len(frames) >= 2:
                            tactile.capture_baseline(frames)

                    # 击掌的接触通常只有 1-2 根手指、掌心轻碰，阈值比常规输入放宽一档
                    for finger_name in ("thumb", "index", "middle", "ring", "little"):
                        finger_cfg = tactile.per_finger.setdefault(finger_name, {})
                        finger_cfg["contact_threshold"] = min(
                            int(finger_cfg.get("contact_threshold", 40)), 30)
                        finger_cfg["min_cells"] = min(
                            int(finger_cfg.get("min_cells", 3)), 2)

                send({"type": "state", "phase": "waiting_touch",
                      "action": "high_five"})
                self.logger.log("bridge_high_five_wait", timeout_s=HIGH_FIVE_WAIT_S)

                # 3) 主动邀请 + 接触检测：
                #    - 每轮让四指一起缓慢伸收一次（拇指保持不动），再静止采样；
                #    - 只在静止窗口判定触觉，避免把主动动作误判成儿童接触。
                deadline = time.monotonic() + HIGH_FIVE_WAIT_S
                touched = False
                info = {}
                self.logger.log("bridge_high_five_beckon", action="high_five",
                                speed=h5["speed"], torque=h5["torque"])
                while time.monotonic() < deadline:
                    if self.cancel.is_set():
                        raise Cancelled("cancelled")
                    self._move(BECKON, **h5)
                    self._sleep(420)
                    self._move(OPEN, **h5)
                    # 动作刚结束时触觉采集会被挤掉几百毫秒，先稳一下再采样
                    self._sleep(300)

                    peaks = [0, 0, 0, 0, 0]
                    frames = 0
                    sample_deadline = min(deadline, time.monotonic() + 1.0)
                    # 触觉不可用时不做无意义的采样等待，只保留可见的邀请动作。
                    while (tactile is not None
                           and time.monotonic() < sample_deadline):
                        if self.cancel.is_set():
                            raise Cancelled("cancelled")
                        try:
                            frame = self.hand.read_tactile_frame(timeout_ms=150)
                        except Exception:
                            time.sleep(0.05)
                            continue
                        frames += 1
                        features = tactile.update(frame)
                        for i, feature in enumerate(features):
                            if i < len(peaks) and feature.peak > peaks[i]:
                                peaks[i] = feature.peak
                        contact = [f for f in features if f.contact]
                        if len(contact) >= 2:
                            touched = True
                            info = {
                                "fingers": len(contact),
                                "peak": max(f.peak for f in features),
                                "duration_ms": int((time.monotonic() - started) * 1000),
                            }
                            break
                    if tactile is not None:
                        self.logger.log("bridge_high_five_sample",
                                        peaks=peaks, frames=frames)
                    else:
                        # 没有触觉可采样时，用同等时长的停顿保持邀请节奏，
                        # 避免四指连续抽动。
                        self._sleep(1000)
                    if touched:
                        break

                if touched:
                    send({"type": "touch", "event": "high_five", **info})
                    self.logger.log("bridge_high_five_touch", **info)
                    self._sleep(300)
                self._move(OPEN, **h5)
                return {"touched": touched, **info}
            finally:
                self.busy = False

    def play_fist_bump(self, send) -> dict:
        """软拳等待碰拳：先缓慢握成软拳并停稳，再等待孩子轻碰拳背。

        安全前提：固定底座、软包覆拳面、限力矩、成人陪同。
        握拳在邀请前完成；等待期间手指不再运动，不抓握、不合拢。
        """
        started = time.monotonic()
        with self.lock:
            self.busy = True
            self.cancel.clear()
            try:
                # 与击掌一致：动作可下发；触觉只用于接触判定。
                tactile_ok = self.hand.data_healthy()
                if not tactile_ok:
                    detail = self.hand.health_detail()
                    self.logger.log("bridge_fist_bump_degraded",
                                    action="fist_bump", **detail)

                # 1) 先缓慢握成软拳，停稳后再邀请孩子碰拳。
                self._move(FIST)
                self._sleep(800)

                # 2) 触觉基线与击掌一致：优先用标定文件，否则现场采空载。
                tactile: Optional[TactileProcessor] = None
                if tactile_ok:
                    tactile = TactileProcessor(self.config)
                    baseline_path = self.config.base_dir / "baseline.json"
                    if not tactile.load_baseline(baseline_path):
                        frames = []
                        for _ in range(6):
                            try:
                                frames.append(
                                    self.hand.read_tactile_frame(timeout_ms=200))
                            except Exception:
                                break
                        if len(frames) >= 2:
                            tactile.capture_baseline(frames)

                    for finger_name in ("thumb", "index", "middle", "ring", "little"):
                        finger_cfg = tactile.per_finger.setdefault(finger_name, {})
                        finger_cfg["contact_threshold"] = min(
                            int(finger_cfg.get("contact_threshold", 40)), 30)
                        finger_cfg["min_cells"] = min(
                            int(finger_cfg.get("min_cells", 3)), 2)

                send({"type": "state", "phase": "waiting_touch",
                      "action": "fist_bump"})
                self.logger.log("bridge_fist_bump_wait", timeout_s=FIST_BUMP_WAIT_S)

                # 3) 等待期间只采样、不再动手指：避免握拳动作本身被误判为接触，
                #    也避免在孩子手靠近时夹手。
                deadline = time.monotonic() + FIST_BUMP_WAIT_S
                touched = False
                info = {}
                while time.monotonic() < deadline:
                    if self.cancel.is_set():
                        raise Cancelled("cancelled")
                    peaks = [0, 0, 0, 0, 0]
                    frames = 0
                    sample_deadline = min(deadline, time.monotonic() + 1.0)
                    while (tactile is not None
                           and time.monotonic() < sample_deadline):
                        if self.cancel.is_set():
                            raise Cancelled("cancelled")
                        try:
                            frame = self.hand.read_tactile_frame(timeout_ms=150)
                        except Exception:
                            time.sleep(0.05)
                            continue
                        frames += 1
                        features = tactile.update(frame)
                        for i, feature in enumerate(features):
                            if i < len(peaks) and feature.peak > peaks[i]:
                                peaks[i] = feature.peak
                        contact = [f for f in features if f.contact]
                        if len(contact) >= 2:
                            touched = True
                            info = {
                                "fingers": len(contact),
                                "peak": max(f.peak for f in features),
                                "duration_ms": int((time.monotonic() - started) * 1000),
                            }
                            break
                    if tactile is not None:
                        self.logger.log("bridge_fist_bump_sample",
                                        peaks=peaks, frames=frames)
                    if touched:
                        break
                    self._sleep(1000 if tactile is None else 100)

                if touched:
                    send({"type": "touch", "event": "fist_bump", **info})
                    self.logger.log("bridge_fist_bump_touch", **info)
                    self._sleep(300)
                self._move(OPEN)
                return {"touched": touched, **info}
            finally:
                self.busy = False

    def stop(self) -> None:
        self.cancel.set()
        try:
            self.hand.emergency_stop()
        except Exception:
            pass

    def _move(self, pose, speed: Optional[int] = None,
              torque: Optional[int] = None) -> None:
        if self.cancel.is_set():
            raise Cancelled("cancelled")
        self.hand._execute_pose(
            pose,
            self.speed if speed is None else speed,
            self.torque if torque is None else torque,
        )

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

    def run_action(websocket, name: str, request_id: str,
                   speed=None, torque=None) -> None:
        if bridge.busy:
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": "busy"})
            return
        send(websocket, {"type": "ack", "request_id": request_id,
                         "accepted": True, "action": name})
        send(websocket, {"type": "state", "busy": True, "action": name})
        try:
            if name in ("high_five", "fist_bump"):
                player = (bridge.play_high_five if name == "high_five"
                          else bridge.play_fist_bump)
                info = player(lambda payload: send(websocket, payload))
                send(websocket, {"type": "done", "request_id": request_id,
                                 "ok": True, "touched": bool(info.get("touched")),
                                 "fingers": info.get("fingers"),
                                 "peak": info.get("peak"),
                                 "duration_ms": info.get("duration_ms")})
            else:
                duration = bridge.play(name, speed=speed, torque=torque)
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

    def run_pose(websocket, name: str, request_id: str) -> None:
        if bridge.busy:
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": "busy"})
            return
        send(websocket, {"type": "ack", "request_id": request_id,
                         "accepted": True, "action": f"rps_{name}"})
        send(websocket, {"type": "state", "busy": True, "action": f"rps_{name}"})
        try:
            duration = bridge.play_pose(name)
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": True, "pose": name,
                             "duration_ms": duration})
        except Cancelled:
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False, "error": "cancelled"})
        except Exception as exc:
            bridge.logger.log("bridge_action_error", action=f"rps_{name}",
                              error=str(exc))
            send(websocket, {"type": "done", "request_id": request_id,
                             "ok": False,
                             "error": f"{type(exc).__name__}: {exc}"})
        finally:
            send(websocket, {"type": "state", "busy": False, "action": f"rps_{name}"})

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
                threading.Thread(target=run_action,
                                 args=(websocket, name, request_id,
                                       data.get("speed"), data.get("torque")),
                                 daemon=True).start()
            elif cmd == "pose":
                name = str(data.get("name", "")).upper()
                request_id = str(data.get("request_id", ""))
                if name not in RPS_POSES:
                    send(websocket, {"type": "done", "request_id": request_id,
                                     "ok": False, "error": "pose_not_allowed"})
                    continue
                threading.Thread(target=run_pose,
                                 args=(websocket, name, request_id),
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
                    "speed": bridge.speed,
                    "torque": bridge.torque,
                    "detail": detail,
                })
            elif cmd == "state":
                # 诊断用：完整健康明细 + 当前档位，不驱动任何东西。
                detail = bridge.hand.health_detail()
                send(websocket, {
                    "type": "state",
                    "busy": bridge.busy,
                    "data_healthy": detail["healthy"],
                    "speed": bridge.speed,
                    "torque": bridge.torque,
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
