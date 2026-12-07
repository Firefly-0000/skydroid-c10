"""云卓/拓扑联创 双轴云台相机 —— 预览 + 控制（一条 CH340 同时收发）

数据通路：
    PC ──463768──> CH340 TX ──> STM32 PA3 ──固件转发──> PA9 ──2 Mbaud──> 相机 RX
    相机 TX ──2 Mbaud──> PA10 ──STM32 桥──> PA2 ──463768──> CH340 RX ──> PC 预览

控制协议（AT 文本，\\r\\n 结尾）：
    AT+ANGLE -P0 / -P90 / -P180      俯仰角
    AT+ANGLE -X1 / -X0               俯仰控制
    AT+ANGLE -C1                     云台校准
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

# 云台命令波特率 = 2 Mbaud（实测有效）。视频走 463768，发命令时临时切过去再切回。
CMD_BAUD = 2000000
CMD_HOLD_MS = 150

W, H = 640, 360

# 按钮定义：(分组, 标签, 命令, 说明)
BUTTONS = [
    ("云台", "向上 / P180", "AT+ANGLE -P180\r\n", "俯仰到 P180（向上）"),
    ("云台", "回中 / P90", "AT+ANGLE -P90\r\n", "回中（P90）"),
    ("云台", "向下 / P0", "AT+ANGLE -P0\r\n", "俯仰到 P0（向下）"),
    ("云台", "俯仰向上 X1", "AT+ANGLE -X1\r\n", "controlPitch(true) 向上"),
    ("云台", "俯仰向下 X0", "AT+ANGLE -X0\r\n", "controlPitch(false) 向下"),
    ("云台", "云台校准", "AT+ANGLE -C1\r\n", "calibrateTripod"),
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
            b = tk.Button(right, text=label, command=lambda c=cmd, t=tip, l=label: self.send(c, t or l),
                          bg="#2a2a2a", fg="#e0e0e0", activebackground="#3a3a3a",
                          relief="flat", anchor="w", padx=8, pady=3)
            b.pack(fill="x", pady=1)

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
        self.last_seq = -1
        self.photo = None
        self.p = SerialPipeline(port=port, baud=baud, on_error=self._on_err)
        if not self.p.start():
            self.set_status("串口打开失败", "#ff6666")
        else:
            self.set_status("预览启动中…", "#cccccc")
        self.root.after(40, self.tick)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---- 发送 ----
    def send(self, cmd, tip=""):
        ser = getattr(self.p, "ser", None)
        if ser is None:
            self.set_status("串口未就绪", "#ff6666")
            return
        video_baud = getattr(self.p, "baud", 463768)
        try:
            # 命令必须走 2 Mbaud（相机控制口实测波特率），视频链路是 463768。
            # 切过去 → 发完 → 150ms 后切回。
            switched = video_baud != CMD_BAUD
            if switched:
                ser.baudrate = CMD_BAUD
            ser.write(cmd.encode("ascii"))
            ser.flush()
            self.sent += 1
            self._log("→ %s" % cmd.replace("\r\n", ""))
            self.set_status("已发送：%s" % (tip or cmd.strip()), "#7fd07f")
            if switched:
                self.root.after(CMD_HOLD_MS, lambda: self._restore_baud(video_baud))
        except Exception as e:
            self.set_status("发送失败：%s" % e, "#ff6666")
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
        try:
            self.p.stop()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM17")
    ap.add_argument("--baud", type=int, default=463768)
    a = ap.parse_args()
    ControlApp(a.port, a.baud).run()


if __name__ == "__main__":
    main()
