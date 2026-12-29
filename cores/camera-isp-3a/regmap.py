#!/usr/bin/env python3
"""Single source of truth for the AXI4-Lite register map.

python3 regmap.py  ->  rtl/isp_regs.svh  (SV localparams: addresses, resets)
                       golden/regmap_gen.py (Python dict)
                       docs/regmap.md     (Markdown table)
                       sw/isp_regs.h      (C header, optional)

Access: RW = read/write, shadowed (latched into the datapath at the SOF of the
next accepted frame); RO = read-only; W1C = sticky, write-1-to-clear;
WO_PULSE = self-clearing; LUT = gamma table port.
"""
from __future__ import annotations

import os
import sys

# name: (offset, access, width, reset, description)
REGS = {
    "ID":            (0x000, "RO", 32, 0x49535033, "Constant 'ISP3'"),
    "VERSION":       (0x004, "RO", 32, 0x00010000, "Major.minor.patch = 1.0.0"),
    "CTRL":          (0x008, "RW", 32, 0x00000001,
                      "[0] enable (accept new frames), [1] soft_reset (self-clearing pulse: flushes the datapath for 32 cycles; "
                      "a frame in flight is aborted, see STATUS[5]; the m_axis output buffer, the counters, STATUS and "
                      "the register file are NOT reset, so beats already on m_axis complete their handshake), "
                      "[8] bypass_blc, [9] bypass_dpc, [10] bypass_wb, [11] bypass_demosaic, "
                      "[12] bypass_ccm, [13] bypass_gamma, [14] bypass_csc, [15] bypass_lsc"),
    "WIDTH":         (0x00C, "RW", 12, 64, "Active pixels per line, 2..2048"),
    "HEIGHT":        (0x010, "RW", 12, 48, "Active lines per frame, 2..2048"),
    "RAW_BITS":      (0x014, "RW", 4, 12, "10: TDATA[9:0] is used (shifted left by 2); any other value (0-9, 11-15) is treated as 12: "
                                          "TDATA[11:0] is used. The register reads back the value written"),
    "CFA_PHASE":     (0x018, "RW", 2, 0, "0 RGGB, 1 GRBG, 2 GBRG, 3 BGGR"),
    "DPC_T":         (0x01C, "RW", 12, 256, "DPC threshold (u12 domain)"),
    "BL0":           (0x020, "RW", 12, 0, "Black level, CFA position (y&1,x&1)=(0,0), RAW units"),
    "BL1":           (0x024, "RW", 12, 0, "Black level, position (0,1)"),
    "BL2":           (0x028, "RW", 12, 0, "Black level, position (1,0)"),
    "BL3":           (0x02C, "RW", 12, 0, "Black level, position (1,1)"),
    "WB_GAIN_R":     (0x030, "RW", 12, 256, "u4.8 gain for R"),
    "WB_GAIN_G":     (0x034, "RW", 12, 256, "u4.8 gain for Gr and Gb"),
    "WB_GAIN_B":     (0x038, "RW", 12, 256, "u4.8 gain for B"),
    "DEMOSAIC_MODE": (0x03C, "RW", 1, 0, "0 Malvar-He-Cutler, 1 bilinear (OpenCV-exact interior)"),
    "CCM0":          (0x040, "RW", 16, 1024, "s16 Q10, c00 (R from R)"),
    "CCM1":          (0x044, "RW", 16, 0, "c01 (R from G)"),
    "CCM2":          (0x048, "RW", 16, 0, "c02 (R from B)"),
    "CCM3":          (0x04C, "RW", 16, 0, "c10"),
    "CCM4":          (0x050, "RW", 16, 1024, "c11"),
    "CCM5":          (0x054, "RW", 16, 0, "c12"),
    "CCM6":          (0x058, "RW", 16, 0, "c20"),
    "CCM7":          (0x05C, "RW", 16, 0, "c21"),
    "CCM8":          (0x060, "RW", 16, 1024, "c22"),
    "GAMMA_SEL":     (0x064, "LUT", 2, 0, "Gamma table select 0 R, 1 G, 2 B; 3 = no table (GAMMA_DATA writes ignored, ADDR not incremented, reads 0). Not shadowed"),
    "GAMMA_ADDR":    (0x068, "LUT", 12, 0, "Gamma table address (auto-increments on GAMMA_DATA write)"),
    "GAMMA_DATA":    (0x06C, "LUT", 8, 0, "Write: LUT[SEL][ADDR] <= data, ADDR++. Read: LUT[SEL][ADDR]. "
                                         "NOT shadowed (documented limitation): a write takes effect immediately, so pixels "
                                         "of a frame in flight that read that entry after the write use the new value "
                                         "(each entry switches once, in raster order); every later frame uses the new "
                                         "table. Firmware should write between frames"),
    "CSC_MODE":      (0x070, "RW", 2, 0, "0 BT.601 full-range YCbCr 4:4:4, 1 RGB pass-through, "
                                         "2 YCbCr 4:2:2 (co-sited chroma: {0, Cb|Cr, Y}, Cb on even x), 3 = 0"),
    "AWB_DARK_THR":  (0x074, "RW", 12, 64, "Statistics include v only if DARK < v < SAT"),
    "AWB_SAT_THR":   (0x078, "RW", 12, 4000, "Statistics saturation threshold"),
    "STATUS":        (0x080, "W1C", 32, 0,
                      "[0] early_eol, [1] late_eol, [2] missing_sof, [3] mid_sof, [4] stats_overrun, "
                      "[5] soft_abort (a soft reset hit a frame in flight; sticky W1C); [8] in_frame (live RO); "
                      "[9] stats_ready (W1C = firmware ack). At the last pixel of a non-aborted frame: if "
                      "stats_ready=0, or a W1C ack of stats_ready takes effect in the same clock cycle, the new "
                      "statistics are copied to the visible AWB bank and stats_ready is set (set wins over the "
                      "ack); otherwise (stats_ready still 1) the visible bank stays frozen, the new frame's "
                      "statistics are discarded and stats_overrun is set. So the AWB_* registers never change "
                      "while stats_ready=1 (no torn reads)"),
    "FRAMES_IN":     (0x084, "RO", 32, 0, "Frames started (SOF accepted)"),
    "FRAMES_OUT":    (0x088, "RO", 32, 0, "Complete frames emitted on m_axis"),
    "FRAMES_DROPPED": (0x08C, "RO", 32, 0, "Frames aborted: framing errors (frame_guard) + soft resets that hit a frame in flight (STATUS[5])"),
    "ERRORS":        (0x090, "RO", 32, 0, "Framing error events"),
    "CYCLES":        (0x094, "RO", 32, 0, "Free-running clock counter"),
    "AWB_SUM_R_LO":  (0x0A0, "RO", 32, 0, "R sum [31:0]"),
    "AWB_SUM_R_HI":  (0x0A4, "RO", 4, 0, "R sum [35:32]"),
    "AWB_SUM_G_LO":  (0x0A8, "RO", 32, 0, "G (Gr+Gb) sum [31:0]"),
    "AWB_SUM_G_HI":  (0x0AC, "RO", 4, 0, "G sum [35:32]"),
    "AWB_SUM_B_LO":  (0x0B0, "RO", 32, 0, "B sum [31:0]"),
    "AWB_SUM_B_HI":  (0x0B4, "RO", 4, 0, "B sum [35:32]"),
    "AWB_CNT_R":     (0x0B8, "RO", 22, 0, "R count"),
    "AWB_CNT_G":     (0x0BC, "RO", 22, 0, "G count"),
    "AWB_CNT_B":     (0x0C0, "RO", 22, 0, "B count"),
    "AE_HIST_IDX":   (0x0C4, "LUT", 6, 0, "AE histogram bin index for AE_HIST_DATA (not shadowed)"),
    "AE_HIST_DATA":  (0x0C8, "RO", 23, 0, "AE 64-bin luma histogram, bin AE_HIST_IDX: number of pixels with "
                                         "Y>>2 == idx (BT.601 Y of the gamma output) in the published frame. "
                                         "Published, frozen and discarded together with the AWB statistics "
                                         "(STATUS.stats_ready hand-shake)"),
    "LSC_CX":        (0x0CC, "RW", 12, 0, "Lens-shading centre x (pixels)"),
    "LSC_CY":        (0x0D0, "RW", 12, 0, "Lens-shading centre y (pixels)"),
    "LSC_K0":        (0x0D4, "RW", 12, 0, "Lens-shading radial coefficient, CFA position (0,0): "
                                         "g = min(4095, 1024 + (K * r^2 >> 16)) (u2.10); 0 = identity"),
    "LSC_K1":        (0x0D8, "RW", 12, 0, "LSC coefficient, position (0,1)"),
    "LSC_K2":        (0x0DC, "RW", 12, 0, "LSC coefficient, position (1,0)"),
    "LSC_K3":        (0x0E0, "RW", 12, 0, "LSC coefficient, position (1,1)"),
    "X_OFFSET":      (0x0E4, "RW", 12, 0, "Global column of this core's first column (2 px/clk stripes; even). "
                                         "Used by LSC (x = local x + X_OFFSET) and the statistics window"),
    "STATS_X0":      (0x0E8, "RW", 12, 0, "AWB statistics + AE histogram count only columns "
                                         "STATS_X0 <= global x < STATS_X1"),
    "STATS_X1":      (0x0EC, "RW", 12, 4095, "End (exclusive) of the statistics column window"),
    "AF_WIN":        (0x0F0, "RW", 28, 0, "AF window origin: [11:0] X0 (global column), [27:16] Y0"),
    "AF_ZONE":       (0x0F4, "RW", 32, 0x00008008, "AF zone size and coring: [11:0] ZW, [23:12] ZH, [31:24] CORE; "
                                                  "8 x 6 zones from (X0, Y0)"),
    "AF_IDX":        (0x0F8, "LUT", 7, 0, "AF readout index: [5:0] zone = zr*8 + zc, [6] 0 = FV, 1 = luma sum (not shadowed)"),
    "AF_DATA":       (0x0FC, "RO", 32, 0, "AF statistic AF_IDX of the published frame: FV = sum max(|2Y(x)-Y(x-1)-Y(x+1)| - CORE, 0) "
                                         "or luma sum over the zone (32 bit, modulo 2^32); published with the AWB/AE statistics"),
}

CTRL_BITS = dict(enable=0, soft_reset=1, bypass_blc=8, bypass_dpc=9, bypass_wb=10,
                 bypass_demosaic=11, bypass_ccm=12, bypass_gamma=13, bypass_csc=14, bypass_lsc=15)
STATUS_BITS = dict(early_eol=0, late_eol=1, missing_sof=2, mid_sof=3, stats_overrun=4, soft_abort=5,
                   in_frame=8, stats_ready=9)
ADDR_BITS = 8


def emit_sv():
    # No include guard on purpose: the localparams are module-scoped, so every
    # module that needs them must get the full text (a guard hid them from the
    # second includer -- docs/bug_log.md).
    L = ["// AUTO-GENERATED by regmap.py -- do not edit (included inside modules)"]
    for n, (off, acc, w, rst, _) in REGS.items():
        L.append(f"localparam [{ADDR_BITS-1}:0] A_{n} = {ADDR_BITS}'h{off:02X};")
        L.append(f"localparam [31:0] R_{n} = 32'h{rst:08X};  // {acc}, {w} b")
    for n, b in CTRL_BITS.items():
        L.append(f"localparam integer CTRL_{n.upper()} = {b};")
    for n, b in STATUS_BITS.items():
        L.append(f"localparam integer ST_{n.upper()} = {b};")
    return "\n".join(L) + "\n"


def emit_py():
    return ("# AUTO-GENERATED by regmap.py -- do not edit\n"
            f"REGS = {REGS!r}\nCTRL_BITS = {CTRL_BITS!r}\nSTATUS_BITS = {STATUS_BITS!r}\n"
            "ADDR = {k: v[0] for k, v in REGS.items()}\nRESET = {k: v[3] for k, v in REGS.items()}\n")


def emit_md():
    L = ["# Register map (AUTO-GENERATED by regmap.py)", "",
         "All RW registers are shadowed: the datapath uses the values latched when frame_guard "
         "accepts the SOF beat of a frame (the pipeline is empty at that moment). "
         "The gamma tables (LUT access) are the exception: they are not shadowed.", "",
         "| Offset | Name | Access | Width | Reset | Description |", "|---|---|---|---|---|---|"]
    for n, (off, acc, w, rst, d) in REGS.items():
        L.append(f"| 0x{off:03X} | {n} | {acc} | {w} | 0x{rst:X} | {d} |")
    return "\n".join(L) + "\n"


def emit_c():
    L = ["/* AUTO-GENERATED by regmap.py -- do not edit */", "#ifndef ISP_REGS_H", "#define ISP_REGS_H"]
    for n, (off, *_r) in REGS.items():
        L.append(f"#define ISP_{n} 0x{off:03X}u")
    L.append("#endif")
    return "\n".join(L) + "\n"


def main(root="."):
    outs = {"rtl/isp_regs.svh": emit_sv(), "golden/regmap_gen.py": emit_py(),
            "docs/regmap.md": emit_md(), "sw/isp_regs.h": emit_c()}
    for p, s in outs.items():
        os.makedirs(os.path.join(root, os.path.dirname(p)), exist_ok=True)
        with open(os.path.join(root, p), "w") as f:
            f.write(s)
    print("regmap: wrote", ", ".join(outs))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__)))
