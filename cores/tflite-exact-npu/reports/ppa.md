# PPA — array Variant B, LFE5U-85F-6 CABGA381 (yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6)

| run | seed | exit code | Max frequency (last report line) |
|---|---|---|---|
| 50 MHz gate (no --timing-allow-fail) | 1 | 0 | 53.78 MHz |
| 50 MHz gate (no --timing-allow-fail) | 2 | 0 | 53.14 MHz |
| 50 MHz gate (no --timing-allow-fail) | 3 | 0 | 56.56 MHz |
| 75 MHz target (--timing-allow-fail) | 1 | 0 | 53.78 MHz |
| 75 MHz target (--timing-allow-fail) | 2 | 0 | 53.14 MHz |
| 75 MHz target (--timing-allow-fail) | 3 | 0 | 56.56 MHz |

Gate 50 MHz on all seeds: **PASS**. 75 MHz attempt: max 56.56 MHz, median 53.78 MHz.

| resource | used | available |
|---|---|---|
| TRELLIS_COMB | 29852 | 83640 |
| TRELLIS_FF | 20320 | 83640 |
| MULT18X18D | 131 | 156 |
| DP16KD | 137 | 208 |
| TRELLIS_IO | 6 | 365 |
