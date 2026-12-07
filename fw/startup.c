/* 最小启动文件：向量表 + Reset_Handler（本 run 专用，比原版多出 USART2 中断槽） */
#include <stdint.h>

extern uint32_t _estack;
extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss;
extern void reset_handler(void);
extern void SysTick_Handler(void);
extern void TIM4_IRQHandler(void);
extern void USB_LP_CAN1_RX0_IRQHandler(void);   /* IRQ20 */
extern void USART2_IRQHandler(void);            /* IRQ38 */

void default_handler(void) { for (;;) { } }

__attribute__((section(".isr_vector"), used))
const void *vector_table[] = {
    &_estack,
    (void *)reset_handler,
    (void *)default_handler,   /* NMI */
    (void *)default_handler,   /* HardFault */
    (void *)default_handler,   /* MemManage */
    (void *)default_handler,   /* BusFault */
    (void *)default_handler,   /* UsageFault */
    0, 0, 0, 0,
    (void *)default_handler,   /* SVCall */
    (void *)default_handler,   /* DebugMon */
    0,
    (void *)default_handler,   /* PendSV */
    (void *)SysTick_Handler,   /* SysTick */
    /* IRQ 0..19 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 0-3 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 4-7 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 8-11 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 12-15 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 16-19 */
    (void *)USB_LP_CAN1_RX0_IRQHandler,   /* 20 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler,                          /* 21-23 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 24-27 */
    (void *)default_handler, (void *)default_handler,                                                  /* 28-29 */
    (void *)TIM4_IRQHandler,   /* 30 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler, (void *)default_handler, /* 31-34 */
    (void *)default_handler, (void *)default_handler, (void *)default_handler,                          /* 35-37 */
    (void *)USART2_IRQHandler  /* 38 */
};

extern void main_entry(void);

void reset_handler(void)
{
    uint32_t *src = &_sidata, *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main_entry();
}
