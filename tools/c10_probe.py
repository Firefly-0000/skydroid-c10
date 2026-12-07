"""云卓 C10 云台控制探针

协议（从官方 RCSDK v1.6.5 逆向）：
    #TPUG<长度hex>w<命令><负载hex><校验hex>
    校验 = 所有 ASCII 字节求和 & 0xFF，大写 hex，无换行结尾

用法：
    python c10_probe.py --port COM17 --cmd MID
    python c10_probe.py --port COM17 --cmd GOTO_YAW --value 30
    python c10_probe.py --port COM17 --cmd RAW --raw "#TPUG2wPTZ05"
    python c10_probe.py --port COM17 --cmd MID --capture   # 前后各录 3 秒对比
"""
import argparse
import os
import subprocess
import sys
import time

FFMPEG = os.environ.get("FFMPEG") or r"H:\AITTS\ffmpeg\bin\ffmpeg.exe"
VIDEO_BAUD = 463768          # STM32 桥的输出
CMD_BAUDS = [2000000, 115200, 921600]   # 依次尝试的控制波特率


def checksum(s: str) -> str:
    return "%02X" % (sum(s.encode("ascii")) & 0xFF)


def frame(payload: str) -> bytes:
    return (payload + checksum(payload)).encode("ascii")


def hx8(v: int) -> str:
    return "%02X" % (v & 0xFF)


def hx16(v: int) -> str:
    return "%04X" % (v & 0xFFFF)


def build(name: str, value: float = 0.0, value2: float = 0.0) -> str:
    name = name.upper()
    if name == "MID":
        return "#TPUG2wPTZ05"
    if name in ("TOP", "DOWN", "LEFT", "RIGHT"):
        return "#TPUG2wPTZ0%d" % {"TOP": 1, "DOWN": 2, "LEFT": 3, "RIGHT": 4}[name]
    if name == "SPEED_YAW":
        v = max(-127, min(127, int(round(value * 10))))
        return "#TPUG2wGSY" + hx8(v)
    if name == "SPEED_PITCH":
        v = max(-127, min(127, int(round(value * 10))))
        return "#TPUG2wGSP" + hx8(v)
    if name == "SPEED_BOTH":
        a = max(-127, min(127, int(round(value * 10))))
        b = max(-127, min(127, int(round(value2 * 10))))
        return "#TPUG4wGSM" + hx8(a) + hx8(b)
    if name == "GOTO_YAW":
        v = max(-9000, min(9000, int(round(value * 100))))
        return "#TPUG6wGAY" + hx16(v) + "10"
    if name == "GOTO_PITCH":
        v = max(-9000, min(9000, int(round(value * 100))))
        return "#TPUG6wGAP" + hx16(v) + "10"
    if name == "GOTO_BOTH":
        a = max(-9000, min(9000, int(round(value * 100))))
        b = max(-9000, min(9000, int(round(value2 * 100))))
        return "#TPUGCwGAM" + hx16(a) + "10" + hx16(b) + "10"
    if name == "PHOTO":
        return "#TPUD2wCAP01"
    if name == "REC_START":
        return "#TPUD2wREC01"
    if name == "REC_STOP":
        return "#TPUD2wREC00"
    if name == "VERSION":
        return "#TPUD2rVER00"
    raise SystemExit("未知命令: " + name)


def send(port, cmd, baud):
    import serial
    s = serial.Serial(port, baud, timeout=0.2, write_timeout=2)
    try:
        s.reset_input_buffer()
        time.sleep(0.15)
        s.write(cmd)
        s.flush()
        time.sleep(0.3)
    finally:
        s.close()


def capture_video(port, seconds, out):
    import serial
    s = serial.Serial(port, VIDEO_BAUD, timeout=0.05)
    try:
        s.reset_input_buffer()
        t0 = time.time()
        with open(out, "wb") as f:
            while time.time() - t0 < seconds:
                c = s.read(8192)
                if c:
                    f.write(c)
        return os.path.getsize(out)
    finally:
        s.close()


def extract_frame(h264, png):
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "h264", "-i", h264, "-vframes", "1", png],
                   capture_output=True)


def frame_diff(a, b):
    from PIL import Image
    import numpy as np
    ia = np.asarray(Image.open(a).convert("L"), dtype=np.int16)
    ib = np.asarray(Image.open(b).convert("L"), dtype=np.int16)
    if ia.shape != ib.shape:
        return -1.0
    return float(np.abs(ia - ib).mean())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--cmd", required=True)
    ap.add_argument("--value", type=float, default=0.0)
    ap.add_argument("--value2", type=float, default=0.0)
    ap.add_argument("--raw", default=None)
    ap.add_argument("--baud", type=int, default=None, help="控制波特率；不给就依次试")
    ap.add_argument("--capture", action="store_true", help="命令前后各录 3 秒并对比")
    ap.add_argument("--outdir", default=".")
    a = ap.parse_args()

    payload = a.raw if a.raw else build(a.cmd, a.value, a.value2)
    data = frame(payload)
    print("AT 帧: %s  (%s)" % (data.decode("ascii"), data.hex(" ")))

    if a.capture:
        before = os.path.join(a.outdir, "_before.h264")
        after = os.path.join(a.outdir, "_after.h264")
        n = capture_video(a.port, 3.0, before)
        print("命令前录像 %d 字节" % n)

    bauds = [a.baud] if a.baud else CMD_BAUDS
    for b in bauds:
        try:
            send(a.port, data, b)
            print("已发送 @ %d 波特率" % b)
        except Exception as e:
            print("发送失败 @ %d: %s" % (b, e))
        time.sleep(0.4)

    if a.capture:
        time.sleep(0.5)
        n = capture_video(a.port, 3.0, after)
        print("命令后录像 %d 字节" % n)
        pa = os.path.join(a.outdir, "_before.png")
        pb = os.path.join(a.outdir, "_after.png")
        extract_frame(before, pa)
        extract_frame(after, pb)
        if os.path.exists(pa) and os.path.exists(pb):
            d = frame_diff(pa, pb)
            print("前后画面平均差: %.2f (灰度 0-255)；> 3 说明云台动了" % d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
