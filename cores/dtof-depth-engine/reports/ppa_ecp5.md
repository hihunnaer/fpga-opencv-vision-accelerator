# PPA — Lattice ECP5 (nextpnr-ecp5 0.6, yosys 0.33 synth_ecp5)

Top: `rtl/pnr_wrapper.sv` (LFSR event source → dtof_top → XOR-folded outputs), LOG2B_P = 10 (B = 1024).

| Run | Constraint | Result | Fmax (MHz) | Log |
|---|---|---|---:|---|
| LFE5U-85F-6 gate | 75 MHz, no --timing-allow-fail | PASS | 90.92 | pnr_logs/ecp5_85f_gate75.log |
| LFE5U-85F-6 seed 1 | 100 MHz target (report) | not met | 90.92 | pnr_logs/ecp5_85f_100_s1.log |
| LFE5U-85F-6 seed 2 | 100 MHz target (report) | not met | 94.53 | pnr_logs/ecp5_85f_100_s2.log |
| LFE5U-85F-6 seed 3 | 100 MHz target (report) | not met | 96.65 | pnr_logs/ecp5_85f_100_s3.log |
| LFE5U-25F-6 fit | 75 MHz (report) | fits (P&R rc=0) | 96.94 | pnr_logs/ecp5_25f_fit75.log |

## LFE5U-85F utilisation (gate run)

| Resource | Used | Available | % |
|---|---:|---:|---:|
| TRELLIS_COMB | 3589 | 83640 | 4.3 |
| TRELLIS_FF | 2774 | 83640 | 3.3 |
| DP16KD | 3 | 208 | 1.4 |
| MULT18X18D | 7 | 156 | 4.5 |
| TRELLIS_IO | 4 | 365 | 1.1 |
| DCCA | 1 | 56 | 1.8 |

## LFE5U-25F utilisation

| Resource | Used | Available | % |
|---|---:|---:|---:|
| TRELLIS_COMB | 3589 | 24288 | 14.8 |
| TRELLIS_FF | 2774 | 24288 | 11.4 |
| DP16KD | 3 | 56 | 5.4 |
| MULT18X18D | 7 | 28 | 25.0 |
| TRELLIS_IO | 4 | 197 | 2.0 |

## Yosys cell counts (synth_ecp5)

| Cell | Count |
|---|---:|
| CCU2C | 531 |
| DP16KD | 3 |
| L6MUX21 | 93 |
| LUT4 | 2233 |
| MULT18X18D | 7 |
| PFUMX | 301 |
| TRELLIS_DPR16X4 | 14 |
| TRELLIS_FF | 2774 |

Bitstream: build/pnr/ecp5_85f.bit (1934679 bytes, ecppack).

## Coates unit area delta (LFE5U-85F, COATES_P = 1 gate run vs COATES_P = 0 reference, same seed)

Reference: `chparam -set COATES_P 0 pnr_wrapper` (coates_unit removed, CTRL/SHOTS inert). Reported, not gated.

| Resource | COATES_P = 0 | COATES_P = 1 | delta |
|---|---:|---:|---:|
| TRELLIS_COMB | 2878 | 3589 | +711 |
| TRELLIS_FF | 2147 | 2774 | +627 |
| DP16KD | 2 | 3 | +1 |
| MULT18X18D | 6 | 7 | +1 |
| Fmax (MHz) | 88.9 | 90.92 | |
