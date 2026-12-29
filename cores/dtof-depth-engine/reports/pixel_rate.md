# Pixel rate (measured pixel periods)

**Every row assumes short pixels**: fewer input beats (detected photons + empty beats) per pixel than the scan period, i.e. fewer than about B at 1 bin/clk and about B/4 at 4 bins/clk. A pixel with more beats is input-bound (1 beat per clock) and its period is its beat count; the 4 bins/clk gain (3.2x at B = 16, 3.98x at B = 1024) then shrinks or vanishes.

Periods are measured in the Verilator harness at full speed (scripts/measure_period.py, reports/pixel_period.md): median TLAST-to-TLAST interval of short pixels (4 photons), i.e. the histogram-scan bound: B + 3 clk at 1 bin/clk (default build) and B/4 + 2 clk at 4 bins/clk (BPC_P = 4, measured with and without top-2: identical). A pixel cannot finish before its photons arrive (1 beat per photon per clock): a pixel with n beats takes max(n, period) clk, e.g. 600 clk for 600-photon pixels at B = 1024 with 4 bins/clk (input-bound), so the 4 bins/clk rows are the rate for pixels with fewer beats than the scan period. 4 bins/clk is built without the Coates unit (COATES_P = 0); its row at the gate clock assumes 75 MHz, the measured Fmax of that build is in reports/ppa_top2.md.

| Clock | f (MHz) | B | bins/clk | period (clk, measured) | pixel rate (kpx/s) | 64x48 fps | 320x240 fps |
|---|---:|---:|---:|---:|---:|---:|---:|
| ECP5-85F gate | 75.0 | 256 | 1 | 259 | 289.6 | 94.3 | 3.77 |
| ECP5-85F gate | 75.0 | 512 | 1 | 515 | 145.6 | 47.4 | 1.90 |
| ECP5-85F gate | 75.0 | 1024 | 1 | 1027 | 73.0 | 23.8 | 0.95 |
| ECP5-85F best of 3 seeds | 96.7 | 256 | 1 | 259 | 373.2 | 121.5 | 4.86 |
| ECP5-85F best of 3 seeds | 96.7 | 512 | 1 | 515 | 187.7 | 61.1 | 2.44 |
| ECP5-85F best of 3 seeds | 96.7 | 1024 | 1 | 1027 | 94.1 | 30.6 | 1.23 |
| iCE40 UP5K gate | 24.0 | 256 | 1 | 259 | 92.7 | 30.2 | 1.21 |
| iCE40 UP5K gate | 24.0 | 512 | 1 | 515 | 46.6 | 15.2 | 0.61 |
| iCE40 UP5K gate | 24.0 | 1024 | 1 | 1027 | 23.4 | 7.6 | 0.30 |
| iCE40 UP5K Fmax | 29.3 | 256 | 1 | 259 | 113.2 | 36.9 | 1.47 |
| iCE40 UP5K Fmax | 29.3 | 512 | 1 | 515 | 56.9 | 18.5 | 0.74 |
| iCE40 UP5K Fmax | 29.3 | 1024 | 1 | 1027 | 28.5 | 9.3 | 0.37 |
| ECP5-85F, BPC_P = 4 + top-2 build Fmax | 90.5 | 256 | 4 | 66 | 1370.8 | 446.2 | 17.85 |
| ECP5-85F, BPC_P = 4 + top-2 build Fmax | 90.5 | 512 | 4 | 130 | 695.9 | 226.5 | 9.06 |
| ECP5-85F, BPC_P = 4 + top-2 build Fmax | 90.5 | 1024 | 4 | 258 | 350.7 | 114.1 | 4.57 |
| ECP5-85F, BPC_P = 4 build at the 75 MHz gate clock | 75.0 | 256 | 4 | 66 | 1136.4 | 369.9 | 14.80 |
| ECP5-85F, BPC_P = 4 build at the 75 MHz gate clock | 75.0 | 512 | 4 | 130 | 576.9 | 187.8 | 7.51 |
| ECP5-85F, BPC_P = 4 build at the 75 MHz gate clock | 75.0 | 1024 | 4 | 258 | 290.7 | 94.6 | 3.79 |
