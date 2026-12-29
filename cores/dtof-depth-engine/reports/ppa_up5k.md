# PPA — Lattice iCE40 UP5K sg48 (yosys 0.33 synth_ice40 -dsp, nextpnr-ice40 0.6)

| Run | Constraint | Result | Fmax (MHz) |
|---|---|---|---:|
| UP5K gate, B = 1024 | 24 MHz, no --timing-allow-fail | PASS | 29.32 |

| Resource | Used | Available | % |
|---|---:|---:|---:|
| ICESTORM_LC | 4489 | 5280 | 85.0 |
| ICESTORM_RAM | 13 | 30 | 43.3 |
| ICESTORM_DSP | 8 | 8 | 100.0 |
| SB_IO | 4 | 96 | 4.2 |
| SB_GB | 8 | 8 | 100.0 |
| ICESTORM_SPRAM | 0 | 4 | 0.0 |

## Yosys cell counts (synth_ice40 -dsp)

| Cell | Count |
|---|---:|
| SB_CARRY | 958 |
| SB_DFF | 375 |
| SB_DFFE | 1005 |
| SB_DFFESR | 935 |
| SB_DFFESS | 98 |
| SB_DFFSR | 116 |
| SB_DFFSS | 15 |
| SB_LUT4 | 2918 |
| SB_MAC16 | 8 |
| SB_RAM40_4K | 13 |

Bitstream: build/pnr/up5k.bin (104090 bytes, icepack).

## Coates unit area delta (UP5K, COATES_P = 1 gate run vs COATES_P = 0 reference, same seed)

Reference: `chparam -set COATES_P 0 pnr_wrapper` (coates_unit removed, CTRL/SHOTS inert). Reported, not gated.

| Resource | COATES_P = 0 | COATES_P = 1 | delta |
|---|---:|---:|---:|
| ICESTORM_LC | 3547 | 4489 | +942 |
| ICESTORM_RAM | 11 | 13 | +2 |
| ICESTORM_DSP | 7 | 8 | +1 |
| Fmax (MHz) | 26.62 | 29.32 | |
