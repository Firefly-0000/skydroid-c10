"""云台控制一键验证：发命令 + 前后画面比对，自动判定"动了没动"。

为什么不能用单帧差：
  CH340 段有 0.3–2.5% 丢包，H.264 每帧一个 slice，丢字节会让该帧解码成块状伪影；
  从流中间开始录时首帧还常是没有参考帧的 P 帧（竖条拖影）。直接用"前后两帧平均差"
  会被伪影骗成"画面动了"（实测误差 30+）。

做法：
  每段录像抽若干帧 → 两两算相关系数 → 选"共识帧"（与其它帧平均相关性最高的那张），
  伪影帧因为随机损坏会被淘汰，留下的是稳定干净的画面。
  再用两个共识帧的相关系数判定：< 0.85 视为云台真的动了。

用法：
    python verify_control.py                     # 默认 COM17 @ 463768
    python verify_control.py --only P90
    python verify_control.py --seconds 5         # 每段录像时长（默认 5 秒）
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import time

FFMPEG = os.environ.get("FFMPEG") or r"H:\AITTS\ffmpeg\bin\ffmpeg.exe"

TESTS = [
    ("P90 回中", "AT+ANGLE -P90\r\n"),
    ("P0 向下", "AT+ANGLE -P0\r\n"),
    ("P180 向上", "AT+ANGLE -P180\r\n"),
    ("X1 向上", "AT+ANGLE -X1\r\n"),
    ("X0 向下", "AT+ANGLE -X0\r\n"),
]

THUMB = (48, 27)          # 缩略图尺寸：足够保留构图，又能压掉块状伪影
MOVE_CORR = 0.85          # 低于这个相关系数 = 画面变了（真转动）
MIN_QUALITY = 0.80        # 参考用，不再作为否决条件
SETTLE = 3.5              # 命令后等云台转到位
ATTEMPTS = 1              # 已确认能控，单次即可
CAP_SECONDS = 4.0
CMD_BAUD = 2000000        # 相机控制口真实波特率（direct 模式用）
DEFAULT_BAUD = 500000     # 中继模式链路波特率


def capture(ser, seconds, path):
    t0 = time.time()
    n = 0
    with open(path, "wb") as f:
        while time.time() - t0 < seconds:
            c = ser.read(8192)
            if c:
                f.write(c)
                n += len(c)
    return n


def _vec(path):
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(path).convert("L").resize(THUMB, Image.BOX), dtype=np.float32)
    a = a.ravel()
    return a - a.mean()


def corr(a, b):
    import numpy as np
    d = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a.dot(b) / d) if d > 1e-6 else 0.0


def consensus_frame(h264, workdir):
    """抽若干帧，选与其它帧平均相关性最高的那张（共识帧）。返回 (png路径, 平均相关性)。"""
    if os.path.isdir(workdir):
        shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir, exist_ok=True)
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "h264", "-i", h264,
                    "-vf", "select=not(mod(n\\,5))",
                    os.path.join(workdir, "f%03d.png")], capture_output=True)
    files = sorted(glob.glob(os.path.join(workdir, "f*.png")))
    if not files:
        return None, 0.0
    files = files[-14:]                     # 只看后段，前面的还没收敛
    if len(files) == 1:
        return files[0], 1.0
    try:
        vecs = [_vec(p) for p in files]
    except Exception:
        return None, 0.0
    best, best_score = None, -2.0
    for i, vi in enumerate(vecs):
        s = sum(corr(vi, vj) for j, vj in enumerate(vecs) if j != i) / (len(vecs) - 1)
        if s > best_score:
            best, best_score = files[i], s
    return best, best_score


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None)
    ap.add_argument("--baud", type=int, default=int(os.environ.get("C10_BAUD", DEFAULT_BAUD)))
    ap.add_argument("--mode", choices=("relay", "direct"), default=os.environ.get("C10_MODE", "relay"))
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--only", default=None)
    ap.add_argument("--outdir", default="verify_out")
    a = ap.parse_args()

    import serial
    os.makedirs(a.outdir, exist_ok=True)
    tests = [t for t in TESTS if a.only is None or a.only.lower() in t[0].lower()]
    if not tests:
        print("没有匹配的测试项")
        return 2

    port = a.port
    if not port:
        if os.name == "nt":
            import serial.tools.list_ports as lp
            cands = [p.device for p in lp.comports()
                     if "CH340" in (p.description or "").upper()]
        else:
            cands = sorted(glob.glob("/dev/ttyUSB*"))
        if not cands:
            print("找不到串口，请用 --port 指定")
            return 2
        port = cands[0]
        print("自动选中串口 %s" % port)
    ser = serial.Serial(port, a.baud, timeout=0.05, write_timeout=2)
    ser.reset_input_buffer()
    time.sleep(0.6)

    # 基线：多录几段，取"与其它段最一致"的那段当参考
    base_vec, base_png, base_q = None, None, 0.0
    base_candidates = []
    for k in range(2):
        p = os.path.join(a.outdir, "base%d.h264" % k)
        capture(ser, CAP_SECONDS, p)
        png, q = consensus_frame(p, os.path.join(a.outdir, "_base%d" % k))
        if png:
            base_candidates.append((png, q))
    if not base_candidates:
        print("基线取不到画面 —— 视频链路有问题，先修视频再验控制")
        ser.close()
        return 3
    if len(base_candidates) >= 2:
        # 两段里挑与对方相关性更高的那段（干净帧相关性 ≈1）
        best = None
        for i, (p1, q1) in enumerate(base_candidates):
            for j, (p2, q2) in enumerate(base_candidates):
                if i == j:
                    continue
                c = corr(_vec(p1), _vec(p2))
                if best is None or c > best[0]:
                    best = (c, p1, q1)
        base_q, base_png = best[2], best[1]
    else:
        base_png, base_q = base_candidates[0]
    shutil.copy(base_png, os.path.join(a.outdir, "base.png"))
    base_vec = _vec(base_png)
    print("基线：共识帧质量 %.3f（越接近 1 越干净）\n" % base_q)
    print("%-12s %8s %10s %8s  %s" % ("命令", "字节", "最大相关", "次数", "结论"))
    print("-" * 60)

    results = []
    for i, (label, cmd) in enumerate(tests):
        data = cmd.encode("ascii")
        best_corr, tries = -2.0, 0
        for k in range(ATTEMPTS):
            try:
                vb = ser.baudrate
                ser.baudrate = CMD_BAUD          # 命令必须走 2 Mbaud
                ser.write(data)
                ser.flush()
                time.sleep(0.15)
                ser.baudrate = vb                # 切回视频波特率
            except Exception as e:
                print("%-12s 发送失败: %s" % (label, e))
                break
            time.sleep(SETTLE)
            h264 = os.path.join(a.outdir, "%02d_%d.h264" % (i, k))
            capture(ser, CAP_SECONDS, h264)
            png, q = consensus_frame(h264, os.path.join(a.outdir, "_f%d_%d" % (i, k)))
            if png is None:
                continue
            c = corr(base_vec, _vec(png))
            tries += 1
            if c > best_corr:
                best_corr = c
                shutil.copy(png, os.path.join(a.outdir, "%s.png" % label.replace(" ", "_")))
        if tries == 0:
            print("%-12s %8d   取帧失败" % (label, len(data)))
            continue
        moved = best_corr < MOVE_CORR
        results.append((label, best_corr, moved))
        print("%-12s %8d %10.4f %8d  %s" % (label, len(data), best_corr, tries,
                                            "动了 ✔" if moved else "没动"))

    ser.close()
    print("\n" + "=" * 58)
    moved = [r for r in results if r[2]]
    if moved:
        print("结论：云台有响应！%s" % "、".join(r[0] for r in moved))
        print("→ 控制链路打通")
        return 0
    print("结论：一条都没动（相关性都接近 1）。")
    print("排查顺序：")
    print("  1. 相机 RX 是否真的接到 PA9（万用表量通断）")
    print("  2. 命令波特率：固件默认 2 Mbaud；4 Mbaud 需 openocd 写 cmd_brr=16 再重跑")
    print("  3. 是否需要反相信号（SBUS 电平）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
