"""云卓/拓扑联创 双轴云台相机 —— 预览 + 控制（一条 CH340 同时收发）

数据通路（中继模式 relay，推荐）：
    PC ──500000──> CH340 TX ──> STM32 PA3 ──固件转发──> PA9 ──2 Mbaud──> 相机 RX
    相机 TX ──2 Mbaud──> PA10 ──STM32 桥──> PA2 ──500000──> CH340 RX ──> PC 预览
    → PC 侧全程一个波特率，发命令不打断视频

直连模式 direct（相机 RX 还接在 CH340 TX 那根线上时用）：
    PC 把串口从 500000 临时切到 2 Mbaud 发命令，发完切回并重启解码器（会花 1-2 秒）

控制协议（AT 文本，\\r\\n 结尾）：
    AT+ANGLE -P0 / -P90 / -P180      俯仰角
    AT+ANGLE -X1 / -X0               俯仰控制
    AT+ANGLE -C1                     云台校准
    AT+ANGLE -M0 / -M1               安装方位（M0=正装/吊装，M1=生产装法 +90；断电会丢，本程序每次启动自动下发）
    AT+AZ -p0 / -p1 / -p2            停录像 / 开录像 / 拍照
    AT+VIDEO -m0 -p1 -f15 -b300 -e1 -g8    640x360@15 300k
    AT+VIDEO -m0 -p2 -f15 -b600 -e1 -g8    720p 600k
    AT+VIDEO -m0 -p2 -f15 -b900 -e1 -g8    720p 900k
    AT+VIDEO -m0 -p2 -f15 -b1200 -e1 -g8   720p 1200k
    AT+VIDEO -x0 -y0 / -x1 -y1       画面翻转
    AT+DATE -sYYYY-MM-DD HH:MM:SS    对时
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from live_serial import SerialPipeline, FFMPEG  # noqa: E402

# 云台命令的真实波特率（相机控制口实测）= 2 Mbaud。
# relay 模式下由 STM32 负责把这个速率转出去，PC 不用管；
# direct 模式下 PC 自己要临时切到 CMD_BAUD。
CMD_BAUD = 2000000
CMD_HOLD_MS = 150

# 数据链路波特率：500000 = STM32 APB1 32MHz / BRR 4，整数分频、Windows/Linux 都原生支持
DEFAULT_BAUD = 500000
MODE = "relay"          # relay=相机 RX 接 PA9（当前接线，按住不冻结）；direct=相机 RX 在 CH340 TX

# 安装方位：0=正装/吊装，1=生产装法（俯仰 +90，实测 P0 向下 / P180 朝前），2/3 预留。
# 实测 2026-12-07：该项**断电即丢**，回到 M0；生产装法下 M0 会让云台正对支架并抽搐。
# 所以程序每次启动/打开串口后自动下发一次。
MOUNT_MODE = 1
MOUNT_AUTO_DELAY_MS = 1500     # 串口就绪后多久下发（给视频管线留点时间）
MOUNT_NAMES = {0: "正装/吊装", 1: "生产装法 +90", 2: "M2", 3: "M3"}

# 按住连发：首次延迟 HOLD_DELAY_MS 后开始，每 HOLD_REPEAT_MS 发一次，最长 HOLD_MAX_MS
HOLD_DELAY_MS = 300
HOLD_REPEAT_MS = 120
HOLD_MAX_MS = 6000


# ---- 启动耗时诊断（临时）----
_START = time.time()
def _dbg(msg):
    try:
        import datetime, tempfile
        p = os.path.join(tempfile.gettempdir(), "c10start.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s  +%.2fs  %s\n" % (datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], time.time() - _START, msg))
    except Exception:
        pass
_dbg("模块导入完成")
W, H = 640, 360

# 按钮定义：(分组, 标签, 命令, 说明)
BUTTONS = [
    ("云台", "向上 / P180", "AT+ANGLE -P180\r\n", "俯仰到 P180（向上）"),
    ("云台", "回中 / P90", "AT+ANGLE -P90\r\n", "回中（P90）"),
    ("云台", "向下 / P0", "AT+ANGLE -P0\r\n", "俯仰到 P0（向下）"),
    ("云台", "俯仰向上 X1", "AT+ANGLE -X1\r\n", "controlPitch(true) 向上"),
    ("云台", "俯仰向下 X0", "AT+ANGLE -X0\r\n", "controlPitch(false) 向下"),
    ("云台", "云台校准", "AT+ANGLE -C1\r\n", "calibrateTripod"),
    ("安装方位", "正装 / M0", "AT+ANGLE -M0\r\n", "安装方位 M0（正装/吊装）"),
    ("安装方位", "生产装法 / M1", "AT+ANGLE -M1\r\n", "安装方位 M1（+90 装法，P0 向下 / P180 朝前）"),
    ("相机", "拍照", "AT+AZ -p2\r\n", "snapshot"),
    ("相机", "开始录像", "AT+AZ -p1\r\n", "record start"),
    ("相机", "停止录像", "AT+AZ -p0\r\n", "record stop"),
    ("画质", "640x360 300k", "AT+VIDEO -m0 -p1 -f15 -b300 -e1 -g8\r\n", "默认档"),
    ("画质", "720p 600k", "AT+VIDEO -m0 -p2 -f15 -b600 -e1 -g8\r\n", ""),
    ("画质", "720p 900k", "AT+VIDEO -m0 -p2 -f15 -b900 -e1 -g8\r\n", ""),
    ("画质", "720p 1200k", "AT+VIDEO -m0 -p2 -f15 -b1200 -e1 -g8\r\n", ""),
    ("画质", "正常画面", "AT+VIDEO -x0 -y0\r\n", "不翻转"),
    ("画质", "翻转画面", "AT+VIDEO -x1 -y1\r\n", "180°翻转"),
]


class ControlApp:
    def __init__(self, port, baud):
        import tkinter as tk
        from PIL import Image, ImageTk
        self.tk = tk
        self.Image = Image
        self.ImageTk = ImageTk

        self.root = tk.Tk()
        self.root.title("云台控制 + 实时预览  %s @ %d" % (port, baud))
        self.root.configure(bg="#101010")

        left = tk.Frame(self.root, bg="#101010")
        left.pack(side="left", padx=8, pady=8)
        self.canvas = tk.Canvas(left, width=W, height=H, bg="#000000", highlightthickness=0)
        self.canvas.pack()
        self.status = tk.Label(left, text="连接中…", fg="#cccccc", bg="#101010",
                               anchor="w", font=("Consolas", 10))
        self.status.pack(fill="x", pady=(6, 0))

        right = tk.Frame(self.root, bg="#101010")
        right.pack(side="left", fill="y", padx=(0, 8), pady=8)

        self.log = tk.Text(right, width=34, height=6, bg="#0a0a0a", fg="#88cc88",
                          font=("Consolas", 9), relief="flat")
        self.log.pack(fill="x", pady=(0, 6))

        cur_group = None
        for group, label, cmd, tip in BUTTONS:
            if group != cur_group:
                cur_group = group
                tk.Label(right, text=group, fg="#888888", bg="#101010",
                         anchor="w", font=("Microsoft YaHei", 9, "bold")).pack(fill="x", pady=(6, 2))
            if group == "云台":
                # 云台按钮：按住 = 连续发（松手停），单击 = 发一次
                b = tk.Button(right, text=label,
                              bg="#2a2a2a", fg="#e0e0e0", activebackground="#3a3a3a",
                              relief="flat", anchor="w", padx=8, pady=3)
                b.bind("<ButtonPress-1>", lambda e, c=cmd, t=tip, l=label: self._hold_start(c, t or l))
                b.bind("<ButtonRelease-1>", lambda e: self._hold_stop())
            else:
                b = tk.Button(right, text=label, command=lambda c=cmd, t=tip, l=label: self.send(c, t or l),
                              bg="#2a2a2a", fg="#e0e0e0", activebackground="#3a3a3a",
                              relief="flat", anchor="w", padx=8, pady=3)
            b.pack(fill="x", pady=1)

        # 安装方位：断电必丢，每次启动自动补发；也提供手动切换按钮
        self.mount_label = tk.Label(right, text="安装方位：-%d %s" % (MOUNT_MODE, MOUNT_NAMES.get(MOUNT_MODE, "")),
                                    fg="#c8b060", bg="#101010", anchor="w", font=("Microsoft YaHei", 8))
        self.mount_label.pack(fill="x", pady=(4, 0))

        tk.Label(right, text="自定义 AT 命令", fg="#888888", bg="#101010",
                 anchor="w", font=("Microsoft YaHei", 9, "bold")).pack(fill="x", pady=(8, 2))
        self.entry = tk.Entry(right, bg="#1a1a1a", fg="#e0e0e0", insertbackground="#e0e0e0")
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", lambda e: self.send(self.entry.get().strip() + "\r\n", "自定义"))
        tk.Button(right, text="发送", command=lambda: self.send(self.entry.get().strip() + "\r\n", "自定义"),
                  bg="#2a2a2a", fg="#e0e0e0", relief="flat").pack(fill="x", pady=2)

        tk.Button(right, text="对时（当前电脑时间）", command=self.sync_time,
                  bg="#2a2a2a", fg="#e0e0e0", relief="flat").pack(fill="x", pady=(8, 2))

        self.sent = 0
        self._closed = False
        self.last_seq = -1
        self.photo = None
        # 管线（ffmpeg + 串口）放到窗口显示之后再启动：
        # ffmpeg 冷启动在打包版上要 10 秒以上，同步做会让窗口迟迟不出来，
        # 用户以为程序没反应就在按按钮。
        self.p = None
        self._port = port
        self._baud = baud
        self.set_status("正在启动预览…", "#d0a060")
        self.root.after(60, self._start_pipeline)
        self.root.after(40, self.tick)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _start_pipeline(self):
        if getattr(self, "_closed", False):
            return
        self.set_status("正在启动视频管线（ffmpeg 冷启动较慢）…", "#d0a060")
        self.root.update_idletasks()
        self.p = SerialPipeline(port=self._port, baud=self._baud, on_error=self._on_err)
        if not self.p.start():
            self.set_status("串口打开失败", "#ff6666")
            return
        self.set_status("预览启动中…", "#cccccc")
        # 安装方位断电必丢 → 串口一就绪自动补发一次
        self.root.after(MOUNT_AUTO_DELAY_MS, self._auto_mount)

    def _auto_mount(self):
        if getattr(self, "_closed", False) or getattr(self.p, "ser", None) is None:
            return
        self.send("AT+ANGLE -M%d\r\n" % MOUNT_MODE, "安装方位 M%d" % MOUNT_MODE)
        self._log("※ 安装方位已自动下发 -M%d（%s）——此项断电会丢"
                  % (MOUNT_MODE, MOUNT_NAMES.get(MOUNT_MODE, "")))

    # ---- 按住连发 ----
    def _hold_start(self, cmd, tip):
        self._hold_stop()
        self._hold_cmd = cmd
        self._hold_tip = tip
        self._hold_t0 = time.time()
        self._hold_job = None
        self._hold_baud_switched = False
        ser = getattr(self.p, "ser", None)
        if MODE != "relay" and ser is not None:
            # 直连模式：整段按住期间把串口停在 2 Mbaud，松手才切回。
            # 这样连发不会每条都切一次速率（那会把串口拖死）。
            try:
                ser.baudrate = CMD_BAUD
                self._hold_baud_switched = True
                self.p.paused = True      # 别把 2 Mbaud 的垃圾喂给解码器
            except Exception:
                pass
        self.send(cmd, tip)                 # 按下立刻发一条，响应不延迟
        self._hold_job = self.root.after(HOLD_DELAY_MS, self._hold_tick)

    def _hold_tick(self):
        if not getattr(self, "_hold_cmd", None):
            return
        if (time.time() - self._hold_t0) * 1000 > HOLD_MAX_MS:
            self._hold_stop()
            self.set_status("已到连发上限 %d ms" % HOLD_MAX_MS, "#d0a060")
            return
        self.send(self._hold_cmd, self._hold_tip)
        self._hold_job = self.root.after(HOLD_REPEAT_MS, self._hold_tick)

    def _hold_stop(self):
        job = getattr(self, "_hold_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._hold_job = None
        self._hold_cmd = None
        if getattr(self, "_hold_baud_switched", False):
            self._hold_baud_switched = False
            video_baud = getattr(self.p, "baud", DEFAULT_BAUD)
            try:
                self.p.ser.baudrate = video_baud
            except Exception:
                pass
            self.p.paused = False
            self.root.after(0, self.p.soft_resync)   # 清积压 + 等下一个 SPS（不重启 ffmpeg）
            self.set_status("已松手，画面恢复中…", "#d0a060")

    # ---- 发送 ----
    def send(self, cmd, tip=""):
        global MOUNT_MODE
        ser = getattr(self.p, "ser", None)
        if ser is None:
            self.set_status("串口未就绪", "#ff6666")
            return
        video_baud = getattr(self.p, "baud", DEFAULT_BAUD)
        try:
            if MODE == "relay":
                # 中继模式：STM32 负责把 500000 转成 2 Mbaud 发给相机，
                # PC 这边完全不动波特率 → 视频流不中断、不用重启解码器。
                ser.write(cmd.encode("ascii"))
                ser.flush()
            elif getattr(self, "_hold_baud_switched", False):
                # 按住期间串口已停在 2 Mbaud，直接写，不发一条切一次
                ser.write(cmd.encode("ascii"))
                ser.flush()
            else:
                # 直连模式（单击）：切到 2 Mbaud 发一条，稍后切回
                switched = video_baud != CMD_BAUD
                if switched:
                    ser.baudrate = CMD_BAUD
                ser.write(cmd.encode("ascii"))
                ser.flush()
                if switched:
                    self.root.after(CMD_HOLD_MS, lambda: self._restore_baud(video_baud))
            self.sent += 1
            self._log("→ %s" % cmd.replace("\r\n", ""))
            # 手动发安装方位命令时同步状态显示
            _c = cmd.strip()
            if _c.startswith("AT+ANGLE -M") and len(_c) > 11 and _c[11].isdigit():
                MOUNT_MODE = int(_c[11])
                try:
                    self.mount_label.config(text="安装方位：-%d %s"
                                            % (MOUNT_MODE, MOUNT_NAMES.get(MOUNT_MODE, "")))
                except Exception:
                    pass
            self.set_status("已发送：%s" % (tip or cmd.strip()), "#7fd07f")
        except Exception as e:
            self.set_status("发送失败：%s" % e, "#ff6666")
            if MODE != "relay":
                self._restore_baud(video_baud)

    def _restore_baud(self, video_baud):
        ser = getattr(self.p, "ser", None)
        if ser is None:
            return
        try:
            ser.baudrate = video_baud
        except Exception:
            pass
        # 波特率变动会把解码器带偏，清空积压并重启 ffmpeg
        self.root.after(250, getattr(self.p, "resync", lambda: None))

    def sync_time(self):
        self.send("AT+DATE -s%s\r\n" % time.strftime("%Y-%m-%d %H:%M:%S"), "对时")

    def _log(self, txt):
        self.log.insert("end", txt + "\n")
        self.log.see("end")
        if int(self.log.index("end-1c").split(".")[0]) > 200:
            self.log.delete("1.0", "50.0")

    def _on_err(self, msg):
        self.set_status(msg, "#ff6666")

    def set_status(self, txt, color="#cccccc"):
        self.status.config(text=txt, fg=color)

    # ---- 预览循环 ----
    def tick(self):
        if getattr(self, '_closed', False):
            return
        if self.p is None:
            self.root.after(40, self.tick)
            return
        # 只在有新帧时重建图像（照 live_serial 的做法），否则 Tk 会被拖死
        with self.p.lock:
            fr = self.p.frame
            seq = self.p.frame_seq
        if fr is not None and seq != self.last_seq:
            self.last_seq = seq
            img = self.Image.frombytes("RGB", (W, H), fr)
            self.photo = self.ImageTk.PhotoImage(img)
            self.canvas.delete("v")
            self.canvas.create_image(0, 0, image=self.photo, anchor="nw", tags="v")
        if self.p.frames == 0:
            if self.sent == 0:
                self.set_status("等待首帧…  已收 %.1f kB" % (self.p.rx_bytes / 1024.0), "#d0a060")
        elif self.p.frames % 15 == 0:
            self.set_status("%.1f fps  %.1f kB/s  已收 %d 帧  已发 %d 条命令"
                            % (self.p.dec_fps, self.p.rx_rate, self.p.frames, self.sent), "#7fd07f")
        self.root.after(16, self.tick)

    def on_close(self):
        self._closed = True
        self._hold_stop()
        try:
            if self.p is not None:
                self.p.stop()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def _close_splash():
    """PyInstaller --splash 的启动画面必须显式关闭，否则一直挂着"""
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass


def main():
    _dbg('进入 main')
    import argparse
    global MODE, MOUNT_MODE
    ap = argparse.ArgumentParser(description="云台相机 预览+控制")
    ap.add_argument("--port", default=os.environ.get("C10_PORT"),
                    help="串口，如 COM17 / /dev/ttyUSB0；不给则自动搜索")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD,
                    help="数据链路波特率（默认 500000；旧固件用 463768）")
    ap.add_argument("--mode", choices=("relay", "direct"), default="relay",
                    help="relay=STM32 转发命令（推荐，视频不中断）；direct=PC 切波特率直驱")
    ap.add_argument("--mount", type=int, choices=(0, 1, 2, 3),
                    default=int(os.environ.get("C10_MOUNT_MODE", "1")),
                    help="安装方位：0=正装/吊装，1=生产装法 +90（默认）；启动自动下发")
    a = ap.parse_args()
    _close_splash()
    MODE = a.mode
    MOUNT_MODE = a.mount
    print("安装方位 -M%d（%s）" % (MOUNT_MODE, MOUNT_NAMES.get(MOUNT_MODE, "")))
    port = a.port
    if not port:
        # 优先直接认 CH340/CH341（毫秒级）。慢扫每个口 3 个波特率 × 4 秒，启动会多花十几秒。
        try:
            import serial.tools.list_ports as _lp
            _c = [p.device for p in _lp.comports()
                  if "CH340" in (p.description or "").upper()
                  or "1A86" in (p.hwid or "").upper()]
            if len(_c) == 1:
                port = _c[0]
                print("自动选中 CH340: %s" % port)
        except Exception:
            pass
    if not port:
        from live_serial import find_video_port
        print("未指定串口，自动搜索…")
        port, baud, report = find_video_port()
        for k, v in report.items():
            print("  %-22s %s" % (k, v))
        if not port:
            print("没找到能读到视频的串口，请用 --port 指定")
            return 2
        print("选中 %s @ %d" % (port, baud))
        a.baud = baud
    print("模式 %s，串口 %s @ %d" % (MODE, port, a.baud))
    app = ControlApp(port, a.baud)
    _dbg('构造完成')
    app.run()
    _dbg('退出')
    return 0


if __name__ == "__main__":
    main()
