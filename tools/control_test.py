"""确定性验证云台控制：发 向下 → 向上 → 回中，逐步抓【干净帧】比对。

用 cap.py 的线程抓包（旧循环抓包会丢 20% 字节，导致整段解码成伪影）。

预期（2 轴云台·俯仰轴）：
  P0(向下)  → 俯视，画面下移
  P180(向上) → 仰视，画面上移
  P90(回中) → 回到水平，与初始帧几乎一致（相关 >0.90）

用法： python control_test.py [COM口] [命令波特率]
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
OUT = "control_test_out"
MIN_SHARP = 2000.0


def grab(ser, tag, tries=3):
    """抓一段并挑最清晰帧；清晰度不达标就重抓（波特率切换后视频要时间恢复）。"""
    best_dst, best_s = None, 0.0
    for k in range(tries):
        p = os.path.join(OUT, "%s_%d.h264" % (tag, k))
        cap.capture(ser, 4.0, p)
        png, s = cap.best_frame(p, os.path.join(OUT, "_%s_%d" % (tag, k)), MIN_SHARP)
        if png is not None and s > best_s:
            best_s = s
            best_dst = os.path.join(OUT, tag + ".png")
            shutil.copy(png, best_dst)
        if best_s >= MIN_SHARP:
            break
        time.sleep(0.5)
    return best_dst, best_s


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith((".h264", ".png")):
            os.remove(os.path.join(OUT, f))

    ser = cap.open_port(PORT, VB)
    ser.reset_input_buffer()
    time.sleep(0.6)

    steps = [("01_mid_P90", b"AT+ANGLE -P90\r\n"),
             ("02_down_P0", b"AT+ANGLE -P0\r\n"),
             ("03_up_P180", b"AT+ANGLE -P180\r\n"),
             ("04_mid_again_P90", b"AT+ANGLE -P90\r\n")]
    vecs = {}
    for tag, cmd in steps:
        if cmd:
            print("发 %s ..." % cmd.decode().strip())
            cap.send_and_restore(ser, cmd, VB, cmd_baud=CMD_BAUD)
        png, s = grab(ser, tag)
        if png is None:
            print("%s 取帧失败" % tag)
            ser.close()
            return 3
        vecs[tag] = cap.vec(png)
        flag = "" if s >= MIN_SHARP else "  ⚠画面质量低"
        print("  %-12s 清晰度 %.0f  %s%s" % (tag, s, png, flag))
    ser.close()

    base = vecs["01_mid_P90"]
    print("\n%-14s %10s" % ("与起始帧比较", "相关性"))
    print("-" * 28)
    res = {}
    for tag, _ in steps[1:]:
        res[tag] = cap.corr(base, vecs[tag])
        print("%-14s %10.4f" % (tag, res[tag]))

    d, u = res["02_down_P0"], res["03_up_P180"]
    m2 = cap.corr(vecs["01_mid_P90"], vecs["04_mid_again_P90"])
    ok_d, ok_u, ok_m = d < 0.85, u < 0.85, m2 > 0.90
    print("\n判定（基准 = 第一次回中）：")
    print("  P0   向下改变画面?  %s (%.3f，应 <0.85)" % ("是" if ok_d else "否", d))
    print("  P180 向上改变画面?  %s (%.3f，应 <0.85)" % ("是" if ok_u else "否", u))
    print("  再次回中回到原位?   %s (%.3f，应 >0.90)" % ("是" if ok_m else "否", m2))
    print("  P0 与 P180 是否不同? %s (%.3f)" % ("是" if cap.corr(vecs["02_down_P0"], vecs["03_up_P180"]) < 0.85 else "否", cap.corr(vecs["02_down_P0"], vecs["03_up_P180"])))
    ok = ok_d and ok_u and ok_m
    print("\n结论：%s" % ("控制生效 ✔  命令波特率 = %d" % CMD_BAUD if ok
                        else "不符合预期"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
