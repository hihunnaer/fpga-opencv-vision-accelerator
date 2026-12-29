# PPA — 4 bins/clk scan and top-2 peaks (stretch 3; reported, not gated)

Builds: `chparam` of pnr_wrapper (LOG2B_P = 10; the wrapper writes CTRL.bit2 = 1 with TOP2_P = 1 so the second-word path is live). BPC_P = 4 requires COATES_P = 0 (spec §1), so its area reference is the COATES_P = 0 build of the 1 bin/clk engine. Same seed (1) and constraints as the gate runs; the gated build stays the default one (reports/ppa_ecp5.md, reports/ppa_up5k.md).

| Build | ECP5-85F @75 MHz | Fmax (MHz) | iCE40 UP5K @24 MHz | UP5K Fmax (MHz) |
|---|---|---:|---|---:|
| BPC_P = 4, TOP2_P = 1, COATES_P = 0 | meets | 90.47 | does NOT fit | - |
| BPC_P = 4, TOP2_P = 0, COATES_P = 0 | meets | 93.91 | does NOT fit | - |
| BPC_P = 1, TOP2_P = 1, COATES_P = 1 | does NOT meet | 74.71 | does NOT fit | - |

## LFE5U-85F area

| Resource | default (gate) | COATES_P = 0 reference | BPC_P = 4, TOP2_P = 1, COATES_P = 0 | BPC_P = 4, TOP2_P = 0, COATES_P = 0 | BPC_P = 1, TOP2_P = 1, COATES_P = 1 |
|---|---:|---:|---:|---:|---:|
| TRELLIS_COMB | 3589 | 2878 | 8513 | 5247 | 8351 |
| TRELLIS_FF | 2774 | 2147 | 5910 | 4707 | 6418 |
| DP16KD | 3 | 2 | 8 | 8 | 3 |
| MULT18X18D | 7 | 6 | 18 | 18 | 19 |
| Fmax (MHz) | 90.92 | 88.9 | 90.47 | 93.91 | 74.71 |

## iCE40 UP5K

| Build | result | yosys SB_LUT4 | SB_CARRY | SB_RAM40_4K (of 30) | SB_MAC16 (of 8) | nextpnr ICESTORM_LC (of 5280) | Fmax (MHz) |
|---|---|---:|---:|---:|---:|---:|---:|
| COATES_P = 0 reference (1 bin/clk) | fits | 2363 | 837 | 11 | 7 | 3547 | 26.62 |
| BPC_P = 4, TOP2_P = 1, COATES_P = 0 | does NOT fit | 6345 | 1945 | 11 | 19 | 9601 | - |
| BPC_P = 4, TOP2_P = 0, COATES_P = 0 | does NOT fit | 4231 | 1721 | 11 | 19 | 7100 | - |
| BPC_P = 1, TOP2_P = 1, COATES_P = 1 | does NOT fit | 6462 | 2072 | 13 | 20 | 9959 | - |

BPC_P = 4, TOP2_P = 1, COATES_P = 0: nextpnr-ice40 stops with `ERROR: Unable to place cell 'u_dut.g_peak4.u_peak.m1[3]_SB_MAC16_O_DSP', no BELs remaining to implement cell type 'ICESTORM_DSP'`.

BPC_P = 4, TOP2_P = 0, COATES_P = 0: nextpnr-ice40 stops with `ERROR: Unable to place cell 'u_dut.g_peak4.u_peak.m3[2]_SB_MAC16_O_DSP', no BELs remaining to implement cell type 'ICESTORM_DSP'`.

BPC_P = 1, TOP2_P = 1, COATES_P = 1: nextpnr-ice40 stops with `ERROR: Unable to place cell 'u_dut.g_peak4.u_peak.m3[1]_SB_MAC16_O_DSP', no BELs remaining to implement cell type 'ICESTORM_DSP'`.

The 4-lane FIR needs 16 multipliers (4 lanes x 4 taps) where the 1 bin/clk engine needs 4. `synth_ice40 -dsp` maps every multiplier to an SB_MAC16 (the column above), the UP5K has 8, and nextpnr stops at placement; independently of the DSPs the packed logic (ICESTORM_LC column) is above the UP5K's 5,280 LCs, so these builds are ECP5-class options. Each histogram bank is split into 4 sub-banks of B/4 x 16 (8 memories of 256 x 16 at B = 1024: DP16KD 8 vs 2 on ECP5, the same SB_RAM40_4K count on iCE40).
