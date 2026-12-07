# -*- coding: utf-8 -*-
"""安装方位适配（纯软件层）

== 官方查证（2026-12-07）==

1. RCSDK 最新版 v1.9.2（gitee Skydroid/RCSDK-Demo README）里，我们这台
   「串口双轴云台相机 DualAxisGimbalCamera」公开的接口只有 3 个：
       akey(AKey.TOP / AKey.MID / AKey.DOWN)
       controlPitch(true / false)
       setTime(ms)
   → **没有安装方位 / 装配模式接口**

2. SDK 里确实有 `setGimbalAssemblyMode(GimbalAssemblyMode.HOISTING / INVERSION)`
   （吊装 / 倒装），但支持列表是 C10 / C10Pro / C11 / C12 / C13 / C14
   —— 那是 #TP 帧协议的网口云台，**不包含串口双轴云台相机**。

3. 这台相机唯一与方位有关的官方命令是「画面翻转」：
       AT+VIDEO -x1 -y1   翻转
       AT+VIDEO -x0 -y0   正常

4. 云卓 C12 手册：装配模式（吊装/倒装）是在 FPV 设置里选的设备端状态，
   且「请勿倒装上电，错误放置会损坏云台电机」——方位是硬件敏感项。

== 结论 ==

官方**没有**给我们这台相机提供安装方位支持，只能在本机软件里适配：
   A) 命令映射：俯仰角/微调按安装方位反向或互换
   B) 画面：翻转发给相机；90°/270° 旋转在显示/推流侧做（相机不支持旋转命令）

== 四种方位 ==

几何假设写在下面 PRESETS 里，**和实物不符就直接改表**，不用改逻辑。
映射值是 AT+ANGLE 的参数：

    front 向前（正装，镜头朝机头）  命令原样
    back  向后（镜头朝机尾）        俯仰反向 + 微调互换 + 画面翻转
    up    向上（镜头朝上）          俯仰反向 + 画面软件转 90°
    down  向下（镜头朝下）          画面原样 + 软件转 270°

`tools/mount_probe.py` 可以实测校准：它会分别发 P0 / P180，统计画面内容
的垂直位移方向，帮你判断当前安装方位下「向上」到底该发哪条命令。
"""

# 每个方位的映射表：按键语义 → 实际发给相机的 AT+ANGLE 参数
#   P0 = 画面朝下   P90 = 回中   P180 = 画面朝上
#   X1 = 俯仰向上微调   X0 = 俯仰向下微调
PRESETS = {
    "front": {
        "cn": "向前（正装）",
        "desc": "镜头朝机头，命令原样",
        "P180": "-P180", "P90": "-P90", "P0": "-P0",
        "X1": "-X1", "X0": "-X0",
        "flip": "-x0 -y0",     # 画面正常
        "rotate": 0,           # 显示旋转角度
    },
    "back": {
        "cn": "向后（倒装 180°）",
        "desc": "镜头朝机尾，俯仰反向、微调互换、画面翻转",
        "P180": "-P0", "P90": "-P90", "P0": "-P180",
        "X1": "-X0", "X0": "-X1",
        "flip": "-x1 -y1",
        "rotate": 0,
    },
    "up": {
        "cn": "向上（顶装）",
        "desc": "镜头朝上，俯仰反向，画面软件转 90°",
        "P180": "-P0", "P90": "-P90", "P0": "-P180",
        "X1": "-X0", "X0": "-X1",
        "flip": "-x0 -y0",
        "rotate": 90,
    },
    # ===== +90 安装：以当前摆放为基准，整机再绕光轴转 90° =====
    # 用户原话：「以现在这个安装为正，向上为加，预计安装是俯仰角+90的」
    # → 命令方向保持原样（向上 = P 增大），只把画面转 90°
    # p90 / p270 是转的两个方向，装上后哪个画面正就用哪个
    "p90": {
        "cn": "+90 安装（画面逆时针 90°）",
        "desc": "命令同正装（向上为加），画面转 90°",
        "P180": "-P180", "P90": "-P90", "P0": "-P0",
        "X1": "-X1", "X0": "-X0",
        "flip": "-x0 -y0",
        "rotate": 90,
    },
    "p270": {
        "cn": "-90 安装（画面顺时针 90°）",
        "desc": "命令同正装（向上为加），画面转 270°",
        "P180": "-P180", "P90": "-P90", "P0": "-P0",
        "X1": "-X1", "X0": "-X0",
        "flip": "-x0 -y0",
        "rotate": 270,
    },    "down": {
        "cn": "向下（底装）",
        "desc": "镜头朝下，命令原样，画面软件转 270°",
        "P180": "-P180", "P90": "-P90", "P0": "-P0",
        "X1": "-X1", "X0": "-X0",
        "flip": "-x0 -y0",
        "rotate": 270,
    },
}

ALIASES = {
    "前": "front", "向前": "front", "正装": "front", "forward": "front",
    "后": "back", "向后": "back", "倒装": "back", "backward": "back", "rear": "back",
    "上": "up", "向上": "up", "顶装": "up", "upward": "up",
    "下": "down", "向下": "down", "底装": "down", "downward": "down",
    # +90 安装的各种写法
    "+90": "p90", "p90": "p90", "90": "p90", "俯仰+90": "p90", "顺装90": "p90",
    "-90": "p270", "p270": "p270", "270": "p270", "俯仰-90": "p270",
}


def resolve(name):
    """把用户输入（含中文别名）解析成 preset 键；非法抛 ValueError"""
    if not name:
        return "front"
    n = str(name).strip()
    if n in PRESETS:
        return n
    if n.lower() in PRESETS:
        return n.lower()
    if n in ALIASES:
        return ALIASES[n]
    raise ValueError("未知安装方位 %r，可选：%s" % (name, " / ".join(PRESETS)))


def preset(name):
    return PRESETS[resolve(name)]


def map_at_angle(param, name):
    """把 AT+ANGLE 的参数按安装方位映射。

    param 形如 '-P180' / '-P90' / '-P0' / '-X1' / '-X0'（不含 'AT+ANGLE ' 前缀）。
    非俯仰参数（如 -C1 校准）原样返回。
    """
    p = preset(name)
    key = param.lstrip("-").upper()
    for k in ("P180", "P0", "P90", "X1", "X0"):
        if key == k:
            return p[k]
    return param


def map_command(cmd, name):
    """映射整条命令。只动 AT+ANGLE，其他命令（AT+VIDEO / AT+AZ / 自定义）不碰。"""
    if not cmd:
        return cmd
    body = cmd.strip()
    for suffix in ("\r\n", "\n", "\r"):
        if body.endswith(suffix):
            body = body[: -len(suffix)]
            break
    if body.upper().startswith("AT+ANGLE"):
        parts = body.split(None, 1)
        if len(parts) == 2:
            return "AT+ANGLE " + map_at_angle(parts[1].strip(), name) + "\r\n"
    return cmd


def flip_command(name):
    """安装方位对应的画面翻转发给相机的完整命令"""
    return "AT+VIDEO %s\r\n" % preset(name)["flip"]


def rotate(name):
    """显示侧需要的旋转角度（0/90/180/270）"""
    return preset(name)["rotate"]


def describe(name):
    p = preset(name)
    return "%s：%s（俯仰映射 P180→%s, P0→%s；微调 X1→%s, X0→%s；画面 %s；显示旋转 %d°）" % (
        resolve(name), p["desc"], p["P180"], p["P0"], p["X1"], p["X0"], p["flip"], p["rotate"])


def list_all():
    return [(k, PRESETS[k]["cn"], PRESETS[k]["desc"]) for k in ("front", "back", "up", "down", "p90", "p270")]


if __name__ == "__main__":
    for k, cn, desc in list_all():
        print("%-6s %-16s %s" % (k, cn, desc))
    print()
    for k in ("front", "back", "up", "down", "p90", "p270"):
        print(describe(k))
    print()
    print("示例：up 方位下按「向上 / P180」实际发出：",
          map_command("AT+ANGLE -P180\r\n", "up").strip())
    print("示例：back 方位下按「俯仰向上 X1」实际发出：",
          map_command("AT+ANGLE -X1\r\n", "back").strip())
    print("示例：非俯仰命令不受影响：",
          map_command("AT+AZ -p2\r\n", "up").strip())
