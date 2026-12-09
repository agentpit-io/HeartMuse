# HeartMuse · 手心回声

把一只灵巧手（LinkerHand L6）同时变成 **触觉显示器** 和 **触觉键盘**：

- 机器用手**说话**：用短触（T）、双短触（TT）、长触（H）发送 4 条固定消息；
- 用户用手**回答**：短按不同手指表示「收到 / 重复 / 喝水」，长按任意手指表示「求助」。

> 同一只手既输出又输入，形成可记录、可降级、可复盘的触觉对话。

本项目是「手心回声」黑客松方案的工程实现，MIT 开源。

---

## 1. 核心设计

```text
工作人员界面 / 实体按钮
        │
        ▼
  DialogController ──► MotionArbiter ──► MotionPlayer ──► HandIO ──► L6
        │                   ▲                                │
        │                   │ 唯一运动出口                    │
        ▼                   │                                ▼
   EventLogger        InputGestureDetector ◄── TactileProcessor ◄── 触觉帧
                                                    ▲
                                              SafetySupervisor
```

五条硬约束（写进代码，不靠自觉）：

1. **所有主动运动只经过 `MotionArbiter`**，业务层拿不到 `finger_move`；
2. **输入期间手必须静止**：进入 INPUT 时锁定运动，离开时必须等所有手指释放；
3. **输出期间的接触不算用户输入**：输入只在 INPUT 状态处理；
4. **急停 / 故障 / 求助优先**：立即取消动作、清空队列、锁定；
5. **所有阈值来自 `config/*.yaml`**，代码里没有魔法数字。

---

## 2. 快速开始（无硬件）

只需要 Python 3.10+ 和 PyYAML：

```bash
python3 -m pip install -r requirements.txt

# 全链路模拟：选消息 → 发送 → 模拟手指触摸 → 确认 / 重发 / 喝水 / 求助
python tools/mock_demo.py

# 工作人员界面（Mock 模式）
python -m heartmuse.ui.server --mock
# 打开 http://127.0.0.1:8765
```

---

## 3. 真机运行

### 3.1 前置

- LinkerHand L6 左手（CAN 接口，1 Mbps）
- `linkerhand-python-sdk` 已安装；SDK 路径会按「`config/system.yaml` 的 `hand.sdk_path` → 环境变量 `HEARTMUSE_SDK_PATH` → `~/linkerhand-python-sdk`」自动查找
- CAN 已拉起：`sudo ip link set can0 up type can bitrate 1000000`

### 3.2 标定与检查

```bash
# 空载基线（手静止、无人接触），写入 config/baseline.json
python tools/calibrate.py --seconds 3

# 传感器可行性：只读 30 秒，按提示依次按压五指
python tools/sensor_probe.py --seconds 30

# 输入联调：只进入输入模式，不做任何主动动作
python tools/live_input_test.py --seconds 60
```

**首次上真机前，务必把机械手固定在支架上，手指周围不要放人手。**
动作测试只在非人体软垫上进行；急停以物理断电为准。

### 3.3 工作人员界面

```bash
python -m heartmuse.ui.server
# 打开 http://127.0.0.1:8765
```

界面默认只监听 `127.0.0.1`，不对外网开放；没有账号、没有云端、没有密钥。

---

## 4. 输入映射（P0-B）

| 用户动作 | 事件 | 系统行为 |
|---|---|---|
| 拇指短按 | `ACK_YES` | 确认当前消息 |
| 食指短按 | `REPEAT` | 降低速度、增加停顿后重发（最多 3 次） |
| 中指短按 | `NEED_WATER` | 显示「对方需要喝水」 |
| 任意手指长按 ≥0.8 秒 | `HELP` | 立即中断并告警 |

事件白名单在 `config/events.yaml` 的 `enabled` 中；名单外的事件即使被识别也只记日志，不产生动作。

消息库在 `config/messages.yaml`：

| 消息 | 编码 |
|---|---|
| 有人来了 | T |
| 请稍等 | TT |
| 帮助已收到 | H |
| 结束 / 再见 | T-H |

---

## 5. 目录结构

```text
config/
  events.yaml        # 事件字典 + 白名单
  messages.yaml      # 4 条消息与重发降速
  poses.yaml         # 姿态与节奏
  thresholds.yaml    # 每指基线、阈值、帧数、时间窗
  system.yaml        # 后端、日志、界面、安全参数
heartmuse/
  config.py
  core/
    hand_io.py         # 通信 + 触觉轮询 + MockHand
    motion_arbiter.py  # 唯一运动出口、优先级、互斥
    player.py          # T / TT / H / T-H 播放
    safety.py          # watchdog、断流、动作超时
    tactile.py         # 基线、滤波、每指特征、输出接触检测
    input_detector.py  # 短按 / 长按 / 多指 / 滑动 / 冷却
    dialog.py          # 对话状态机、重发、求助、确认
    logger.py          # JSONL 日志
    engine.py          # 组装与主循环
  ui/                  # 标准库 HTTP 工作人员界面
tools/
  sensor_probe.py      # 传感器可行性测试（只读）
  calibrate.py         # 空载基线标定
  live_input_test.py   # 真机输入联调（只读）
  mock_demo.py         # 无硬件全链路演示
tests/                 # unittest，无硬件可跑
```

---

## 6. 测试

```bash
python -m unittest discover -s tests -v
```

覆盖：触觉基线/阈值/串扰、短按/长按/多指/滑动、运动仲裁与急停、对话状态机与重发降速、白名单。

真机数据（2026-12-09，左手 L6S，序列号 `LHL6S-04-298-L-F-1-D`）：

- 触觉类型 2（矩阵式），每指 12×6 = 72 格，五指 360 点；
- 静止基线全 0，手指间串扰为 0；
- 轻按即到 255 满量程 —— 做「哪根手指被碰」非常可靠，做「按了多大力」需要另做更轻的标定。

---

## 7. 安全与边界

- 不开发「掰手指」输入；用户按的是指尖软垫，力矩上限建议先用低值（默认 50）。
- 手内部固件偶发「只收不回」（动作正常、传感器全响应为 `-1`）。症状与恢复：断电 10 秒重上电；USB 转 CAN 需重新挂载。
- 实测高频轮询会诱发上述卡死：15 Hz 和 8 Hz 连续读矩阵都会在几十秒到几分钟内让触觉板停止回传；本项目默认降到 5 Hz（5.5 Hz 实测可稳定跑满 150 秒），并在检测到全 `-1` 时直接判故障，不再把无效数据当成「没有接触」。
- 本项目的急停是软件停止 + 物理断电兜底；软件停止不能替代物理断电。
- 界面与核心都不写日志到外网；日志只落在本机 `logs/events.jsonl`。

## 8. 隐私与密钥

- 本项目**不包含、不需要任何大模型密钥或云服务凭据**；
- 没有网络请求、没有遥测；
- `config/baseline.json` 与 `logs/` 是机器本地数据，已在 `.gitignore` 中排除。

## 9. 许可

MIT，见 [LICENSE](LICENSE)。
