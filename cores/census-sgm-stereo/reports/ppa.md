# PPA (Lattice ECP5 LFE5U-85F-6, CABGA381; Yosys 0.33 synth_ecp5, nextpnr-ecp5 0.6)

Gate: D=64, PATHS=4 at `--freq 20` **without** `--timing-allow-fail` on 3 seeds (nextpnr exits 1 on a miss). Other configurations: report runs with `--timing-allow-fail` (one seed, rectii2 three); Fmax = last `Max frequency for clock` line. bad-2 = Motorcycle, finite GT & x >= 64, invalid counted bad, from that configuration's golden model.

| config | II | LUT4 | CCU2C | FF | DP16KD | MULT18 | seeds | Fmax median (MHz) | Fmax max (MHz) | gate | Mpixel/s | bad-2 % | fps 741x500 | fps 640x480 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| D64_P4 | 1 | 19819 | 7584 | 8580 | 71 | 0 | 3 | 25.17 | 25.64 | met on all seeds @ 20 MHz | 25.17 | 10.3 | 67.5 | 81.4 |
| D64_P3 | 1 | 16102 | 5673 | 7742 | 71 | 0 | 1 | 32.46 | 32.46 | n/a (report run) | 32.46 | 11.78 | 87.1 | 105.0 |
| D32_P4 | 1 | 10760 | 3995 | 5121 | 38 | 0 | 1 | 28.81 | 28.81 | n/a (report run) | 28.81 | 63.4 | 77.3 | 93.2 |
| D64_P4_ii2 | 2 | 19653 | 7023 | 15861 | 71 | 0 | 3 | 52.6 | 57.86 | met on all seeds @ 50 MHz | 26.3 | 10.3 | 70.6 | 85.1 |
| D64_P4_lrusp | 1 | 23690 | 8924 | 14778 | 72 | 10 | 1 | 22.27 | 22.27 | n/a (report run) | 22.27 | 10.3 | 59.7 | 72.0 |
| D64_P4_c7 | 1 | 24948 | 7789 | 10673 | 73 | 0 | 1 | 24.72 | 24.72 | n/a (report run) | 24.72 | 10.14 | 66.2 | 79.8 |
| D128_P3 | 1 | 30855 | 10901 | 13854 | 134 | 0 | 1 | 31.05 | 31.05 | n/a (report run) | 31.05 | 19.98 | 83.3 | 100.4 |
| D64_P4_rect | 1 | 21208 | 8165 | 10784 | 111 | 14 | 3 | 24.32 | 25.03 | met on all seeds @ 20 MHz | 24.32 | 12.05 | 63.4 | None |
| D64_P4_rectii2 | 2 | 19645 | 7976 | 18065 | 111 | 14 | 3 | 53.3 | 54.73 | not a gate: 2/3 seeds reach 50 MHz | 26.65 | 12.05 | None | None |
| D64_P4_rectonly | 1 | 2127 | 754 | 2281 | 40 | 14 | 1 | 78.24 | 78.24 | n/a (report run) | 78.24 | None | 204.1 | None |

Per-seed results:

| config | seed | mode | rc | Fmax (MHz) | TRELLIS_COMB (of 83,640) | DP16KD | critical path logic / routing (ns) |
|---|---|---|---|---|---|---|---|
| D64_P4 | 1 | gate | 0 | 24.9 | 43011 (51%) | 71 | 13.8 / 26.4 |
| D64_P4 | 2 | gate | 0 | 25.17 | 43011 (51%) | 71 | 14.1 / 25.7 |
| D64_P4 | 3 | gate | 0 | 25.64 | 43011 (51%) | 71 | 13.7 / 25.3 |
| D64_P3 | 1 | report | 0 | 32.46 | 33436 (39%) | 71 | 12.4 / 18.4 |
| D32_P4 | 1 | report | 0 | 28.81 | 22934 (27%) | 38 | 12.0 / 22.7 |
| D64_P4_ii2 | 1 | gate | 0 | 57.86 | 41723 (49%) | 71 | 4.8 / 12.5 |
| D64_P4_ii2 | 2 | gate | 0 | 52.6 | 41723 (49%) | 71 | 4.0 / 15.0 |
| D64_P4_ii2 | 3 | gate | 0 | 51.59 | 41723 (49%) | 71 | 2.1 / 17.2 |
| D64_P4_lrusp | 1 | report | 0 | 22.27 | 50896 (60%) | 72 | 22.3 / 22.6 |
| D64_P4_c7 | 1 | report | 0 | 24.72 | 48750 (58%) | 73 | 14.3 / 26.1 |
| D128_P3 | 1 | report | 0 | 31.05 | 64273 (76%) | 134 | 11.7 / 20.5 |
| D64_P4_rect | 1 | gate | 0 | 24.29 | 46236 (55%) | 111 | 14.7 / 26.5 |
| D64_P4_rect | 2 | gate | 0 | 24.32 | 46236 (55%) | 111 | 14.0 / 27.1 |
| D64_P4_rect | 3 | gate | 0 | 25.03 | 46236 (55%) | 111 | 14.8 / 25.2 |
| D64_P4_rectii2 | 1 | report | 0 | 54.73 | 44295 (52%) | 111 | 2.6 / 15.7 |
| D64_P4_rectii2 | 2 | report | 0 | 49.64 | 44295 (52%) | 111 | 2.6 / 17.6 |
| D64_P4_rectii2 | 3 | report | 0 | 53.3 | 44295 (52%) | 111 | 4.9 / 13.9 |
| D64_P4_rectonly | 1 | report | 0 | 78.24 | 4071 (4%) | 40 | 6.6 / 6.2 |

fps = median Fmax / (W*H + 3W + 3 + latency) ticks per frame (frames back to back, end-of-frame drain with TREADY low). rect rows: measured rectifier frame period on Motorcycle (drain of Dn + 1 = 16 rows plus 2 clocks per row), bad-2 of the raw -> rectified -> disparity result (reports/rectify_quality.md). VGA60 needs 640x480x60 = 18.4 Mpixel/s plus drain.

Critical path excerpt (D64_P4, seed 1):
```
Info:  0.5  0.5  Source u_dut.u_core.hpath.u_h.lp1_TRELLIS_FF_Q_213.Q
Info:  1.8  2.3    Net u_dut.u_core.hpath.u_h.lp1[234] budget 0.000000 ns (88,67) -> (89,72)
Info:                Sink u_dut.u_core.hpath.u_h.g[34].s1s.lohi_LUT4_Z_D_LUT4_Z_C_CCU2C_COUT_1$CCU2_COMB1.B
Info:  0.4  2.7  Source u_dut.u_core.hpath.u_h.g[34].s1s.lohi_LUT4_Z_D_LUT4_Z_C_CCU2C_COUT_1$CCU2_COMB1.FCO
...
Info:                Sink u_dut.u_core.hpath.u_h.mnew_L6MUX21_Z_1_D1_PFUMX_Z_ALUT_LUT4_Z.FXB
Info:  0.2 38.1  Source u_dut.u_core.hpath.u_h.mnew_L6MUX21_Z_1_D1_PFUMX_Z_ALUT_LUT4_Z.OFX
Info:  2.1 40.2    Net u_dut.u_core.hpath.u_h.mnew[4] budget 1.972000 ns (76,59) -> (89,50)
Info:                Sink u_dut.u_core.hpath.u_h.m_TRELLIS_FF_Q_1.M
```

Bitstream: `build/pnr/sgm_D64_P4.bit` (1034994 bytes, ecppack --compress; not redistributed).
v2.0 bitstream (rectification + SGM): `build/pnr/stereo_D64_P4.bit` (1187481 bytes).

RTL sha256 of every P&R result: `3cfb45d932e9e10d7a80f283c705e5a4abfc62bb9eae5e7f6b23cd8c82b9bf00`.

## Xilinx xc7 estimate (yowasp-yosys synth_xilinx, synthesis only, NOT Vivado)

| LUT (1-6) | LUT6 | CARRY4 | FF | RAMB36E1 | RAMB18E1 | DSP48E1 |
|---|---|---|---|---|---|---|
| 21616 | 2037 | 2619 | 5647 | 0 | 71 | 0 |

xc7z020 has 53,200 LUTs, 106,400 FFs, 140 RAMB36. Vivado numbers: scripts/vivado/impl_xc7z020.tcl (NOT RUN).
