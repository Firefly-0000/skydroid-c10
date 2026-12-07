#!/bin/sh
# C10 云台相机 —— Linux 预览 + 控制启动脚本
# 用法： ./run_preview.sh [串口] [波特率]
#   例： ./run_preview.sh /dev/ttyUSB0
#        ./run_preview.sh /dev/ttyUSB0 463768    # 旧固件（463768）
set -e
PORT="${1:-${C10_PORT:-/dev/ttyUSB0}}"
BAUD="${2:-${C10_BAUD:-500000}}"
[ $# -ge 1 ] && shift
[ $# -ge 1 ] && shift
HERE="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$HERE/../tools/c10_control.py" -p "$PORT" -b "$BAUD" -m relay "$@"