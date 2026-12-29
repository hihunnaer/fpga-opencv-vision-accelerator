# 2 px/clk stripe wrapper (`rtl/isp2_top.sv`) - PPA

Yosys 0.33 `synth_ecp5 -top pnr_wrapper2` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381. Target 74.25 MHz
= 1080p60 at 2 px/clk (148.5 Mpx/s incl. CEA-861 blanking). Gate run WITHOUT `--timing-allow-fail`.

| Resource | Used | LFE5U-85F |
|---|---|---|
| LUT4 | 14,994 | 83640 |
| TRELLIS_FF | 15,258 | 83640 |
| DP16KD | 54 | 208 |
| MULT18X18D | 40 | 156 |
| CCU2C | 3,532 | - |
| TRELLIS_DPR16X4 | 256 | - |

| Seed | Fmax (MHz) | 74.25 MHz |
|---|---|---|
| 1 | 82.25 | met |
| 2 | 79.01 | met |
| 3 | 84.85 | met |

Median Fmax 82.25 MHz, min 79.01 MHz. Bitstream not generated for this wrapper (the 1 px/clk ecppack flow is in reports/ppa.md); nothing was tested on hardware.
