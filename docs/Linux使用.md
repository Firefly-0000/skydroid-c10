# Linux 使用说明

目标平台：机载 Linux（树莓派 / RK3588 鲁班猫 / Jetson / x86 Ubuntu 都行）。
整条链路只用一个 USB 转串口（CH340）+ 一块 STM32 中继板，**PC 侧全程一个波特率**。

---

## 一、接线（中继模式，推荐）

```
  ┌─────────┐   视频 2 Mbaud    ┌──────────┐  500 kbaud   ┌────────┐
  │  相机   │ ────────────────> │  STM32   │ ───────────> │ CH340  │──> Linux
  │         │  TX → PA10        │  中继板  │   PA2 → RX   │        │
  │         │ <──────────────── │          │ <─────────── │        │
  └─────────┘  命令 2 Mbaud     └──────────┘  500 kbaud   └────────┘
                 PA9 → RX                       TX → PA3
```

| 连接 | 说明 |
|---|---|
| 相机 TX → STM32 **PA10** | 视频进（USART1 RX，2 Mbaud） |
| 相机 RX → STM32 **PA9** | 命令出（USART1 TX，2 Mbaud） |
| STM32 **PA2** → CH340 RX | 视频出（USART2 TX，500 kbaud） |
| CH340 TX → STM32 **PA3** | 命令进（USART2 RX，500 kbaud） |
| 共地 | 必须接 |

要点：**相机 RX 只接 PA9，不要再接 CH340 TX**。CH340 只管和 STM32 说话。

---

## 二、为什么这样接（两个原理）

### 1. 为什么用 STM32 中继就不卡

相机要 **2 Mbaud** 才能收命令，而视频链路为了稳定跑在 **500 kbaud**。
如果 PC 直连相机 RX（老接法），同一个串口一会儿要 500 kbaud 收视频、一会儿要 2 Mbaud 发命令，
只能来回切速率：

- 切一次，CH340 和驱动都要重配置，**正在传的视频流就断了一截**；
- ffmpeg 解码器收到半截数据后参考帧失效，画面花掉，必须**重启解码器**才能恢复；
- 这就是之前每次点按钮要卡 1–2 秒的原因。

改成中继后，**速率转换在 STM32 内部完成**：

- PC 侧永远是 500 kbaud，收发都是这一个速率，视频流一个字节都不丢；
- STM32 收到命令后立刻用 USART1 @ 2 Mbaud 从 PA9 转发给相机（中断收 + 128 字节环形缓冲，
  延迟在毫秒级）；
- PC 侧**不需要切波特率、不需要重启解码器**，画面连续。

一句话：**把"换挡"这件事从 PC 挪到了 STM32 内部，PC 只需要匀速跑。**

### 2. 为什么 STM32 能"加高速率"，而 CH340 不行

STM32 的波特率来自定时分频：`波特率 = fCK / (16 × USARTDIV)`，只要分频值能写进去，速率随便设。
本板 APB1 = 32 MHz，所以能精确产生：

| BRR | 波特率 | 备注 |
|---|---|---|
| 4 | **500000** | 当前视频链路，标准速率 |
| 2 | 1000000 | 可用 |
| 1 | **2000000** | 相机控制口 + 视频输入 |
| 16（USART1，APB2 64MHz） | **4000000** | 需要时临时切（`cmd_brr=16`） |

而 USB 转串口芯片有硬上限：

- **CH340 最高 2 Mbaud**，而且实测在 2 Mbaud 收视频已经开始丢字节（画面出块）；
- PL2303HXA 只有约 1.2 Mbaud，更差。

所以当初"如果 2 Mbaud 不通就试 4 Mbaud"这个方案，**CH340 根本发不出来**，
只有让 STM32 从 PA9 直接发才行——这就是"用 STM32 可以加高速率"的含义。

结论：**限速的永远是你电脑上那颗 USB 转串口芯片，不是 STM32。**
需要更快（更大分辨率/码率）时，提 STM32 那一侧的速率即可，PC 与 CH340 之间的速率保持不变。

---

## 三、装依赖

```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-tk ffmpeg
pip3 install pyserial pillow numpy
```

`ffmpeg` 只在要看视频 / 用验证脚本时需要；纯控制用 `gimbal.py` 不需要它。
`python3-tk` 只在要跑 GUI 时需要。

---

## 四、串口权限

```bash
ls /dev/ttyUSB*           # 插上 CH340 后应出现 /dev/ttyUSB0
sudo usermod -aG dialout $USER
# 重新登录（或 newgrp dialout）后生效
groups | grep dialout
```

临时验证不改权限也行：`sudo python3 gimbal.py ...`

---

## 五、控制（不需要视频，最快）

```bash
python3 tools/gimbal.py --list-ports          # 看串口
python3 tools/gimbal.py -p /dev/ttyUSB0       # 打印命令表
python3 tools/gimbal.py -p /dev/ttyUSB0 mid          # 回中
python3 tools/gimbal.py -p /dev/ttyUSB0 up           # 抬头
python3 tools/gimbal.py -p /dev/ttyUSB0 down         # 低头
python3 tools/gimbal.py -p /dev/ttyUSB0 photo        # 拍照
python3 tools/gimbal.py -p /dev/ttyUSB0 raw "AT+ANGLE -P0"
```

也可以在 Python 里直接调用：

```python
import sys
sys.path.insert(0, "/opt/c10/tools")
from gimbal import send_command
send_command("/dev/ttyUSB0", 500000, "relay", "AT+ANGLE -P90")
```

### 波特率/模式要和固件对上

| 固件 | `--baud` | 说明 |
|---|---|---|
| `bridge_tx_500k.elf`（推荐） | **500000** | 标准速率，Linux/Windows 都原生支持 |
| `bridge_tx_463k.elf`（旧） | 463768 | 非标准速率，Linux 靠 BOTHER 也能跑，但不保证 |

`--mode` 默认 `relay`。只有相机 RX 还接在 CH340 TX 上（老接法）时才用 `direct`。

---

## 六、视频预览（GUI，可选）

```bash
python3 tools/c10_control.py -p /dev/ttyUSB0
```

- 左边实时预览（640×360 @15fps，H.264 经 ffmpeg 解）
- 右边 16 个控制按钮 + 自定义 AT 输入
- 中继模式下点按钮画面**不卡**（direct 模式会卡 1–2 秒，属正常）

只想看画面不要界面：

```bash
# 直接用 ffmpeg 从串口读 H.264 并播放（速度按实际码率，可能要加 -framerate 15）
ffmpeg -f h264 -i /dev/ttyUSB0 -f sdl "云台"
```

---

## 七、开机自启 / 被程序调用

`/etc/systemd/system/c10-gimbal-init.service`：

```ini
[Unit]
Description=C10 gimbal init (recenter)
After=dev-ttyUSB0.device

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/c10/tools/gimbal.py -p /dev/ttyUSB0 mid
User=youruser

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now c10-gimbal-init
```

---

## 八、故障排查

| 现象 | 原因 / 处理 |
|---|---|
| `/dev/ttyUSB0` 不出现 | 换线/换口，`dmesg \| grep ch34` 看驱动是否加载 |
| 打不开串口 PermissionError | 没在 dialout 组，见第四节 |
| 命令发了没反应 | 确认接的是中继模式（相机 RX→PA9）；`--baud` 和固件版本对上；`--repeat 3` 再试 |
| 画面花 / 断流 | 波特率不匹配；或 CH340 在 2 Mbaud 收视频（不要在 2 Mbaud 跑视频链路） |
| 完全读不到视频 | 检查 PA10 有没有接相机 TX、共地 |

验证命令是否真的到相机，最快方式是 `python3 tools/verify_control.py -p /dev/ttyUSB0`
（它发命令前后各抓一段视频做相关系数比对，自动判定"动没动"）。
