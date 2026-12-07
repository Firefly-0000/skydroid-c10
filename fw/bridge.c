/* bridge.c —— 波特率桥：USART1 RX 2 Mbaud → USART2 TX 460800
 *
 * 为什么需要：CH340 在 2 Mbaud 的帧突发下内部 FIFO 溢出，丢 31–34% 字节
 * （实测 19.3 kB/s，基准 29.3 kB/s）。把线路速率降到 460800 后，同样 29 kB/s
 * 的数据摊到 46 kB/s 的线速上，CH340 的突发压力降到 1/4，就能跟上。
 *
 * 数据通路：
 *   摄像头 TX ──2 Mbaud──> PA10 (USART1_RX) ──DMA5 循环──> ring[16384]
 *   ring ──主循环 TXE 轮询──> PA2 (USART2_TX) ──460800──> CH340 RX ──> PC
 *
 * 可观测变量（SWD 可读，地址见 build/bridge.map）：
 *   rx_total   已从 USART1 收到的字节数
 *   tx_total   已发给 USART2 的字节数
 *   drop_total 环形缓冲满而丢弃的字节数
 *   err_flags  USART1_SR 低 4 位（PE/FE/NE/ORE）
 *   out_brr    下游波特率寄存器值，运行中可改写（0 表示不改）
 *   cur_brr    当前实际使用值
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
#define GUARD     1024u            /* 剩余不足这么多就认为快溢出 */

/* 460800 @ APB1=32MHz（PPRE1=/2）: 32e6/(16*460800)=4.3403 → 4.3125 → 0x45 */
#define BRR_460800 0x45u
/* 921600 @ APB1=32MHz: 2.1701 → 2.1875 → 0x23 */
#define BRR_921600 0x23u

volatile uint32_t clk_status = 0;
volatile uint32_t rx_total   = 0;
volatile uint32_t tx_total   = 0;
volatile uint32_t drop_total = 0;
volatile uint32_t err_flags  = 0;
volatile uint32_t out_brr    = BRR_460800;
volatile uint32_t cur_brr    = BRR_460800;
volatile uint32_t test_mode  = 0;      /* 非 0：不转发，改发 0..255 递增测试序列 */
volatile uint8_t  ring[RING_SIZE];

static void clock64(void)
{
    FLASH_ACR = 0x12;
    RCC_CR |= 1u;
    while (!(RCC_CR & (1u << 1))) { }
    RCC_CFGR = (RCC_CFGR & ~((0xFu << 18) | (1u << 16))) | (0xEu << 18);
    /* APB1 = HCLK/2 = 32 MHz（F103 的 APB1 上限 36 MHz；64 MHz 超规格，
       USART2 挂在 APB1 上会带误码）。APB2 保持 /1 = 64 MHz。 */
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

    /* 时钟门控：GPIOA / GPIOC（APB2），USART1（APB2），USART2（APB1），DMA1（AHB） */
    RCC_APB2ENR |= (1u << 2) | (1u << 4) | (1u << 14);
    RCC_APB1ENR |= (1u << 17);          /* USART2EN */
    RCC_AHBENR  |= (1u << 0);

    /* PA2 = USART2_TX（复用推挽 50MHz）；PA9/PA10 = USART1_TX/RX */
    GPIOA_CRL = (GPIOA_CRL & ~0x00000F00u) | 0x00000B00u;
    GPIOA_CRH = (GPIOA_CRH & ~0x00000FF0u) | 0x000004B0u;
    GPIOC_CRH = (GPIOC_CRH & ~(0xFu << 20)) | (0x2u << 20);   /* PC13 推挽输出 */

    /* --- USART1：2 Mbaud 收，DMA5 循环 --- */
    USART1_CR1 = 0;
    USART1_CR3 = 0;
    DMA5_CCR   = 0;
    USART1_BRR = 32;                     /* 64MHz / 32 = 2 Mbaud */
    DMA5_CNDTR = RING_SIZE;
    DMA5_CPAR  = 0x40013804;             /* USART1_DR */
    DMA5_CMAR  = (uint32_t)ring;
    DMA5_CCR   = 0x000000A1;             /* EN | CIRC | MINC */
    USART1_CR3 = (1u << 6);              /* DMAR */
    USART1_CR1 = (1u << 13) | (1u << 2); /* UE | RE */

    /* --- USART2：460800 发 --- */
    USART2_CR1 = 0;
    USART2_BRR = cur_brr;
    USART2_CR1 = (1u << 13) | (1u << 3); /* UE | TE */

    uint32_t rpos = 0;
    uint32_t last_wpos = 0;
    uint32_t wcount = 0;      /* DMA 累计写入字节数（单调递增） */
    uint32_t rcount = 0;      /* 已转发字节数（单调递增） */
    for (;;) {
        if (out_brr && out_brr != cur_brr) {
            cur_brr = out_brr;
            USART2_BRR = cur_brr;
        }

        uint32_t wpos = RING_SIZE - DMA5_CNDTR;   /* DMA 写指针 0..RING_SIZE-1 */
        if (wpos >= RING_SIZE) { wpos = RING_SIZE - 1; }

        /* 累计写入量（单调），同时得到 rx_total */
        uint32_t d = (wpos + RING_SIZE - last_wpos) % RING_SIZE;
        wcount += d;
        rx_total = wcount;
        last_wpos = wpos;

        /* 真正的滞后量：用单调计数算，回绕也不会误判 */
        uint32_t lag = wcount - rcount;
        if (lag > RING_SIZE - GUARD) {
            uint32_t skip = lag - (RING_SIZE - GUARD);
            rpos = (rpos + skip) % RING_SIZE;
            rcount += skip;
            drop_total += skip;
        }

        while (rcount < wcount) {
            while (!(USART2_SR & (1u << 7))) { }   /* TXE */
            USART2_DR = ring[rpos];
            rpos++;
            if (rpos >= RING_SIZE) { rpos = 0; }
            rcount++;
            tx_total++;
        }

        err_flags = USART1_SR & 0x0Fu;

        if (test_mode) {
            /* 测试模式：以 TXE 允许的最快速度发 0..255 递增序列，用于精确测链路丢包 */
            static uint32_t pat = 0;
            while (USART2_SR & (1u << 7)) {
                USART2_DR = (uint8_t)(pat & 0xFFu);
                pat++;
                tx_total++;
                if ((tx_total & 0x3FFu) == 0) { break; }   /* 定期回来查 test_mode */
            }
        }

        GPIOC_ODR ^= (1u << 13);
    }
}

void SysTick_Handler(void) { }
void TIM4_IRQHandler(void) { }
void USB_LP_CAN1_RX0_IRQHandler(void) { }
