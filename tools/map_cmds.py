"""逐条命令抓图，建立 P0/P90/P180 的真实语义映射。

流程：P90(基准) → P0 → P90 → P180 → P90，每步抓一张干净帧。
判据：从基准位发出命令后的画面 vs 基准位。
"""
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cap  # noqa: E402

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM17"
CMD_BAUD = int(sys.argv[2]) if len(sys.argv) > 2 else 2000000
VB = 463768
OUT = "map_out"
MIN_SHARP = 250.0        # 俯视桌面时细节很少，阈值放低，只排除全黑/全灰


def grab(ser, tag, tries=3):
    best, bs = None, 0.0
    for k in range(tries):
        p = os.path.join(OUT, "%s_%d.h264" % (tag, k))
        cap.capture(ser, 4.0, p)
        png, s = cap.best_frame(p, os.path.join(OUT, "_%s_%d" % (tag, k)))
        if png and s > bs:
            bs, best = s, png
        if bs >= 800:
            break
        time.sleep(0.4)
    if best is None:
        return None, 0.0
    dst = os.path.join(OUT, tag + ".png")
    shutil.copy(best, dst)
    return dst, bs


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith((".h264", ".png")):
            os.remove(os.path.join(OUT, f))
    ser = cap.open_port(PORT, VB)
    ser.reset_input_buffer()
    time.sleep(0.6)

    seq = [("A_mid90", b"AT+ANGLE -P90\r\n"),
           ("B_P0", b"AT+ANGLE -P0\r\n"),
           ("C_mid90", b"AT+ANGLE -P90\r\n"),
           ("D_P180", b"AT+ANGLE -P180\r\n"),
           ("E_mid90", b"AT+ANGLE -P90\r\n")]
    vecs = {}
    for tag, cmd in seq:
        print("发 %-18s" % cmd.decode().strip(), end="")
        cap.send_and_restore(ser, cmd, VB, cmd_baud=CMD_BAUD, times=2, gap=0.35)
        png, s = grab(ser, tag)
        if png is None:
            print(" 取帧失败")
            continue
        vecs[tag] = cap.vec(png)
        print(" → %s (清晰度 %.0f)" % (png, s))
    ser.close()

    print("\n%-22s %10s %10s" % ("比较", "相关性", "结论"))
    print("-" * 46)
    pairs = [("A_mid90", "B_P0"), ("A_mid90", "C_mid90"),
             ("A_mid90", "D_P180"), ("A_mid90", "E_mid90")]
    for a, b in pairs:
        if a in vecs and b in vecs:
            c = cap.corr(vecs[a], vecs[b])
            same = c > 0.90
            note = "同一位置" if same else "位置不同"
            print("%-22s %10.4f %10s" % ("%s vs %s" % (a, b), c, note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
