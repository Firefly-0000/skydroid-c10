#!/usr/bin/env python3
"""云卓双轴云台相机 —— 命令行控制工具（Windows / Linux 通用，无需 GUI、无需 ffmpeg）

只依赖 pyserial，适合机载 Linux（树莓派 / RK3588 / Jetson）里被程序调用或开机脚本调用。

数据通路（中继模式 relay，推荐）：
    PC ──500000──> CH340 TX ──> STM32 PA3 ──固件转发──> PA9 ──2 Mbaud──> 相机 RX
    PC 侧全程只有一个波特率，发命令不打断视频流。

直连模式 direct（相机 RX 还接在 CH340 TX 那根线上时用）：
    PC 把串口临时切到 2 Mbaud 发命令，发完切回。

用法：
    python3 gimbal.py --list-ports
    python3 gimbal.py                     # 打印命令表
    python3 gimbal.py -p /dev/ttyUSB0 mid          # 回中
    python3 gimbal.py -p COM17 up                  # 抬头
    python3 gimbal.py -p /dev/ttyUSB0 raw "AT+ANGLE -P0"
    python3 gimbal.py -p /dev/ttyUSB0 --mode direct mid    # 直连模式

需要权限（Linux）：
    sudo usermod -aG dialout $USER     # 然后重新登录
"""
import argparse
import os
import mount as mount_mod
import sys
import time

DEFAULT_BAUD = 500000          # STM32 APB1 32MHz / BRR 4，标准速率
CMD_BAUD = 2000000             # 相机控制口的真实波特率（direct 模式要用）

# 命令表：名字 -> (AT 命令, 说明)
COMMANDS = {
    "up":         ("AT+ANGLE -P180", "抬头（P180）"),
    "mid":        ("AT+ANGLE -P90", "回中（P90）"),
    "down":       ("AT+ANGLE -P0", "低头（P0）"),
    "pitch-up":   ("AT+ANGLE -X1", "俯仰向上微调（X1）"),
    "pitch-down": ("AT+ANGLE -X0", "俯仰向下微调（X0）"),
    "calibrate":  ("AT+ANGLE -C1", "云台校准"),
    "photo":      ("AT+AZ -p2", "拍照"),
    "rec-on":     ("AT+AZ -p1", "开始录像"),
    "rec-off":    ("AT+AZ -p0", "停止录像"),
    "q-640":      ("AT+VIDEO -m0 -p1 -f15 -b300 -e1 -g8", "640x360 300k"),
    "q-720-600":  ("AT+VIDEO -m0 -p2 -f15 -b600 -e1 -g8", "720p 600k"),
    "q-720-900":  ("AT+VIDEO -m0 -p2 -f15 -b900 -e1 -g8", "720p 900k"),
    "q-720-1200": ("AT+VIDEO -m0 -p2 -f15 -b1200 -e1 -g8", "720p 1200k"),
    "flip-on":    ("AT+VIDEO -x1 -y1", "画面翻转 180°"),
    "flip-off":   ("AT+VIDEO -x0 -y0", "画面恢复正常"),
}


def list_ports():
    try:
        import serial.tools.list_ports as lp
    except ImportError:
        print("请先安装 pyserial: pip install pyserial")
        return 1
    ports = list(lp.comports())
    if not ports:
        print("没有可用串口")
        return 1
    for p in ports:
        print("%-16s %-40s %s" % (p.device, p.description or "", p.hwid or ""))
    return 0


def default_port():
    if os.environ.get("C10_PORT"):
        return os.environ["C10_PORT"]
    try:
        import serial.tools.list_ports as lp
    except ImportError:
        return None
    cands = []
    for p in lp.comports():
        d = (p.description or "") + " " + (p.hwid or "")
        if any(k in d.upper() for k in ("CH340", "CH341", "1A86")):
            cands.append(p.device)
    if cands:
        return cands[0]
    if os.name == "nt":
        return None
    import glob
    usb = sorted(glob.glob("/dev/ttyUSB*"))
    return usb[0] if usb else None


def send_command(port, baud, mode, at_cmd, repeat=1, gap=0.25, verbose=True, mount="front"):
    at_cmd = mount_mod.map_command(at_cmd, mount)   # 安装方位映射（只动 AT+ANGLE）
    """发一条 AT 命令，返回 True/False。可在别的程序里直接 import 调用。"""
    import serial
    data = (at_cmd.rstrip("\r\n") + "\r\n").encode("ascii")
    try:
        ser = serial.Serial(port, baud, timeout=0.2, write_timeout=2)
    except Exception as e:
        print("打不开串口 %s: %s" % (port, e))
        if os.name != "nt":
            print("  提示：当前用户是否在 dialout 组？sudo usermod -aG dialout $USER")
        return False
    try:
        time.sleep(0.15)
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        for _ in range(max(1, repeat)):
            if mode == "direct" and baud != CMD_BAUD:
                ser.baudrate = CMD_BAUD
                time.sleep(0.12)
                try:
                    ser.reset_input_buffer()
                except Exception:
                    pass
            ser.write(data)
            ser.flush()
            if mode == "direct" and baud != CMD_BAUD:
                time.sleep(0.12)
                ser.baudrate = baud
            if verbose:
                print("→ %s" % data.decode("ascii").strip())
            time.sleep(gap)
    finally:
        ser.close()
    return True


def main():
    ap = argparse.ArgumentParser(
        description="云卓双轴云台相机 命令行控制",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="命令：\n  " + "\n  ".join(
            "%-12s %s" % (k, v[1]) for k, v in COMMANDS.items()))
    ap.add_argument("-p", "--port", default=None, help="串口，如 /dev/ttyUSB0 或 COM17")
    ap.add_argument("-b", "--baud", type=int, default=int(os.environ.get("C10_BAUD", DEFAULT_BAUD)),
                    help="数据链路波特率（默认 %d；旧固件用 463768）" % DEFAULT_BAUD)
    ap.add_argument("-m", "--mode", choices=("relay", "direct"), default=os.environ.get("C10_MODE", "relay"),
                    help="relay=STM32 转发（推荐）；direct=PC 切波特率直驱")
    ap.add_argument("--mount", default=os.environ.get("C10_MOUNT", "front"),
                    help="安装方位 front/back/up/down（也可写 向前/向后/向上/向下）")
    ap.add_argument("--repeat", type=int, default=1, help="重复发送次数")
    ap.add_argument("--list-ports", action="store_true", help="列出串口")
    ap.add_argument("cmd", nargs="?", help="命令名（见下表）或 raw")
    ap.add_argument("arg", nargs="?", help="raw 时要发的原始 AT 字符串")
    a = ap.parse_args()

    if a.list_ports:
        return list_ports()

    if not a.cmd:
        print("可用命令：")
        for k, v in COMMANDS.items():
            print("  %-12s %-12s %s" % (k, v[0], v[1]))
        print("\n示例： python3 gimbal.py -p /dev/ttyUSB0 mid")
        return 0

    if a.cmd == "raw":
        if not a.arg:
            print("raw 需要跟上 AT 字符串，例如：raw \"AT+ANGLE -P0\"")
            return 2
        at_cmd = a.arg
    elif a.cmd in COMMANDS:
        at_cmd = COMMANDS[a.cmd][0]
    else:
        print("未知命令：%s（用 --help 看列表）" % a.cmd)
        return 2

    port = a.port or default_port()
    if not port:
        print("找不到串口，请用 -p 指定（--list-ports 查看）")
        return 2

    ok = send_command(port, a.baud, a.mode, at_cmd, repeat=a.repeat, mount=a.mount)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
