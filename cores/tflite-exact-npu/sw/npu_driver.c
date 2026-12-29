/*
 * NOT RUN — 尚未執行（需在 Vivado host 的 Zynq 板上驗證）. Bare-metal driver skeleton.
 * Loads the compiler's images (wsram.hex / psram.hex / desc.hex converted to C arrays)
 * through the AXI4-Lite indirect memory window of docs/spec.md section 7.
 * The register sequence is the same one tb/verilator/ drives in simulation.
 */
#include <stdint.h>

#define NPU_BASE 0x43C00000u /* adjust to the block design address */
#define REG(off) (*(volatile uint32_t *)(NPU_BASE + (off)))

enum {
    CTRL = 0x00, STATUS = 0x04, IRQ = 0x08, NUM_LAYERS = 0x0C, MEM_SEL = 0x10, MEM_ADDR = 0x14,
    MEM_WDATA0 = 0x18, MEM_WDATA1 = 0x1C, MEM_WDATA2 = 0x20, MEM_WDATA3 = 0x24,
    MEM_RDATA0 = 0x28, MEM_RDATA1 = 0x2C, MEM_RDATA2 = 0x30, MEM_RDATA3 = 0x34,
    PERF_TOTAL = 0x40, PERF_MAC_ACTIVE = 0x44, PERF_WLOAD_STALL = 0x48, PERF_PPU = 0x4C,
    PERF_POOL = 0x50, IMG_COUNT = 0x54, PERF_LAYER0 = 0x80
};
enum { SEL_WSRAM = 0, SEL_PSRAM = 1, SEL_DESC = 2, SEL_ASRAM_A = 3, SEL_ASRAM_B = 4 };
#define CTRL_RUN 1u
#define CTRL_SOFT_RESET 2u
#define CTRL_IRQ_EN 4u
#define STATUS_BUSY 1u
#define STATUS_DONE 2u
#define STATUS_ERROR 4u

/* words are given as 4 x 32-bit little-endian chunks (unused upper chunks = 0) */
static void npu_write_mem(uint32_t sel, const uint32_t (*words)[4], uint32_t n)
{
    REG(MEM_SEL) = sel;
    REG(MEM_ADDR) = 0;
    for (uint32_t i = 0; i < n; i++) {
        REG(MEM_WDATA3) = words[i][3];
        REG(MEM_WDATA2) = words[i][2];
        REG(MEM_WDATA1) = words[i][1];
        REG(MEM_WDATA0) = words[i][0]; /* commits and auto-increments */
    }
}

int npu_load_program(const uint32_t (*wsram)[4], uint32_t nw, const uint32_t (*psram)[4], uint32_t np,
                     const uint32_t (*desc)[4], uint32_t nd)
{
    REG(CTRL) = 0; /* stop; programs can be swapped without reset */
    while (REG(STATUS) & STATUS_BUSY) { }
    npu_write_mem(SEL_WSRAM, wsram, nw);
    npu_write_mem(SEL_PSRAM, psram, np);
    npu_write_mem(SEL_DESC, desc, nd);
    REG(NUM_LAYERS) = nd;
    if (REG(STATUS) & STATUS_ERROR) return -1;
    REG(CTRL) = CTRL_RUN | CTRL_IRQ_EN; /* images now flow via AXI DMA MM2S -> s_axis_img */
    return 0;
}

uint32_t npu_layer_cycles(int layer) { return REG(PERF_LAYER0 + 4u * (uint32_t)layer); }
