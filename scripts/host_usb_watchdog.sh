#!/bin/bash
# 在 Mac 宿主机上运行：监视虚拟机里的 can0，USB 转 CAN 掉线时自动挂回。
#
# 用法：
#   VM_UUID=<VirtualBox 虚拟机 UUID> ./scripts/host_usb_watchdog.sh
#
# 依赖：VirtualBox（VBoxManage）、免密 ssh 到虚拟机、python3（解析 UUID）。
# 只解决「USB 适配器从虚拟机掉线」；手固件静默仍需断电钩子（见 README）。

set -u

VM_UUID="${VM_UUID:-}"
VBM="${VBM:-/Applications/VirtualBox.app/Contents/MacOS/VBoxManage}"
SSH_TARGET="${SSH_TARGET:-l6-vm}"
SETUP_CMD="${SETUP_CMD:-sudo -n ~/l6/setup-can.sh}"
INTERVAL="${INTERVAL:-10}"

if [ -z "$VM_UUID" ]; then
  echo "请设置 VM_UUID（VirtualBox 虚拟机 UUID）" >&2
  exit 1
fi

find_pcan_uuid() {
  "$VBM" list usbhost 2>/dev/null | python3 -c '
import sys
for block in sys.stdin.read().split("\n\n"):
    if "0x0c72" in block:
        for line in block.splitlines():
            if line.startswith("UUID:"):
                print(line.split()[1])
                raise SystemExit
'
}

echo "watchdog: 每 ${INTERVAL}s 检查 $SSH_TARGET 的 can0"
while true; do
  if ! ssh -o BatchMode=yes -o ConnectTimeout=5 "$SSH_TARGET" \
      'ip -br link show can0 >/dev/null 2>&1'; then
    echo "$(date '+%F %T') can0 不可用，尝试重新挂载 USB 转 CAN"
    uuid="$(find_pcan_uuid)"
    if [ -n "$uuid" ]; then
      "$VBM" controlvm "$VM_UUID" usbattach "$uuid" >/dev/null 2>&1 || true
      sleep 3
      ssh -o BatchMode=yes -o ConnectTimeout=5 "$SSH_TARGET" "$SETUP_CMD" >/dev/null 2>&1 || true
    else
      echo "$(date '+%F %T') 宿主机上看不到 0x0c72 设备，等待重新插拔"
    fi
  fi
  sleep "$INTERVAL"
done
