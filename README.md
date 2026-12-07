# 云卓 C10 (Skydroid C10) 云台摄像头 · 实时预览

> **V0.1 —— 只读版**：只接收视频，不控制云台。

把一台 **云卓 C10 双轴云台摄像头** 的 H.264 视频流接到电脑上实时预览。
摄像头只有一对 TX/RX 串口线，输出 **2 Mbaud** 的裸 H.264（无 RTSP、无 USB 视频、无网络），
普通 USB 转串口在 2 Mbaud 下会丢 30% 以上的字节，画面下半部直接糊成灰色。

本项目的做法：**用一块 STM32F103 做波特率桥**，以 2 Mbaud 收下来、降速转发给 CH340。

```
┌──────────┐  2 Mbaud   ┌─────────────────────┐  463768   ┌───────┐      ┌────┐
│ C10 云台 │ ─────────> │ STM32F103 波特率桥  │ ────────> │ CH340 │ ───> │ PC │
│   TX     │            │ PA10 → DMA5 ring    │           │  RX   │      │    │
└──────────┘            │ 16 KB → PA2         │           └───────┘      └────┘
                        └─────────────────────┘
```

## 效果

| 项 | 值 |
|---|---|
| 分辨率 / 帧率 | 640×360 / 15 fps |
| 码率 | 18–44 kB/s（随画面复杂度变化） |
| 延迟 | 约 0.3 秒 |
| 连续稳定性 | 623 帧无异常（实测） |

![预览](screenshots/preview-2.png)

## 硬件

| 物件 | 说明 |
|---|---|
| 云卓 C10 云台摄像头 | 双轴增稳，UART 输出 H.264，2 Mbaud 8N1 |
| STM32F103C8T6 最小系统板 | 需要 SWD 烧写（ST-Link V2） |
| USB 转串口模块 | **CH340**（实测最优，463768 波特率下丢包 0.3–2.5%） |
| 杜邦线 + 共地 | |

### 接线

V0.1（只读预览）：

| 摄像头 | STM32 | CH340 |
|---|---|---|
| TX | **PA10** (USART1_RX) | — |
| GND | GND | GND |
| — | **PA2** (USART2_TX) | **RX** |

- CH340 的 TX 不用接（V0.1 是单向只读）。
- ST-Link 接 SWD（3.3V / GND / SWDIO / SWCLK）。

V0.2（加控制，实验性）：

| 摄像头 | STM32 | CH340 |
|---|---|---|
| TX | PA10 | — |
| **RX** | **PA9** (USART1_TX) | — |
| GND | GND | GND |
| — | PA2 (USART2_TX) | RX |
| — | PA3 (USART2_RX) | **TX** |

- 烧 `fw/bridge_tx.c` 编出的固件：下行视频照旧，上行把 PC 在 463768 发的 AT 命令
  原样从 PA9 以 2 Mbaud 转发给摄像头。
- 用 `tools/c10_control.py` 点按钮即可控制（同一条 CH340 边看边控）。
- **注意**：控制链路目前只验证到“PC→PA3→PA9 字节完全一致”，相机是否响应
  还差 PA9→相机 RX 这根线，见 [docs/协议笔记.md §四](docs/协议笔记.md)。


## 快速开始

### 方式一：直接用 exe

下载 Release 里的 `云台摄像头预览.exe`，双击即可。
程序会自动扫串口、自动试 463768 / 500000 / 2000000 三个波特率。

前置条件：
1. STM32 已烧入 `fw/bridge.elf`（见下）
2. 摄像头、STM32、CH340 按上表接好
3. 电脑装好 CH340 驱动

### 方式二：跑源码

```powershell
pip install pyserial pillow
python tools/live_serial.py                      # 自动找口 + 自动试波特率
python tools/live_serial.py --port COM17 --baud 463768
python tools/live_serial.py --scan               # 只扫描，不进界面
python tools/live_serial.py --selftest 10        # 无界面自检 10 秒
```

需要 `ffmpeg` 在以下任一位置：环境变量 `FFMPEG`、`H:\AITTS\ffmpeg\bin\ffmpeg.exe`、或 PATH。

## 烧写固件

```powershell
# 需要 openocd + arm-none-eabi-gcc
openocd -f <你的板子.cfg> -c "program fw/bridge.elf verify reset exit"
```

桥接固件的行为（`fw/bridge.c`）：

- 时钟 64 MHz，APB1 = 32 MHz
- USART1：BRR=32 → **2 Mbaud 精确**，DMA5 循环模式写入 16 KB 环形缓冲
- USART2：PA2 复用推挽，BRR=0x45 → **463768**（运行时可改，见下）
- 主循环用**单调计数**算环形缓冲滞后量，回绕也不会误判
- 运行时可改下游波特率：SWD 写 `out_brr` 变量（`0x20000004`）立即生效

## 为什么需要桥

实测过的几条路，全部记录在此，省得后来人重复踩坑：

| 方案 | 结果 |
|---|---|
| CH340 直连 2 Mbaud | 收 19.3 / 29.3 kB/s，**丢 34%**，画面下半灰 |
| PL2303HXA 直连（驱动 3.3.11.152） | 芯片上限约 1.2 Mbaud，2 Mbaud 下只收到 7.7 kB/s 碎片 |
| STM32 经 SWD 读出 | **硬上限 22 kB/s**，实时 15 fps 不可能 |
| STM32 USB CDC | 本机电脑一直无法识别 |
| **STM32 波特率桥 + CH340 @463768** | **成功**，15 fps 完整画面 |

关键坑：桥最初的固件用 `(wpos - rpos) % RING_SIZE` 算滞后量，DMA 回绕后会把
「已覆盖一整圈」误判成「几乎没数据」，于是静默丢字节且溢出计数仍为 0 ——
表现为「上 30% 正常、下面灰」，极易误判成 CH340 丢包。改成单调计数
（`wcount` / `rcount`）后问题才消失。

## 目录结构

```
fw/bridge.c           STM32 波特率桥固件（V0.1 只读，单向）
fw/bridge.elf         V0.1 编译产物，可直接烧
fw/bridge_tx.c        V0.2 双向：视频下行 + AT 命令从 PA9 转发
fw/startup.c          V0.2 用的启动文件（多一个 USART2 中断向量）
fw/sniff.c            诊断固件：只收不发，用来验线（PA3 收到什么）
tools/live_serial.py  串口 → ffmpeg(TCP) → tkinter 实时预览
tools/c10_control.py  V0.2 预览 + 控制按钮（AT 命令）
tools/c10_probe.py    协议探针：单条命令 + 前后画面差分
tools/verify_control.py  一键验证：发命令 + 多段取最大相关性判定"动没动"
tools/cap.py          线程抓包（旧循环抓包会丢 20% 字节，勿用）
tools/map_cmds.py     逐条命令抓图，建立 P0/P90/P180 语义映射
tools/control_test.py 确定性测试：回中→向下→向上→再回中
tools/measure_bridge.py  三段丢包测量（收 / 发 / PC 收），需要 openocd telnet
docs/桥接与烧写.md    接线、烧写、计数器地址、故障排查
docs/协议笔记.md      AT 控制协议 + #TPUG 帧协议（逆向结果）
screenshots/          效果截图
```

## 已知限制

- **V0.1 只读**：不发送任何控制指令，云台姿态靠板载 IMU 自主增稳
- **V0.2 控制尚未实测生效**：命令路径已通到 PA9，但相机 RX 现接在别处，需把相机 RX 改到 PA9（详见协议笔记 §四）
- CH340 段仍有 0.3–2.5% 丢包（繁忙场景偏高），偶发单帧瑕疵，不影响观看
- 需要一块 STM32 做桥，不能一根 USB 转串口直连
- 摄像头 OSD 会显示 `No TFcard`（没插卡，不影响视频输出）

## 路线图

- [x] **V0.1** 只读实时预览
- [x] **V0.2 协议逆向**：这套相机走 **AT 文本命令**（`AT+ANGLE -P90\r\n` 等），不是云卓三轴云台的 `#TPUG` 帧；命令表见 [docs/协议笔记.md](docs/协议笔记.md)
- [x] **V0.2 固件**：双向桥 `fw/bridge_tx.c`，命令 PA3→PA9 转发已验证字节级一致
- [ ] **V0.2 收尾**：相机 RX 接到 PA9 后验证实际动作（等接线）
- [ ] V0.3 一体化：桥 + 控制 + 图形界面的单文件 exe

## 协议发现记录

见 [docs/协议笔记.md](docs/协议笔记.md)（V0.2 阶段持续更新）。

## 许可

MIT
