# PPA: CCL chain demo (depth_threshold + ccl_blob)

Wrapper `rtl/ccl_pnr_wrapper.sv` (LFSR-driven 64 x 48 depth frames, box records folded into 2 LEDs); `depth_ccl_chain` with MAX_W = 64, MAX_H = 64, MAX_LABELS = 255 (8-bit labels, 45-bit table records). Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 `--speed 6 --freq 75`. Numbers include the small LFSR wrapper.

| run | LUT4 (TRELLIS_COMB) | FF (TRELLIS_FF) | EBR (DP16KD) | Fmax MHz | 75 MHz met |
|---|---|---|---|---|---|
| ECP5-85f_s1 | 1276 | 578 | 2 | 80.37 | True |
| ECP5-85f_s2 | 1276 | 578 | 2 | 74.7 | False |
| ECP5-25f_s1 | 1276 | 578 | 2 | 83.61 | True |

Yosys cell counts: LUT4 886, FF 578, DP16KD 2, TRELLIS_DPR16X4 (LUT RAM) 8, CCU2C 112.

For scale, the default engine (dtof_top, B = 1024) is in reports/ppa_ecp5.md. Throughput (rtl/ccl_blob.sv header): background / new label 4 clk, join 7 clk, union 11 clk, + 3 clk per parent hop of each find, + 2 clk per EOL; emission 3 clk per allocated label + 2. There is no path compression, so the per-pixel worst case is bounded only by the frame's label count (<= 12 + 6 (MAX_LABELS - 1) clk); the longest pixel period measured over the whole regression is in reports/bitexact_ccl.md (seed 0). At 75 MHz that is still far above the engine's pixel rate (B + 4 = 1028 clk per pixel at B = 1024).
