"""干净的串口抓包模块。

旧抓包（循环里直接写文件）会丢约 20% 字节：文件 I/O 卡住读取循环 →
CH340 驱动缓冲溢出 → H.264 整段解码成块状伪影，进而让画面比对全部失真。

本模块做法：
  - 打开时把驱动接收缓冲放到 1 MB（pyserial set_buffer_size）
  - 独立读取线程，只往 bytearray 里追加，不做任何 I/O
  - 抓完后一次性写盘
"""
import glob
import os
import subprocess
import threading
import time

FFMPEG = os.environ.get("FFMPEG") or r"H:\AITTS\ffmpeg\bin\ffmpeg.exe"


def open_port(port, baud):
    import serial
    ser = serial.Serial(port, baud, timeout=0.01)
    try:
        ser.set_buffer_size(rx_size=1 << 20, tx_size=65536)
    except Exception:
        pass
    return ser


def capture(ser, seconds, path=None):
    """从已打开的串口读 seconds 秒，返回 bytes；给了 path 就写盘。"""
    data = bytearray()
    stop = [False]

    def reader():
        while not stop[0]:
            n = ser.in_waiting
            if n:
                data.extend(ser.read(n))
            else:
                time.sleep(0)

    t = threading.Thread(target=reader)
    t.start()
    time.sleep(seconds)
    stop[0] = True
    t.join()
    if path:
        with open(path, "wb") as f:
            f.write(data)
    return bytes(data)


def set_baud(ser, baud):
    ser.baudrate = baud
    time.sleep(0.08)
    try:
        ser.reset_input_buffer()
    except Exception:
        pass


def send_and_restore(ser, cmd, video_baud, cmd_baud=2000000, times=3, gap=0.25):
    set_baud(ser, cmd_baud)
    for _ in range(times):
        ser.write(cmd)
        ser.flush()
        time.sleep(gap)
    time.sleep(0.08)
    set_baud(ser, video_baud)
    time.sleep(1.8)


def extract_frames(h264, workdir, step=4):
    if os.path.isdir(workdir):
        for p in glob.glob(os.path.join(workdir, "*.png")):
            os.remove(p)
    os.makedirs(workdir, exist_ok=True)
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "h264", "-i", h264,
                    "-vf", "select=not(mod(n\\,%d))" % step,
                    os.path.join(workdir, "f%03d.png")], capture_output=True)
    return sorted(glob.glob(os.path.join(workdir, "f*.png")))


def sharpness(png):
    import numpy as np
    from PIL import Image
    from numpy.lib.stride_tricks import sliding_window_view
    a = np.asarray(Image.open(png).convert("L"), dtype=np.float32)
    k = np.array([[0, 1, 0], [1, -4, 1], [0, 1, 0]], dtype=np.float32)
    w = sliding_window_view(a, (3, 3))
    return float(((w * k).sum(axis=(-1, -2))).var())


def best_frame(h264, workdir, min_sharp=2000.0):
    """抽帧后按清晰度选最好的一张。干净帧 ≈2500+，坏帧 600–1900。"""
    frames = extract_frames(h264, workdir)
    if not frames:
        return None, 0.0
    best, bs = None, -1.0
    for p in frames:
        try:
            s = sharpness(p)
        except Exception:
            continue
        if s > bs:
            best, bs = p, s
    return best, bs


def vec(png, size=(48, 27)):
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(png).convert("L").resize(size, Image.BOX), dtype=np.float32).ravel()
    return a - a.mean()


def corr(a, b):
    d = float((a @ a) ** 0.5) * float((b @ b) ** 0.5)
    return float(a @ b / d) if d > 1e-6 else 0.0
