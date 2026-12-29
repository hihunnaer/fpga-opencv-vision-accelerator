# haar-exact: gate summary

| gate | result | detail |
|---|---|---|
| G1 golden vs OpenCV | PASS | build/reports/g1_summary.md |
| hw integer model | PASS | build/reports/hwmodel.json |
| vnf exhaustive | PASS | differences at nf=274349613,1097398452,1433373338,1715443077,3288334385 (patched in RTL) |
| G2/G3 RTL end-to-end | PASS | 302 frames, 12008 raw windows, 634 final boxes |
| G4 performance | PASS | gate config: 4.72M cycles mean, 10.6 fps @50 MHz |
| G5 formal | PASS | build/reports/formal_summary.md |
| G6 lint | PASS | build/reports/lint.txt |
| G6 coverage >= 95% | PASS | 98.7 % |
| G6/G7 yosys check, no latches | PASS | e1c2: 15197 LUT4 / 115 EBR, e2c2: 17801 LUT4 / 137 EBR, e4c2: 23758 LUT4 / 181 EBR, e1c1: 14952 LUT4 / 104 EBR, e4c1: 22456 LUT4 / 137 EBR |
| G7 P&R 50 MHz | PASS | e2c2: Fmax 56.67-58.69 MHz over 3 seeds |
| fixed-point baseline (report only) | - | build/reports/fixedpoint.md |
