"""扫波特率：通过 CH340 直接给相机发 AT 命令，看云台会不会动。

前提（已验证）：
  - CH340 TX 与 STM32 PA3 电气相连
  - CH340 TX 同时也接着相机 RX（用户确认 PA3 是 C10 的 RX 线）
  - RCSDK 源码证实：裸字节直发、8N1、无封装

所以唯一可能不匹配的就是波特率。本脚本逐个试，每档发完就看画面动没动。

用法： python sweep_baud.py [--port COM17]
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import time

FFMPEG = os.environ.get("FFMPEG") or r"H:\AITTS\ffmpeg\bin\ffmpeg.exe"
VIDEO_BAUD = 463768
THUMB = (48, 27)
MOVE_CORR = 0.85

BAUDS = [9600, 19200, 38400, 57600, 115200, 230400, 460800,
         921600, 1000000, 1500000, 2000000]

# 每档发这些命令（向下 → 向上，任一成功都会造成大画面变化）
CMDS = [b"AT+ANGLE -P0\r\n", b"AT+ANGLE -P180\r\n"]


def capture(ser, seconds, path):
    t0 = time.time()
    with open(path, "wb") as f:
        while time.time() - t0 < seconds:
            c = ser.read(8192)
            if c:
                f.write(c)


def _vec(path):
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(path).convert("L").resize(THUMB, Image.BOX), dtype=np.float32).ravel()
    return a - a.mean()


def corr(a, b):
    d = float((a @ a) ** 0.5 * (b @ b) ** 0.5)
    return float(a @ b / d) if d > 1e-6 else 0.0


def consensus(h264, workdir):
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir, exist_ok=True)
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "h264", "-i", h264, "-vf", "select=not(mod(n\\,5))",
                    os.path.join(workdir, "f%03d.png")], capture_output=True)
    files = sorted(glob.glob(os.path.join(workdir, "f*.png")))[-14:]
    if not files:
        return None, 0.0
    if len(files) == 1:
        return files[0], 1.0
    try:
        vs = [_vec(p) for p in files]
    except Exception:
        return None, 0.0
    best, bs = None, -9
    for i, vi in enumerate(vs):
        s = sum(corr(vi, vj) for j, vj in enumerate(vs) if j != i) / (len(vs) - 1)
        if s > bs:
            best, bs = files[i], s
    return best, bs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM17")
    a = ap.parse_args()
    import serial

    out = "sweep_out"
    os.makedirs(out, exist_ok=True)

    # 基线
    ser = serial.Serial(a.port, VIDEO_BAUD, timeout=0.05)
    ser.reset_input_buffer()
    time.sleep(0.6)
    capture(ser, 4.0, os.path.join(out, "base.h264"))
    p, q = consensus(os.path.join(out, "base.h264"), os.path.join(out, "_base"))
    if p is None:
        print("视频基线失败，先修视频")
        return 3
    base = _vec(p)
    print("基线 OK（质量 %.2f）\n" % q)
    print("%-8s %8s %10s  %s" % ("波特率", "发送", "相关性", "结果"))
    print("-" * 50)

    hits = []
    for baud in BAUDS:
        sent = 0
        try:
            # 同一个句柄上热改波特率（Windows 不允许重复打开同一 COM 口）
            ser.baudrate = baud
            time.sleep(0.08)
            try:
                ser.reset_input_buffer()
            except Exception:
                pass
            for cmd in CMDS:
                for _ in range(3):
                    try:
                        ser.write(cmd)
                        ser.flush()
                        sent += len(cmd)
                    except Exception:
                        pass
                    time.sleep(0.10)
            time.sleep(0.05)
            ser.baudrate = VIDEO_BAUD       # 切回视频波特率
            time.sleep(0.05)
        except Exception as e:
            print("%-8d 改波特率失败: %s" % (baud, e))
            try:
                ser.baudrate = VIDEO_BAUD
            except Exception:
                pass
            continue
        time.sleep(1.5)
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        h264 = os.path.join(out, "b%d.h264" % baud)
        capture(ser, 3.5, h264)
        png, q = consensus(h264, os.path.join(out, "_b%d" % baud))
        if png is None:
            print("%-8d %8d      取帧失败" % (baud, sent))
            continue
        c = corr(base, _vec(png))
        moved = c < MOVE_CORR
        if moved:
            hits.append(baud)
            shutil.copy(png, os.path.join(out, "baud%d.png" % baud))
        print("%-8d %8d %10.4f  %s" % (baud, sent, c, "动了 ✔✔✔" if moved else "没动"))

    # 收尾：不管成没成，都按中位恢复一次
    try:
        ser.baudrate = hits[0] if hits else 115200
        time.sleep(0.08)
        ser.write(b"AT+ANGLE -P90\r\n" * 3)
        ser.flush()
        time.sleep(0.3)
        ser.baudrate = VIDEO_BAUD
    except Exception:
        pass
    ser.close()

    print("\n" + "=" * 50)
    if hits:
        print("命中波特率：%s" % "、".join(str(b) for b in hits))
        return 0
    print("全部没动。波特率不是原因 → 怀疑：")
    print("  1. 相机 RX 其实没接在 CH340 TX 节点上（量通断）")
    print("  2. 需要反相信号（SBUS 电平）")
    print("  3. 相机只认云卓接收机的专有链路")
    return 1


if __name__ == "__main__":
    sys.exit(main())
