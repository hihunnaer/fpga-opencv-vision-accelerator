# hist_unit synthesis (Yosys 0.33)

Commands: `yosys -p "read_verilog -sv rtl/hist_unit.sv; chparam ...; synth_ice40 -dsp -top hist_unit"` and `synth_ecp5 -top hist_unit` (CNT_W=16, CFG_W=64).

| family | LOG2B_P | block RAM | LUT4 | carry | FF | DSP/MULT | warnings |
|---|---|---|---|---|---|---|---|
| ice40 | 10 | 8 SB_RAM40_4K | 475 | 58 | 489 | 0 | 0 |
| ice40 | 6 | 2 SB_RAM40_4K | 403 | 46 | 449 | 0 | 0 |
| ecp5 | 10 | 2 DP16KD | 492 | 33 | 489 | 0 | 0 |
| ecp5 | 6 | 0 DP16KD (32 TRELLIS_DPR16X4 LUT-RAM) | 556 | 27 | 401 | 0 | 0 |

Expected: 2 banks x B_P x 16 bit, each one simple-dual-port RAM (LOG2B_P=10: 2 x 4 SB_RAM40_4K = 8, 2 DP16KD); no DSP/multiplier.
At LOG2B_P=6 (64 x 16) Yosys' ECP5 mapper picks distributed LUT-RAM (TRELLIS_DPR16X4) for the small banks, which is its cost choice (still 1R+1W per bank).
FF count includes the 2 x 64-bit CFG sideband registers (hold + scan copy).

Result: PASS
