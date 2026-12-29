# CSI-2 receiver: PPA (ECP5, open tools)

Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381, `rtl/pnr_csi2.sv` (LFSR stimulus, two clocks).

| seed | byte_clk Fmax (MHz) | ISP clk Fmax (MHz) | no `--timing-allow-fail` |
|---|---|---|---|
| 1 | 114.21 | 87.89 | PASS |
| 2 | 116.80 | 88.91 | PASS |
| 3 | 115.70 | 81.36 | PASS |

Single-clock build (byte_clk = ISP clk): 87.7 MHz.
ECP5 D-PHY build (ECLKSYNCB / CLKDIVF / IDDRX2F 1:4, `rtl/board/dphy_rx_ecp5.sv`): synthesizes (4 IDDRX2F, 1 CLKDIVF, 1 ECLKSYNCB), but nextpnr-ecp5 0.6 aborts while packing it (`terminate called after throwing an instance of 'std::out_of_range' |   what():  dict::at()`); **no PHY timing result, not tested on hardware**.

| resources | LUT4 | FF | DP16KD | DPR16X4 | MULT18X18D |
|---|---|---|---|---|---|
| csi2_rx alone | 3616 | 2686 | 2 | 8 | 0 |
| csi2_rx + ISP (pnr_csi2) | 9842 | 9974 | 32 | 136 | 20 |

| mode | Mbps per lane needed (~15 % blanking) | link (1:8, measured byte clock) | ISP 1 px/clk at 74.25 MHz |
|---|---|---|---|
| 1920x1080@30 RAW10, 2 lane(s) | 358 | yes | yes |
| 1920x1080@30 RAW12, 2 lane(s) | 429 | yes | yes |
| 1920x1080@30 RAW10, 1 lane(s) | 715 | yes | yes |
| 1280x720@60 RAW10, 2 lane(s) | 318 | yes | yes |
| 640x480@60 RAW10, 1 lane(s) | 212 | yes | yes |
| 1920x1080@60 RAW10, 4 lane(s) | 358 | yes | no (needs the 2 px/clk core) |
