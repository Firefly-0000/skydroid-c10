/* bridge_tx.c —— 波特率桥 v4：视频下行 + 控制上行
 *
 * 视频通路（与 v3 相同，已验证）：
 *   摄像头 TX ──2 Mbaud──> PA10 (USART1_RX) ──DMA5 循环──> ring ──PA2 (USART2_TX)──463768──> CH340 ──> PC
 *
 * 控制通路（新增）：
 *   PC ──463768──> CH340 TX ──> PA3 (USART2_RX) ──本固件转发──> PA9 (USART1_TX) ──2 Mbaud──> C10 RX
 *
 * 接法要求：C10 的 RX 线接到 PA9（USART1_TX）。PA3 保留作监听口。
 * 命令格式（云卓/拓扑联创 串口双轴云台相机）：
 *   AT+ANGLE -P90\r\n      俯仰到 90°
 *   AT+ANGLE -P0\r\n       俯仰到 0°
 *   AT+AZ -p0/-p1/-p2\r\n  停止录像/开始录像/拍照
 *   AT+VIDEO -m0 -p1 -f15 -b300 -e1 -g8\r\n   640x360@15
 *
 * 可观测变量（SWD 可读）：
 *   rx_total      USART1 收到的视频字节
 *   tx_total      发给 CH340 的视频字节
 *   drop_total    环形缓冲溢出丢弃
 *   err_flags     USART1_SR 低 4 位
 *   out_brr       下游波特率（可运行中改写）
 *   cmd_rx_total  PA3 收到的命令字节数
 *   cmd_tx_total  已从 PA9 转出的命令字节数
 *   cmd_last      最后一个命令字节
 */
#include <stdint.h>

#define REG(a) (*(volatile uint32_t *)(a))

#define RCC_CR      REG(0x40021000)
#define RCC_CFGR    REG(0x40021004)
#define RCC_APB2ENR REG(0x40021018)
#define RCC_APB1ENR REG(0x4002101C)
#define RCC_AHBENR  REG(0x40021014)
#define FLASH_ACR   REG(0x40022000)
#define GPIOA_CRL   REG(0x40010800)
#define GPIOA_CRH   REG(0x40010804)
#define GPIOC_CRH   REG(0x40011004)
#define GPIOC_ODR   REG(0x4001100C)

#define USART1_SR   REG(0x40013800)
#define USART1_DR   REG(0x40013804)
#define USART1_BRR  REG(0x40013808)
#define USART1_CR1  REG(0x4001380C)
#define USART1_CR3  REG(0x40013814)

#define USART2_SR   REG(0x40004400)
#define USART2_DR   REG(0x40004404)
#define USART2_BRR  REG(0x40004408)
#define USART2_CR1  REG(0x4000440C)

#define DMA5_CCR    REG(0x40020058)
#define DMA5_CNDTR  REG(0x4002005C)
#define DMA5_CPAR   REG(0x40020060)
#define DMA5_CMAR   REG(0x40020064)

#define RING_SIZE 16384u
#define GUARD     1024u
#define CMD_RING  128u

#define BRR_463768 0x45u
/* APB1 = 32 MHz，标准速率都是整数分频：
 *   500000 -> BRR 4      (32e6 / (16*4)   = 500000，精确、Linux/Windows 通用)
 *   463768 -> BRR 0x45   (旧默认，非标准速率)
 * 中继模式下 PC 侧全场只用一个波特率，选标准速率最省事。 */
#define BRR_500000 4u

/* 编译时可覆盖：-DDEFAULT_OUT_BRR=0x45 生成旧的 463768 版本 */
#ifndef DEFAULT_OUT_BRR
#define DEFAULT_OUT_BRR BRR_500000
#endif

volatile uint32_t clk_status   = 0;
volatile uint32_t rx_total     = 0;
volatile uint32_t tx_total     = 0;
volatile uint32_t drop_total   = 0;
volatile uint32_t err_flags    = 0;
volatile uint32_t out_brr      = DEFAULT_OUT_BRR;
volatile uint32_t cur_brr      = DEFAULT_OUT_BRR;
volatile uint32_t test_mode    = 0;
volatile uint32_t cmd_rx_total = 0;
volatile uint32_t cmd_tx_total = 0;
volatile uint32_t cmd_last     = 0;
/* cmd_brr: 0 = 命令走 USART1 默认 2 Mbaud（与视频同速，零副作用）
 *          16 = 临时把 USART1 切到 4 Mbaud 发命令，发完切回（画面会花 1 秒）
 *          其它值同理：BRR = 64MHz / (16 * 波特率) */
volatile uint32_t cmd_brr      = 0;
volatile uint8_t  ring[RING_SIZE];
volatile uint8_t  cmd_ring[CMD_RING];
volatile uint32_t cmd_head   = 0;      /* ISR 写 */
volatile uint32_t cmd_tail   = 0;      /* 主循环写 */

#define NVIC_ISER1 REG(0xE000E104)

static void clock64(void)
{
    FLASH_ACR = 0x12;
    RCC_CR |= 1u;
    while (!(RCC_CR & (1u << 1))) { }
    RCC_CFGR = (RCC_CFGR & ~((0xFu << 18) | (1u << 16))) | (0xEu << 18);
    RCC_CFGR = (RCC_CFGR & ~(0x7u << 8)) | (0x4u << 8);
    RCC_CR |= (1u << 24);
    uint32_t g = 0;
    while (!(RCC_CR & (1u << 25))) { if (++g > 300000u) { clk_status |= 4; break; } }
    if (!(clk_status & 4)) {
        clk_status |= 1;
        RCC_CFGR = (RCC_CFGR & ~0x3u) | 0x2u;
        g = 0;
        while (((RCC_CFGR >> 2) & 0x3u) != 0x2u) { if (++g > 300000u) break; }
        clk_status |= 2;
    }
}

void main_entry(void)
{
    clock64();

    RCC_APB2ENR |= (1u << 2) | (1u << 4) | (1u << 14);
    RCC_APB1ENR |= (1u << 17);
    RCC_AHBENR  |= (1u << 0);

    /* PA2 = USART2_TX，PA3 = USART2_RX（浮空输入），PA9 = USART1_TX，PA10 = USART1_RX */
    GPIOA_CRL = (GPIOA_CRL & ~0x0000FF00u) | 0x00004B00u;
    GPIOA_CRH = (GPIOA_CRH & ~0x00000FF0u) | 0x000004B0u;
    GPIOC_CRH = (GPIOC_CRH & ~(0xFu << 20)) | (0x2u << 20);

    /* USART1：2 Mbaud，收（DMA）+ 发（命令转发到 C10） */
    USART1_CR1 = 0;
    USART1_CR3 = 0;
    DMA5_CCR   = 0;
    USART1_BRR = 32;
    DMA5_CNDTR = RING_SIZE;
    DMA5_CPAR  = 0x40013804;
    DMA5_CMAR  = (uint32_t)ring;
    DMA5_CCR   = 0x000000A1;
    USART1_CR3 = (1u << 6);
    USART1_CR1 = (1u << 13) | (1u << 3) | (1u << 2);   /* UE | TE | RE */

    /* USART2：463768 收视频下发、同时收 PC 命令（命令走中断，防 ORE 丢字节） */
    USART2_CR1 = 0;
    USART2_BRR = cur_brr;
    USART2_CR1 = (1u << 13) | (1u << 3) | (1u << 2) | (1u << 5);   /* UE|TE|RE|RXNEIE */
    NVIC_ISER1 = (1u << 6);                                        /* IRQ38 = USART2 */

    uint32_t rpos = 0, last_wpos = 0, wcount = 0, rcount = 0;

    for (;;) {
        if (out_brr && out_brr != cur_brr) {
            cur_brr = out_brr;
            USART2_BRR = cur_brr;
        }

        /* ---- 备选：命令需要非 2 Mbaud 时，临时切 USART1 波特率发完再切回 ---- */
        if (cmd_brr && cmd_brr != 32u && cmd_tail != cmd_head) {
            /* 丢掉此刻积压的视频（切换期间收到的是垃圾） */
            uint32_t wp = (RING_SIZE - DMA5_CNDTR) % RING_SIZE;
            wcount += (wp + RING_SIZE - last_wpos) % RING_SIZE;
            rx_total = wcount;
            last_wpos = wp;
            rpos = wp;
            rcount = wcount;

            USART1_BRR = cmd_brr;
            while (cmd_tail != cmd_head) {
                while (!(USART1_SR & (1u << 7))) { }
                USART1_DR = cmd_ring[cmd_tail & (CMD_RING - 1)];
                cmd_tail++;
                cmd_tx_total++;
            }
            while (!(USART1_SR & (1u << 6))) { }    /* 等 TC */
            USART1_BRR = 32;

            /* 再丢一次，扔掉花屏字节 */
            wp = (RING_SIZE - DMA5_CNDTR) % RING_SIZE;
            wcount += (wp + RING_SIZE - last_wpos) % RING_SIZE;
            rx_total = wcount;
            last_wpos = wp;
            rpos = wp;
            rcount = wcount;
        }

        /* ---- 视频：USART1 RX -> USART2 TX ---- */
        uint32_t wpos = RING_SIZE - DMA5_CNDTR;
        if (wpos >= RING_SIZE) { wpos = RING_SIZE - 1; }

        uint32_t d = (wpos + RING_SIZE - last_wpos) % RING_SIZE;
        wcount += d;
        rx_total = wcount;
        last_wpos = wpos;

        uint32_t lag = wcount - rcount;
        if (lag > RING_SIZE - GUARD) {
            uint32_t skip = lag - (RING_SIZE - GUARD);
            rpos = (rpos + skip) % RING_SIZE;
            rcount += skip;
            drop_total += skip;
        }

        while (rcount < wcount) {
            while (!(USART2_SR & (1u << 7))) { }
            USART2_DR = ring[rpos];
            rpos++;
            if (rpos >= RING_SIZE) { rpos = 0; }
            rcount++;
            tx_total++;
        }

        err_flags = USART1_SR & 0x0Fu;

        /* ---- 命令：ISR 收到 cmd_ring，主循环从 PA9 转出 ---- */
        while (cmd_tail != cmd_head) {
            if (!(USART1_SR & (1u << 7))) { break; }  /* TXE 未空，先回去处理视频 */
            USART1_DR = cmd_ring[cmd_tail & (CMD_RING - 1)];
            cmd_tail++;
            cmd_tx_total++;
        }

        if (test_mode) {
            static uint32_t pat = 0;
            while (USART2_SR & (1u << 7)) {
                USART2_DR = (uint8_t)(pat & 0xFFu);
                pat++;
                tx_total++;
                if ((tx_total & 0x3FFu) == 0) { break; }
            }
        }

        GPIOC_ODR ^= (1u << 13);
    }
}

void USART2_IRQHandler(void)
{
    uint32_t sr = USART2_SR;
    if (sr & (1u << 5)) {                       /* RXNE */
        uint8_t b = (uint8_t)(USART2_DR & 0xFFu);
        cmd_last = b;
        cmd_rx_total++;
        if (((cmd_head - cmd_tail) & (CMD_RING - 1)) != (CMD_RING - 1)) {
            cmd_ring[cmd_head & (CMD_RING - 1)] = b;
            cmd_head++;
        }
    }
    if (sr & (1u << 3)) { (void)USART2_DR; }    /* ORE：读 DR 清除 */
}

void SysTick_Handler(void) { }
void TIM4_IRQHandler(void) { }
void USB_LP_CAN1_RX0_IRQHandler(void) { }
