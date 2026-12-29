# ECP5 synthesis / place & route

Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381, target 50 MHz, seed 1, **no** `--timing-allow-fail`.

| resource | used | available |
|---|---|---|
| TRELLIS_COMB | 72351 | 83640 |
| TRELLIS_FF | 25376 | 83640 |
| DP16KD | 155 | 208 |
| MULT18X18D | 50 | 156 |
| TRELLIS_RAMW | 273 | 10455 |

Yosys cell counts: LUT4 48851, CCU2C (carry) 8315, FF 25376, DP16KD 155, MULT18X18D 50, DPR16X4 273

**Fmax (nextpnr, final) per seed:** seed 1: 54.45 MHz, seed 2: 52.89 MHz, seed 3: 53.56 MHz

Timing at 50 MHz over all seeds: **PASS** (resource table above is for seed 1)
