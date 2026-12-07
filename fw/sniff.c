/* C10 控制线嗅探固件（诊断用）
 *
 * 目的：验证 CH340 TX → C10 RX 这条线是否真的接到了 STM32 PA3 (USART2_RX)。
 * 做法：USART2 只收不发，把收到的字节存进 sniff_buf，SWD 读出来看。
 *
 * 变量地址（用 arm-none-eabi-nm 查）：
 *   sniff_brr    下游波特率（BRR 值，默认 0x116 = 115200）
 *   sniff_count  收到的字节数
 *   sniff_err    USART 错误位（bit0=ORE bit1=FE bit2=NE bit3=PE）
 *   sniff_buf[]  收到的原始字节
 */

typedef unsigned int   uint32_t;
typedef unsigned short uint16_t;
typedef unsigned char  uint8_t;

#define PERIPH_BASE   0x40000000u
#define APB1_BASE     (PERIPH_BASE)
#define APB2_BASE     (PERIPH_BASE + 0x00010000u)
#define AHBPERIPH     (PERIPH_BASE + 0x00020000u)

#define USART1_BASE   (APB2_BASE + 0x3800u)
#define USART2_BASE   (APB1_BASE + 0x4400u)
#define RCC_BASE      (AHBPERIPH + 0x1000u)
#define GPIOA_BASE    (APB2_BASE + 0x0800u)
#define FLASH_ACR     (*(volatile uint32_t *)(AHBPERIPH + 0x2000u + 0x00u))

#define USART2_SR     (*(volatile uint32_t *)(USART2_BASE + 0x00u))
#define USART2_DR     (*(volatile uint32_t *)(USART2_BASE + 0x04u))
#define USART2_BRR    (*(volatile uint32_t *)(USART2_BASE + 0x08u))
#define USART2_CR1    (*(volatile uint32_t *)(USART2_BASE + 0x0Cu))

#define RCC_CR        (*(volatile uint32_t *)(RCC_BASE + 0x00u))
#define RCC_CFGR      (*(volatile uint32_t *)(RCC_BASE + 0x04u))
#define RCC_APB2ENR   (*(volatile uint32_t *)(RCC_BASE + 0x18u))
#define RCC_APB1ENR   (*(volatile uint32_t *)(RCC_BASE + 0x1Cu))

#define GPIOA_CRL     (*(volatile uint32_t *)(GPIOA_BASE + 0x00u))

/* 115200 @ APB1=32MHz: 32e6/(16*115200)=17.3606 → 17+6/16=17.375 → 0x116 */
volatile uint32_t sniff_brr   = 0x116u;
volatile uint32_t sniff_count = 0;
volatile uint32_t sniff_err   = 0;
volatile uint8_t  sniff_buf[512];

static void clock64(void)
{
    RCC_CR |= (1u << 16);                       /* HSEON */
    while (!(RCC_CR & (1u << 17))) { }          /* HSERDY */
    FLASH_ACR = 0x12;                           /* 2 wait state + prefetch */
    RCC_CFGR = (RCC_CFGR & ~((0xFu << 18) | (1u << 16))) | (0xEu << 18);
    /* APB1 = HCLK/2 = 32 MHz（PPRE1=0b100），APB2 = 64 MHz */
    RCC_CFGR = (RCC_CFGR & ~(0x7u << 8)) | (0x4u << 8);
    RCC_CR |= (1u << 24);                       /* PLLON */
    while (!(RCC_CR & (1u << 25))) { }          /* PLLRDY */
    RCC_CFGR = (RCC_CFGR & ~0x3u) | 0x2u;       /* SW = PLL */
    while ((RCC_CFGR & 0xCu) != 0x8u) { }       /* SWS = PLL */
}

/* 启动文件里向量表需要的空中断处理 */
void SysTick_Handler(void) { }
void TIM4_IRQHandler(void) { }
void USB_LP_CAN1_RX0_IRQHandler(void) { }

void main_entry(void)
{
    clock64();
    RCC_APB2ENR |= (1u << 2);                   /* GPIOA */
    RCC_APB1ENR |= (1u << 17);                  /* USART2 */

    /* PA3 = USART2_RX，浮空输入（CNF=01, MODE=00） */
    GPIOA_CRL = (GPIOA_CRL & ~(0xFu << 12)) | (0x4u << 12);

    USART2_BRR = sniff_brr;
    USART2_CR1 = (1u << 13) | (1u << 3) | (1u << 2);   /* UE, TE, RE */

    for (;;) {
        uint32_t sr = USART2_SR;
        if (sr & 0x0Fu) {                        /* PE FE NE ORE */
            sniff_err |= (sr & 0x0Fu);
        }
        if (sr & (1u << 5)) {                    /* RXNE */
            uint8_t b = (uint8_t)(USART2_DR & 0xFFu);
            if (sniff_count < sizeof(sniff_buf)) {
                sniff_buf[sniff_count] = b;
            }
            sniff_count++;
        }
    }
}
