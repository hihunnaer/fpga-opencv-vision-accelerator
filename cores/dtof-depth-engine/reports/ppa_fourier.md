# PPA — compressive Fourier mode (stretch 2, FOURIER_P = 1; reported, not gated)

Build: `chparam -set FOURIER_P 1 pnr_wrapper` (COATES_P = 1 as in the default build; the wrapper writes CTRL = 3 so both optional data paths are live). Fourier memories: 8 accumulation ROMs 1024 x 11 and 1 decoder ROM 1024 x 16, each a dual-port DP16KD on ECP5. Same seed / constraint as the gate runs. The default build (FOURIER_P = 0) is the gated one (reports/ppa_ecp5.md, reports/ppa_up5k.md).

| Run | Constraint | Result | Fmax (MHz) | Log |
|---|---|---|---:|---|
| LFE5U-85F-6, FOURIER_P = 1 | 75 MHz (report) | meets 75 MHz | 94.29 | pnr_logs/ecp5_85f_fourier75.log |
| iCE40 UP5K, FOURIER_P = 1 | 24 MHz (report) | does NOT fit | None | pnr_logs/up5k_fourier24.log |

## LFE5U-85F: area of the Fourier unit

| Resource | FOURIER_P = 0 (gate run) | FOURIER_P = 1 | delta |
|---|---:|---:|---:|
| TRELLIS_COMB | 3589 | 7253 | +3664 |
| TRELLIS_FF | 2774 | 4789 | +2015 |
| DP16KD | 3 | 12 | +9 |
| MULT18X18D | 7 | 12 | +5 |
| Fmax (MHz) | 90.92 | 94.29 | |

## iCE40 UP5K

Does not fit. Yosys (synth_ice40 -dsp): 72 SB_RAM40_4K (UP5K: 30), 14 SB_MAC16 (UP5K: 8), 6274 SB_LUT4; nextpnr packing: 8949 ICESTORM_LC of 5280, 72 ICESTORM_RAM of 30; nextpnr stops with `ERROR: Unable to place cell 'u_dut.g_peak1.u_peak.m0_SB_MAC16_O_DSP', no BELs remaining to implement cell type 'ICESTORM_DSP'`. The eight 1024 x 11 accumulation ROMs and the 1024 x 16 decoder ROM need 6-8 SB_RAM40_4K each (two read ports), and the UP5K default build already uses about 84 % of the LCs and 8/8 DSPs. The Fourier mode is an ECP5 (or larger) option.

Yosys cell counts (synth_ecp5, FOURIER_P = 1):

| Cell | Count |
|---|---:|
| CCU2C | 1102 |
| DP16KD | 12 |
| L6MUX21 | 87 |
| LUT4 | 4493 |
| MULT18X18D | 12 |
| PFUMX | 400 |
| TRELLIS_DPR16X4 | 23 |
| TRELLIS_FF | 4789 |
