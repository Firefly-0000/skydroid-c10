# 云卓双轴云台相机（Skydroid C10 类）—— 视频链路 + 云台控制

把一块**未知型号的双轴云台摄像头**（引出 TX/RX 两根线，H.264 视频跑在 UART 上）接进电脑：
STM32 做速率桥，CH340 进 USB，Windows / Linux 都能实时预览并控制云台。

> 硬件是二手收购件，型号不明。经逆向确认属于云卓 RCSDK 的
> `DualAxisGimbalCamera`（串口版），控制走 **AT 文本命令**，不是 `#TPUG` 帧。

---

## 效果

| 实时预览 | 控制台（按住连续动） |
|---|---|
| ![预览](screenshots/preview-1.png) | ![控制台](screenshots/control-v02-works.png) |

- 视频：640×360 @ 15 fps，H.264 Annex B，相机侧 UART **2 Mbaud**
- 控制：AT 命令，相机侧 UART **2 Mbaud**，`P0` 低头 / `P90` 回中 / `P180` 抬头 —— **全部实测生效**

---

## 安装方位（前/后/上/下）

官方 SDK（RCSDK v1.9.2）**没有**给这台串口双轴云台提供安装方位接口
（`setGimbalAssemblyMode` 只支持 C10/C10Pro/C11~C14 的 `#TP` 云台）。
所以方位在软件里适配：GUI 右侧「安装方位」选 向前/向后/向上/向下，
自动做命令反向 + 画面翻转/旋转；另有 `p90`/`p270`（+90°/-90° 安装，命令不变只转画面）。详见 `docs/协议笔记.md` 第六节。

## 接线

**当前接法（relay，默认）**：相机 RX 接 STM32 **PA9**，CH340 TX 只接 PA3。
PC 侧全程 500 kbaud 不换挡，**按住连发时画面完全不冻结**。

**旧接法（direct）**：相机 RX 接 CH340 TX。发命令时 PC 临时切 2 Mbaud，
按住期间画面冻结、松手约 2 秒恢复。工具加 `--mode direct` 可回退。

```
  ┌─────────┐   视频 2 Mbaud    ┌──────────┐  500 kbaud   ┌────────┐
  │  相机   │ ────────────────> │  STM32   │ ───────────> │ CH340  │──> PC / Linux
  │         │  TX → PA10        │  F103    │   PA2 → RX   │        │
  │         │ <──────────────── │          │ <─────────── │        │
  └─────────┘  命令 2 Mbaud     └──────────┘  500 kbaud   └────────┘
                 PA9 → RX                       TX → PA3
```

| STM32 引脚 | 接到 | 方向 | 速率 |
|---|---|---|---|
| PA10 (USART1_RX) | 相机 TX | 视频入 | 2 Mbaud |
| PA9 (USART1_TX) | 相机 RX | 命令出 | 2 Mbaud |
| PA2 (USART2_TX) | CH340 RX | 视频出 | 500 kbaud |
| PA3 (USART2_RX) | CH340 TX | 命令入 | 500 kbaud |
| GND | 相机 GND + CH340 GND | — | — |

**关键**：相机 RX 只接 PA9，不要接 CH340 TX。

---

## 为什么中间要加 STM32

### 1. 不做中继就得每次切波特率，画面必卡

相机只认 2 Mbaud，而视频链路为避免丢包跑在 500 kbaud。若 PC 直连相机 RX，
同一个串口要来回换挡：切一次视频就断一截，ffmpeg 参考帧失效画面花掉，
必须重启解码器才能恢复 —— 这就是早期点一次按钮卡 1–2 秒的原因。

中继把**速率转换放进 STM32**：PC 侧永远 500 kbaud 匀速收发，STM32 收到命令后
用 USART1 @2 Mbaud 从 PA9 转发（中断收 + 128 字节环形缓冲，毫秒级）。
PC 不换挡、不重启解码器，画面连续。

### 2. STM32 能提速，CH340 不能

STM32 波特率 = `fCK / (16 × USARTDIV)`，写多少分频都行。本板 APB1 = 32 MHz：

| BRR | 速率 | 用途 |
|---|---|---|
| 4 | **500000** | 当前视频链路（标准速率，Linux 原生支持） |
| 1 | 2000000 | 相机视频输入 + 命令输出 |
| 16（USART1/APB2 64MHz） | 4000000 | 需要时 `cmd_brr=16` 临时切 |

而 CH340 **最高 2 Mbaud**（实测 2 Mbaud 收视频已开始丢字节），PL2303HXA 只有约 1.2 Mbaud。
所以想提速率只能靠 STM32 直接发 —— 限制永远在 USB 转串口芯片，不在 STM32。

详细原理与 Linux 部署见 [docs/Linux使用.md](docs/Linux使用.md)。

---

## 快速开始

### Windows：直接用 exe

双击 `云台控制台.exe`（Release 里下载），自动找串口、自动显示预览。云台按钮**按住就能连续动**，松手即停。启动约 4–5 秒（有启动画面提示），不用等。

### Linux：命令行（无 GUI，最轻）

```bash
sudo apt install -y python3 python3-pip ffmpeg
pip3 install pyserial pillow numpy
sudo usermod -aG dialout $USER        # 重新登录生效

python3 tools/gimbal.py --list-ports
python3 tools/gimbal.py -p /dev/ttyUSB0 mid      # 回中
python3 tools/gimbal.py -p /dev/ttyUSB0 down     # 低头
python3 tools/gimbal.py -p /dev/ttyUSB0 photo    # 拍照
```

### Linux：带界面的预览 + 控制

```bash
python3 tools/c10_control.py -p /dev/ttyUSB0
# 或
./docs/run_preview.sh /dev/ttyUSB0
```

### 自动验证控制是否生效

```bash
python3 tools/verify_control.py -p /dev/ttyUSB0
```

发命令前后各抓一段视频、算相关系数，自动判定"动没动"（<0.85 = 动了）。
实测五条命令全部通过。

---

## 波特率对照

| 固件 | 链路波特率 | 说明 |
|---|---|---|
| `fw/bridge_tx_500k.elf`（**推荐**） | **500000** | 标准速率，Windows/Linux 原生支持 |
| `fw/bridge_tx_463k.elf` | 463768 | 旧默认，非标准速率（Linux 靠 BOTHER 也能跑） |
| `fw/bridge.elf` | 463768 | V0.1 只读版（无控制） |

工具侧用 `--baud` 或环境变量 `C10_BAUD` 指定；`gimbal.py` 还支持 `C10_PORT` / `C10_MODE`。

---

## 命令表（AT 文本，`\r\n` 结尾）

| 功能 | 命令 |
|---|---|
| 抬头 | `AT+ANGLE -P180` |
| 回中 | `AT+ANGLE -P90` |
| 低头 | `AT+ANGLE -P0` |
| 俯仰向上微调 | `AT+ANGLE -X1` |
| 俯仰向下微调 | `AT+ANGLE -X0` |
| 云台校准 | `AT+ANGLE -C1` |
| 拍照 / 开录 / 停录 | `AT+AZ -p2` / `-p1` / `-p0` |
| 分辨率码率 | `AT+VIDEO -m0 -p1 -f15 -b300 -e1 -g8`（640×360 300k）等 |
| 翻转 | `AT+VIDEO -x1 -y1` / `-x0 -y0` |
| 对时 | `AT+DATE -sYYYY-MM-DD HH:MM:SS` |

映射来源：jadx 反编译 RCSDK `DualAxisGimbalCamera.java`（`AKey.TOP→P180 / MID→P90 / DOWN→P0`），已实测确认。

---

## 烧写固件

```bash
# 任意平台，装了 openocd + ST-Link
openocd -f interface/stlink.cfg -f target/stm32f1x.cfg \
        -c "program fw/bridge_tx_500k.elf verify reset exit"
```

重新编译（ARM GCC）：

```bash
T=../../runs/20261202-stm32-gimbal/fw-mine/linker.ld
arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -O2 -ffreestanding -nostdlib \
  -Wl,--gc-sections -T $T -Wl,-Map=bridge.map \
  -o bridge_tx_500k.elf bridge_tx.c startup.c
```

---

## 目录结构

```
fw/bridge_tx.c       V0.3 双向中继：视频下行 + 命令 PA3→PA9 转发（含 2/4 Mbaud 切换能力）
fw/bridge_tx_500k.elf  推荐固件（链路 500 kbaud）
fw/bridge_tx_463k.elf  旧波特率固件（463768）
fw/bridge.c          V0.1 只读桥
fw/bridge.elf        V0.1 固件
fw/sniff.c           诊断固件：只收不发，验线用
fw/startup.c         启动/向量表（含 USART2 中断）
tools/gimbal.py      Linux 友好的命令行控制（只依赖 pyserial）
tools/c10_control.py 预览 + 16 按钮 GUI（relay/direct 两种模式）
tools/live_serial.py 视频管线（串口 → ffmpeg → Tk）
tools/verify_control.py  自动验证"云台动没动"
tools/cap.py         线程抓包模块（旧循环抓包会丢 20% 字节）
tools/map_cmds.py    逐条命令抓图，建立方向映射
tools/control_test.py 确定性测试：回中→向下→向上→再回中
tools/c10_probe.py   协议探针
tools/measure_bridge.py 桥接计数器读取
docs/协议笔记.md     完整协议逆向笔记（AT 命令表 + #TPUG 对照）
docs/Linux使用.md    Linux 部署、原理、故障排查
docs/桥接与烧写.md    接线、烧写、计数器地址、故障排查
screenshots/         截图
```

---

## 已知限制

- 相机视频固定 640×360@15（`AT+VIDEO` 切 720p 的命令实测未生效，可能这版硬件不支持）
- CH340 在 500 kbaud 下丢包 0.3–2.5%，偶发单帧块状伪影，不影响观看
- 界面为 Tk，Linux 需要 `python3-tk`
- Windows exe 是 PyInstaller 打包的 Python，体积约 30 MB

---

## 路线图

- [x] 视频链路打通（2 Mbaud → 500 kbaud → USB）
- [x] 协议逆向（AT 命令全表 + 波特率定位）
- [x] 云台控制实测生效（P0/P90/P180/X1/X0）
- [x] 双向中继固件（PC 侧不切波特率）
- [x] Linux 命令行 + GUI 支持
- [ ] 720p 输出可行性（待验证硬件是否支持）

---

## 协议发现记录

见 [docs/协议笔记.md](docs/协议笔记.md)，包含：

- AT 命令全表（含来源：RCSDK 反编译）
- `#TPUG` 帧协议对照（同厂三轴云台用，本机不适用）
- 五个踩坑记录：命令波特率 ≠ 视频波特率、坏帧误判"动了"、抓包丢 20% 字节、
  切波特率后解码器卡死、方向映射标反

## License

MIT
