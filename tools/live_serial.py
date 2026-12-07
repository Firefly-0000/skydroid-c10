"""云台摄像头 串口直连实时预览（PL2303/CH340 → PC）

这条路径比 SWD 快一个数量级：USB 串口 2 Mbaud ≈ 200 kB/s，云台码率 18–42 kB/s，
**带宽足够，可以连续流式解码**，不再有环形缓冲被覆盖导致的竖向拖影。

数据通路（为什么这么绕）：
  Windows 上 Python 往 ffmpeg 的 stdin 灌数据会死锁（实测挂起 2 分钟），
  UDP 输入丢包（实测 0 帧）。所以用 **TCP**：ffmpeg 监听 tcp://127.0.0.1:PORT，
  本程序连上去灌字节，再从 stdout 收 rawvideo 帧。实测连续解码 15 fps 正常。

用法：
  python live_serial.py --port COM13 --baud 2000000     图形界面
  python live_serial.py --port COM13 --selftest 10      无界面自检
  python live_serial.py --replay probe/live_xxx.h264    用录像回放验证解码链路
"""
import argparse
import datetime
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

def _find_ffmpeg():
    """按 环境变量 → PATH → 本机已知位置 的顺序找 ffmpeg（Windows / Linux 通用）"""
    import os
    import shutil
    cands = [os.environ.get("FFMPEG"), shutil.which("ffmpeg")]
    if os.name == "nt":
        cands.append(r"H:\AITTS\ffmpeg\bin\ffmpeg.exe")
    else:
        cands += ["/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    raise SystemExit("找不到 ffmpeg，请先安装或用 FFMPEG 环境变量指定路径")


FFMPEG = _find_ffmpeg()
OUTDIR = os.environ.get("C10_OUTDIR") or os.path.join(
    tempfile.gettempdir(), "c10-gimbal")
PORT = 9982

W, H = 640, 360
FRAME_BYTES = W * H * 3
SPS_PATTERNS = (b"\x00\x00\x00\x01\x27", b"\x00\x00\x01\x27",
                b"\x00\x00\x00\x01\x67", b"\x00\x00\x01\x67")



def _tlog(msg):
    r"""临时启动计时（写 %TEMP%\c10start.log）"""
    try:
        import datetime, tempfile
        p = os.path.join(tempfile.gettempdir(), "c10start.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s  [ls] %s\n" % (datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], msg))
    except Exception:
        pass
class SerialPipeline:
    def __init__(self, port=None, baud=500000, replay=None, on_error=None):
        self.port = port or os.environ.get("C10_PORT") or ("COM17" if os.name == "nt" else "/dev/ttyUSB0")
        self.baud = baud
        self.replay = replay
        self.on_error = on_error or (lambda m: None)
        self.lock = threading.Lock()
        self.frame = None
        self.frame_seq = 0
        self.frames = 0
        self.rx_bytes = 0
        self.rx_rate = 0.0
        self.dec_fps = 0.0
        self.bad = 0
        self.running = False
        self.ser = None
        self.ff = None
        self.sock = None
        self.aligned = False
        self.paused = False              # True 时不往解码器喂数据（发命令期间）
        self._ff_lock = threading.Lock()
        self.rec_fh = None
        self.rec_path = None
        self.q = bytearray()
        self.q_off = 0
        self.q_lock = threading.Lock()

    # ---- ffmpeg 监听 TCP ----
    def _start_ffmpeg(self):
        args = [FFMPEG, "-hide_banner", "-loglevel", "error",
                "-framerate", "15",
                "-fflags", "nobuffer+discardcorrupt", "-flags", "low_delay",
                "-probesize", "50000", "-analyzeduration", "0",
                "-f", "h264", "-i", "tcp://127.0.0.1:%d?listen=1" % PORT,
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        # Windows 下打包成 windowed exe 时，子进程默认会弹一个黑色控制台窗口，
        # 盖住界面还抢焦点 —— 必须显式 CREATE_NO_WINDOW。
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000          # CREATE_NO_WINDOW
        self.ff = subprocess.Popen(args, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL,
                                   bufsize=0, **kw)
        self.aligned = False
        s = None
        for _ in range(60):
            try:
                s = socket.create_connection(("127.0.0.1", PORT), timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        if s is None:
            raise RuntimeError("连不上 ffmpeg 监听口")
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(8)
        self.sock = s
        threading.Thread(target=self._frame_loop, args=(self.ff,), daemon=True).start()

    def start(self):
        self.running = True
        try:
            self._start_ffmpeg()
        except Exception as e:
            self.on_error("启动 ffmpeg 失败: %s" % e)
            self.running = False
            return False
        if self.replay:
            threading.Thread(target=self._replay_loop, daemon=True).start()
        else:
            try:
                import serial
                self.ser = serial.Serial(self.port, self.baud, timeout=0.05)
                self.ser.reset_input_buffer()
                _tlog('串口已开')
            except Exception as e:
                self.on_error("打开 %s 失败: %s" % (self.port, e))
                self.running = False
                return False
            threading.Thread(target=self._serial_loop, daemon=True).start()
        threading.Thread(target=self._send_loop, daemon=True).start()
        threading.Thread(target=self._stat_loop, daemon=True).start()
        return True

    # ---- 串口读 ----
    def _push(self, chunk):
        self.rx_bytes += len(chunk)
        if self.rec_fh:
            try:
                self.rec_fh.write(chunk)
                self.rec_fh.flush()
            except Exception:
                pass
        with self.q_lock:
            self.q += chunk

    def _serial_loop(self):
        while self.running:
            try:
                n = self.ser.in_waiting
                chunk = self.ser.read(n if n else 1)
            except Exception as e:
                self.on_error("串口读失败: %s" % e)
                self.running = False
                break
            if chunk:
                self._push(chunk)
            else:
                time.sleep(0.002)

    def _replay_loop(self):
        data = open(self.replay, "rb").read()
        i = 0
        t0 = time.time()
        while self.running:
            # 按 30 kB/s 模拟真实码率
            target = int((time.time() - t0) * 30000)
            if target > len(data) * 4:
                t0 = time.time()
                target = 0
            if i < min(target, len(data)):
                self._push(data[i:min(target, len(data))])
                i = min(target, len(data))
            else:
                time.sleep(0.01)
                if i >= len(data) and time.time() - t0 > len(data) / 30000 + 1:
                    self.on_error("回放结束")
                    break

    # ---- 队列 → ffmpeg ----
    def _send_loop(self):
        while self.running:
            with self.q_lock:
                avail = len(self.q) - self.q_off
                if avail <= 0:
                    chunk = b""
                    self.q = bytearray()
                    self.q_off = 0
                else:
                    n = min(16384, avail)
                    chunk = bytes(self.q[self.q_off:self.q_off + n])
                    self.q_off += n
                    if self.q_off > 65536:
                        del self.q[:self.q_off]
                        self.q_off = 0
            if not chunk:
                time.sleep(0.005)
                continue
            if not self.aligned:
                idx = -1
                for pat in SPS_PATTERNS:
                    i = chunk.find(pat)
                    if i >= 0:
                        idx = i if idx < 0 else min(idx, i)
                if idx < 0:
                    continue
                chunk = chunk[idx:]
                self.aligned = True
            if self.paused:
                continue
            s = self.sock
            if s is None:
                continue
            try:
                s.sendall(chunk)
            except Exception:
                try:
                    self._restart_ffmpeg()
                except Exception:
                    self.running = False
                    break

    def soft_resync(self):
        """轻量恢复：只清积压 + 重新等 SPS，不重启 ffmpeg。

        发命令期间若已 paused（没喂垃圾给解码器），松手后 ffmpeg 只是
        在等数据，清掉旧字节、从下一个 SPS 开始喂即可，比重启快得多
        （重启 ffmpeg 要 3-4 秒才重新出帧）。
        """
        with self.q_lock:
            self.q = bytearray()
            self.q_off = 0
        self.aligned = False

    def resync(self):
        """清空积压字节并重启 ffmpeg 解码器。

        串口波特率被临时改动过（发控制命令）之后必须调用，否则积压的
        错误波特率字节会把解码器带偏，表现为画面卡死 / 0 fps。
        """
        with self.q_lock:
            self.q = bytearray()
            self.q_off = 0
        self.aligned = False
        try:
            if self.ff:
                self.ff.kill()
            self._start_ffmpeg()
        except Exception as e:
            self.on_error("解码器重启失败: %s" % e)
    # ---- ffmpeg 输出 → 帧（bufsize=0，read 会返回部分数据，必须攒满）----
    def _frame_loop(self, ff):
        buf = bytearray()
        while self.running and self.ff is ff:
            try:
                chunk = ff.stdout.read(65536)
            except Exception:
                break
            if self.ff is not ff:
                break
            if not chunk:
                time.sleep(0.01)
                continue
            buf += chunk
            if len(buf) < FRAME_BYTES:
                continue
            n_full = len(buf) // FRAME_BYTES
            self.frames += n_full
            with self.lock:
                self.frame = bytes(buf[n_full * FRAME_BYTES - FRAME_BYTES:
                                       n_full * FRAME_BYTES])
                self.frame_seq += n_full
            buf = bytearray(buf[n_full * FRAME_BYTES:])

    def _stat_loop(self):
        prev = (0, time.time(), 0)
        while self.running:
            time.sleep(1.0)
            now = time.time()
            f = self.frames
            dt = now - prev[1]
            if dt > 0:
                self.rx_rate = (self.rx_bytes - prev[0]) / 1024.0 / dt
                self.dec_fps = (f - prev[2]) / dt
            prev = (self.rx_bytes, now, f)

    # ---- 录像 ----
    def start_record(self):
        os.makedirs(OUTDIR, exist_ok=True)
        name = "ser_%s.h264" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.rec_path = os.path.join(OUTDIR, name)
        self.rec_fh = open(self.rec_path, "wb")
        return self.rec_path

    def stop_record(self):
        p = self.rec_path
        if self.rec_fh:
            try:
                self.rec_fh.close()
            except Exception:
                pass
        self.rec_fh = None
        self.rec_path = None
        return p

    def stop(self):
        self.running = False
        self.stop_record()
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        if self.ff:
            try:
                self.ff.kill()
            except Exception:
                pass


def selftest(seconds, port, baud, replay):
    p = SerialPipeline(port=port, baud=baud, replay=replay,
                       on_error=lambda m: print("[错误] " + m))
    if not p.start():
        return 1
    t0 = time.time()
    while time.time() - t0 < seconds:
        time.sleep(0.5)
        print("  %.1fs  收 %.1f kB (%.1f kB/s)  已解码 %d 帧  %.1f fps"
              % (time.time() - t0, p.rx_bytes / 1024, p.rx_rate, p.frames, p.dec_fps))
    p.stop()
    print("自检结束：%.1f kB，解码 %d 帧，平均 %.1f fps"
          % (p.rx_bytes / 1024, p.frames, p.frames / seconds))
    return 0 if p.frames > 0 else 2


def run_gui(port, baud):
    import tkinter as tk
    from PIL import Image, ImageTk

    root = tk.Tk()
    root.title("云台摄像头 实时预览（串口直连）")
    root.configure(bg="#101010")
    root.geometry("%dx%d" % (W + 16, H + 88))
    root.minsize(480, 340)

    canvas = tk.Canvas(root, width=W, height=H, bg="#000000", highlightthickness=0)
    canvas.pack(pady=(8, 4))
    bar = tk.Frame(root, bg="#101010")
    bar.pack(fill="x", padx=8)
    status = tk.Label(bar, text="正在连接 %s…" % port, fg="#cccccc", bg="#101010",
                      anchor="w", font=("Consolas", 10))
    status.pack(side="left")

    msgs = {"err": "", "rec": None}

    def set_status(txt, color="#cccccc"):
        status.config(text=txt, fg=color)

    p = SerialPipeline(port=port, baud=baud, on_error=lambda m: msgs.update(err=m))

    def on_record():
        if msgs["rec"]:
            path = p.stop_record()
            msgs["rec"] = None
            btn_rec.config(text="● 录像")
            if path and os.path.exists(path) and os.path.getsize(path) > 0:
                mp4 = path[:-5] + ".mp4"
                subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "h264",
                                  "-framerate", "15", "-i", path, "-c", "copy",
                                  "-fps_mode", "passthrough", mp4],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                set_status("已保存 %s（正在转 mp4）" % os.path.basename(path), "#7fd07f")
            else:
                set_status("录像为空", "#d0a060")
        else:
            msgs["rec"] = p.start_record()
            btn_rec.config(text="■ 停止")
            set_status("录像中 → %s" % os.path.basename(msgs["rec"]), "#d08080")

    def on_snap():
        with p.lock:
            f = p.frame
        if not f:
            set_status("还没有画面", "#d0a060")
            return
        os.makedirs(OUTDIR, exist_ok=True)
        name = "snap_%s.png" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(OUTDIR, name)
        Image.frombytes("RGB", (W, H), f).save(path)
        set_status("截图已存 %s" % path, "#7fd07f")

    btn_rec = tk.Button(bar, text="● 录像", command=on_record, width=9,
                        bg="#303030", fg="#e0e0e0", relief="flat",
                        activebackground="#404040", activeforeground="#ffffff")
    btn_rec.pack(side="right", padx=(6, 0))
    btn_snap = tk.Button(bar, text="截图", command=on_snap, width=7,
                         bg="#303030", fg="#e0e0e0", relief="flat",
                         activebackground="#404040", activeforeground="#ffffff")
    btn_snap.pack(side="right")

    ok = p.start()
    if not ok:
        set_status(msgs["err"] or "启动失败", "#d06060")

    holder = {"img": None, "seq": -1}
    holder["img"] = ImageTk.PhotoImage(Image.new("RGB", (W, H), (0, 0, 0)))
    canvas.create_image(W // 2, H // 2, image=holder["img"], tags="v")

    def tick():
        if msgs["err"]:
            set_status(msgs["err"], "#d06060")
            msgs["err"] = ""
        with p.lock:
            f = p.frame
            seq = p.frame_seq
        if f is not None and seq != holder["seq"]:
            cw, ch = canvas.winfo_width(), canvas.winfo_height()
            im = Image.frombytes("RGB", (W, H), f)
            if cw > 4 and ch > 4 and (cw, ch) != (W, H):
                im = im.resize((cw, ch), Image.BILINEAR)
            holder["img"] = ImageTk.PhotoImage(im)
            canvas.delete("v")
            canvas.create_image(cw // 2, ch // 2, image=holder["img"], tags="v")
            holder["seq"] = seq
        if p.frames == 0:
            set_status("等待首帧…  已收 %.1f kB" % (p.rx_bytes / 1024), "#d0a060")
        else:
            set_status("640×360   %.1f fps   %.1f kB/s   已显示 %d 帧"
                       % (p.dec_fps, p.rx_rate, p.frames), "#7fd07f")
        root.after(16, tick)

    def on_close():
        p.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    tick()
    root.mainloop()
    return 0


CANDIDATE_BAUDS = (500000, 463768, 2000000)


def find_video_port(bauds=CANDIDATE_BAUDS, seconds=4.0):
    """自动找一个能读到 H.264 视频流的串口 + 波特率：返回 (port, baud, 判据表)"""
    import serial
    import serial.tools.list_ports as lp
    report = {}
    best = (None, None, 0)
    for p in lp.comports():
        if p.device.startswith("COM1") and p.device == "COM1":
            continue                       # 主板自带串口，跳过
        for baud in bauds:
            try:
                s = serial.Serial(p.device, baud, timeout=0.02)
                s.reset_input_buffer()
            except Exception as e:
                report["%s@%d" % (p.device, baud)] = "打不开: %s" % e
                continue
            buf = bytearray()
            t0 = time.time()
            while time.time() - t0 < seconds:
                n = s.in_waiting
                buf += s.read(n if n else 1)
            s.close()
            score, detail = _score(buf, seconds)
            report["%s@%d" % (p.device, baud)] = detail
            if score > best[2] and score > 0:
                best = (p.device, baud, score)
    return best[0], best[1], report


def _score(buf, seconds):
    sps = pps = slices = 0
    i = 0
    while True:
        j = buf.find(b"\x00\x00\x01", i)
        if j < 0 or j + 3 >= len(buf):
            break
        t = buf[j + 3] & 0x1F
        if t == 7:
            sps += 1
        elif t == 8:
            pps += 1
        elif t in (1, 5):
            slices += 1
        i = j + 3
    score = sps * 100 + pps * 50 + slices
    return score, "%.1f kB/s SPS=%d PPS=%d 切片=%d" % (
        len(buf) / 1024.0 / seconds, sps, pps, slices)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None, help="串口号；不给就自动找")
    ap.add_argument("--baud", type=int, default=None,
                    help="缺省自动试 %s（STM32 桥接后是 463768）" % (CANDIDATE_BAUDS,))
    ap.add_argument("--selftest", type=float, default=0)
    ap.add_argument("--replay", default=None)
    ap.add_argument("--scan", action="store_true", help="只扫端口，不进界面")
    a = ap.parse_args()

    port, baud = a.port, a.baud
    if a.scan or port is None or baud is None:
        bauds = (baud,) if baud else CANDIDATE_BAUDS
        port, baud, report = find_video_port(bauds)
        for k, v in report.items():
            print("  %-14s %s" % (k, v))
        if port is None:
            print("没找到能读视频的串口（试过 %s）" % (bauds,))
            return 3
        print("选用: %s @ %d" % (port, baud))
        if a.scan:
            return 0

    if a.selftest > 0:
        return selftest(a.selftest, port, baud, a.replay)
    return run_gui(port, baud)


if __name__ == "__main__":
    raise SystemExit(main())
