# Full-system regression (Verilator)

> Archived regression. See [current checks](../../PUBLIC_STATUS.md) for results on the corrected RTL.

Model: `model/streamdet_int.npz` (THRESH -118); generated tops `rtl/generated/F{2,8}`.
Runner: `tb/verilator/run_regress.sh` (wall-clock times: `build/regress/timing.json`, untracked). Harness: `tb/verilator/tb_top.cpp`.
Every m_axis beat (tdata + tlast) and every head cell (all head channels, int16, via mon_head) is compared in
order against `golden.expected_output` (exact sequence equality = no loss / duplication /
reordering); CSR counters FRAME/DET/ERR/DROP/FOOTER/STATUS are read back and compared.

| gate | result |
|---|---|
| a: full-network bit-exact (200 real frames + low-THRESH run) | PASS |
| b: back-pressure (random valid / tready / long tready=0 bursts) | PASS |
| c: boundaries: sizes (incl. W 24..120, H up to 512), protocol errors (scripted + seeded fuzz), frame_id wrap, reset mid-frame, CSR size protection, THRESH boundary | PASS |
| d: streaming: zero input stall, clk/px, latency, FIFO occupancy | PASS |
| e: SVA bind checkers in full-system runs | PASS |

| gate | F | run | vectors | in mode | out mode | seed | cycles | in beats | frames | m_axis beats (det) | mismatches | head cells | head mism. | in-stall clk (harness/CSR) | tready-low clk | clk/px | max FIFO lvl | result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| a | 2 | real200 | real200 | always | one | 1 | 6609674 | 3276800 | 200 | 708 (508) | 0 | 51200 | 0 | 3276411/3276411 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| a | 2 | lowthr | lowthr | always | random | 1 | 1628938 | 786432 | 48 | 1085 (1037) | 0 | 12288 | 0 | 786043/786043 | 162873 | 2.000 | [1, 1, 1, 1] | PASS |
| b | 2 | bp_s1 | bp_s1 | random | random | 1 | 605533 | 163840 | 88 | 357 (269) | 0 | 2560 | 0 | 0/0 | 303080 | 3.379 | [1, 1, 1, 1] | PASS |
| b | 2 | bp_s2 | bp_s2 | random | burst | 2 | 387108 | 163840 | 88 | 345 (257) | 0 | 2560 | 0 | 144956/144956 | 303984 | 2.043 | [1, 1, 1, 1] | PASS |
| b | 2 | bp_s3 | bp_s3 | always | burst | 3 | 1131326 | 163840 | 88 | 359 (271) | 0 | 2560 | 0 | 808639/808639 | 1007012 | 6.588 | [2, 3, 4, 2] | PASS |
| b | 2 | bp_s4 | bp_s4 | random | random | 4 | 386925 | 163840 | 88 | 365 (277) | 0 | 2560 | 0 | 54341/54341 | 348388 | 2.044 | [1, 1, 1, 1] | PASS |
| b | 2 | bp_s5 | bp_s5 | random | burst | 5 | 4285031 | 163840 | 88 | 363 (275) | 0 | 2560 | 0 | 340677/340677 | 2723797 | 25.073 | [2, 3, 4, 2] | PASS |
| b | 2 | bp_s6 | bp_s6 | always | random | 6 | 386914 | 163840 | 88 | 348 (260) | 0 | 2560 | 0 | 163297/163297 | 379176 | 2.044 | [1, 1, 1, 1] | PASS |
| c | 2 | sizes_rand | sizes | random | random | 11 | 619600 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 153504/153504 | 186198 | 2.094 | [1, 1, 1, 1] | PASS |
| c | 2 | errors_rand | errors | random | random | 12 | 659789 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 222056/222056 | 263671 | 2.678 | [1, 1, 1, 1] | PASS |
| c | 2 | errors_always | errors | always | one | 13 | 659638 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 372818/372818 | 0 | 2.678 | [1, 1, 1, 1] | PASS |
| d | 2 | stream128 | stream | periodic | one | 1 | 1104779 | 524288 | 32 | 120 (88) | 0 | 8192 | 0 | 0/0 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| d | 2 | sizes_periodic | sizes | periodic | one | 1 | 619909 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 0/0 | 0 | 2.096 | [1, 1, 1, 1] | PASS |
| e | 2 | sva_errors | errors | random | random | 21 | 659684 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 315764/315764 | 330196 | 2.678 | [1, 1, 1, 1] | PASS |
| e | 2 | sva_bp | bp_s3 | always | burst | 22 | 849878 | 163840 | 88 | 359 (271) | 0 | 2560 | 0 | 619599/619599 | 736372 | 4.851 | [2, 3, 4, 2] | PASS |
| c | 2 | oddw_rand | oddw | random | random | 31 | 164479 | 43200 | 33 | 118 (85) | 0 | 675 | 0 | 23127/23127 | 66003 | 2.613 | [1, 1, 1, 1] | PASS |
| d | 2 | oddw_periodic | oddw_real | periodic | one | 1 | 227640 | 77056 | 24 | 29 (5) | 0 | 1204 | 0 | 0/0 | 0 | 2.229 | [1, 1, 1, 1] | PASS |
| d | 2 | tall_periodic | tall | periodic | one | 1 | 253885 | 96384 | 4 | 165 (161) | 0 | 1506 | 0 | 0/0 | 0 | 2.092 | [1, 1, 1, 1] | PASS |
| c | 2 | fuzz_s1 | fuzz_s1 | random | random | 41 | 178367 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 76556/76556 | 71525 | 4.014 | [1, 1, 1, 1] | PASS |
| c | 2 | fuzz_s2 | fuzz_s2 | always | one | 42 | 174482 | 27789 | 141 | 324 (183) | 0 | 920 | 0 | 89620/89620 | 0 | 4.395 | [1, 1, 1, 1] | PASS |
| c | 2 | fuzz_s3 | fuzz_s3 | random | random | 43 | 175541 | 29896 | 145 | 332 (187) | 0 | 928 | 0 | 75859/75859 | 70024 | 4.120 | [1, 1, 1, 1] | PASS |
| c | 2 | wrap_always | wrap | always | one | 1 | 578548 | 263074 | 1030 | 2060 (1030) | 0 | 4120 | 0 | 264233/264233 | 0 | 2.004 | [1, 1, 1, 1] | PASS |
| c | 2 | wrap_rand | wrap | always | random | 45 | 578549 | 263074 | 1030 | 2060 (1030) | 0 | 4120 | 0 | 264233/264233 | 405013 | 2.004 | [1, 1, 1, 1] | PASS |
| c | 2 | reset_mid | reset | random | random | 46 | 67991 | 8071 | 6 | 15 (9) | 0 | 96 | 0 | 4271/1101 | 27334 | 1.983 | [1, 1, 1, 1] | PASS |
| c | 2 | csr_safety | csr | random | random | 47 | 125337 | 30720 | 25 | 84 (59) | 0 | 480 | 0 | 17071/17071 | 50557 | 2.400 | [1, 1, 1, 1] | PASS |
| c | 2 | csr_race | csrrace | periodic | one | 49 | 81435 | 8192 | 8 | 23 (15) | 0 | 128 | 0 | 0/0 | 0 | 3.603 | [1, 1, 1, 1] | PASS |
| c | 2 | reset_hold | rsthold | always | random | 50 | 131392 | 36440 | 5 | 14 (9) | 0 | 560 | 0 | 35850/34327 | 52520 | 2.179 | [1, 1, 1, 1] | PASS |
| c | 2 | thresh_eq | threq | always | one | 1 | 854568 | 393216 | 24 | 151 (127) | 0 | 6144 | 0 | 392049/392049 | 0 | 2.030 | [1, 1, 1, 1] | PASS |
| e | 2 | sva_fuzz | fuzz_s1 | random | random | 48 | 178350 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 81839/81839 | 89295 | 4.014 | [1, 1, 1, 1] | PASS |
| d | 2 | lat16 | lat16 | periodic | one | 1 | 75781 | 12288 | 3 | 34 (31) | 0 | 192 | 0 | 0/0 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| d | 2 | lat24 | lat24 | periodic | one | 1 | 88426 | 18432 | 3 | 37 (34) | 0 | 288 | 0 | 0/0 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| a | 8 | real200 | real200 | always | one | 1 | 26287438 | 3276800 | 200 | 708 (508) | 0 | 51200 | 0 | 22935633/22935633 | 0 | 7.999 | [1, 1, 1, 1] | PASS |
| a | 8 | lowthr | lowthr | always | random | 1 | 6364495 | 786432 | 48 | 1085 (1037) | 0 | 12288 | 0 | 5503057/5503057 | 636104 | 7.998 | [1, 1, 1, 1] | PASS |
| b | 8 | bp_s1 | bp_s1 | random | random | 1 | 1394850 | 163840 | 88 | 357 (269) | 0 | 2560 | 0 | 762898/762898 | 697273 | 8.164 | [1, 1, 1, 1] | PASS |
| b | 8 | bp_s2 | bp_s2 | random | burst | 2 | 1394480 | 163840 | 88 | 345 (257) | 0 | 2560 | 0 | 1125973/1125973 | 1072354 | 8.162 | [1, 1, 1, 1] | PASS |
| b | 8 | bp_s3 | bp_s3 | always | burst | 3 | 2378926 | 163840 | 88 | 359 (271) | 0 | 2560 | 0 | 1604240/1604240 | 2046776 | 13.508 | [2, 3, 4, 2] | PASS |
| b | 8 | bp_s4 | bp_s4 | random | random | 4 | 1394637 | 163840 | 88 | 365 (277) | 0 | 2560 | 0 | 1034666/1034666 | 1255151 | 8.163 | [1, 1, 1, 1] | PASS |
| b | 8 | bp_s5 | bp_s5 | random | burst | 5 | 4585786 | 163840 | 88 | 363 (275) | 0 | 2560 | 0 | 671225/671225 | 2984017 | 26.929 | [2, 3, 4, 2] | PASS |
| b | 8 | bp_s6 | bp_s6 | always | random | 6 | 1394697 | 163840 | 88 | 348 (260) | 0 | 2560 | 0 | 1144099/1144099 | 1366998 | 8.163 | [1, 1, 1, 1] | PASS |
| c | 8 | sizes_rand | sizes | random | random | 11 | 2320982 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 1774981/1774981 | 697697 | 8.353 | [1, 1, 1, 1] | PASS |
| c | 8 | errors_rand | errors | random | random | 12 | 2486207 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 2020798/2020798 | 995266 | 10.703 | [1, 1, 1, 1] | PASS |
| c | 8 | errors_always | errors | always | one | 13 | 2486050 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 2172308/2172308 | 0 | 10.702 | [1, 1, 1, 1] | PASS |
| d | 8 | stream128 | stream | periodic | one | 1 | 4268245 | 524288 | 32 | 120 (88) | 0 | 8192 | 0 | 0/0 | 0 | 8.000 | [1, 1, 1, 1] | PASS |
| d | 8 | sizes_periodic | sizes | periodic | one | 1 | 2324501 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 0/0 | 0 | 8.367 | [1, 1, 1, 1] | PASS |
| e | 8 | sva_errors | errors | random | random | 21 | 2486099 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 2115912/2115912 | 1243624 | 10.703 | [1, 1, 1, 1] | PASS |
| e | 8 | sva_bp | bp_s3 | always | burst | 22 | 1997098 | 163840 | 88 | 359 (271) | 0 | 2560 | 0 | 1511579/1511579 | 1626533 | 11.584 | [2, 3, 4, 2] | PASS |
| c | 8 | oddw_rand | oddw | random | random | 31 | 499747 | 43200 | 33 | 118 (85) | 0 | 675 | 0 | 275676/275676 | 200230 | 10.277 | [1, 1, 1, 1] | PASS |
| d | 8 | oddw_periodic | oddw_real | periodic | one | 1 | 756062 | 77056 | 24 | 29 (5) | 0 | 1204 | 0 | 0/0 | 0 | 8.871 | [1, 1, 1, 1] | PASS |
| d | 8 | tall_periodic | tall | periodic | one | 1 | 863013 | 96384 | 4 | 165 (161) | 0 | 1506 | 0 | 0/0 | 0 | 8.348 | [1, 1, 1, 1] | PASS |
| c | 8 | fuzz_s1 | fuzz_s1 | random | random | 41 | 560636 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 439618/439618 | 224329 | 15.990 | [1, 1, 1, 1] | PASS |
| c | 8 | fuzz_s2 | fuzz_s2 | always | one | 42 | 545218 | 27789 | 141 | 324 (183) | 0 | 920 | 0 | 441388/441388 | 0 | 17.506 | [1, 1, 1, 1] | PASS |
| c | 8 | fuzz_s3 | fuzz_s3 | random | random | 43 | 549347 | 29896 | 145 | 332 (187) | 0 | 928 | 0 | 430400/430400 | 218941 | 16.410 | [1, 1, 1, 1] | PASS |
| c | 8 | wrap_always | wrap | always | one | 1 | 2163480 | 263074 | 1030 | 2060 (1030) | 0 | 4120 | 0 | 1846079/1846079 | 0 | 8.017 | [1, 1, 1, 1] | PASS |
| c | 8 | wrap_rand | wrap | always | random | 45 | 2163484 | 263074 | 1030 | 2060 (1030) | 0 | 4120 | 0 | 1846079/1846079 | 1515616 | 8.017 | [1, 1, 1, 1] | PASS |
| c | 8 | reset_mid | reset | random | random | 46 | 120322 | 8071 | 6 | 15 (9) | 0 | 96 | 0 | 51531/12962 | 48278 | 7.812 | [1, 1, 1, 1] | PASS |
| c | 8 | csr_safety | csr | random | random | 47 | 345551 | 30720 | 25 | 84 (59) | 0 | 480 | 0 | 198345/198345 | 138954 | 9.432 | [1, 1, 1, 1] | PASS |
| c | 8 | csr_race | csrrace | periodic | one | 49 | 171115 | 8192 | 8 | 23 (15) | 0 | 128 | 0 | 0/0 | 0 | 13.933 | [1, 1, 1, 1] | PASS |
| c | 8 | reset_hold | rsthold | always | random | 50 | 373135 | 36440 | 5 | 14 (9) | 0 | 560 | 0 | 252060/241219 | 148772 | 8.668 | [1, 1, 1, 1] | PASS |
| c | 8 | thresh_eq | threq | always | one | 1 | 3264756 | 393216 | 24 | 151 (127) | 0 | 6144 | 0 | 2746611/2746611 | 0 | 8.112 | [1, 1, 1, 1] | PASS |
| e | 8 | sva_fuzz | fuzz_s1 | random | random | 48 | 560611 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 445340/445340 | 280412 | 15.989 | [1, 1, 1, 1] | PASS |
| d | 8 | lat16 | lat16 | periodic | one | 1 | 152463 | 12288 | 3 | 34 (31) | 0 | 192 | 0 | 0/0 | 0 | 8.000 | [1, 1, 1, 1] | PASS |
| d | 8 | lat24 | lat24 | periodic | one | 1 | 203028 | 18432 | 3 | 37 (34) | 0 | 288 | 0 | 0/0 | 0 | 8.000 | [1, 1, 1, 1] | PASS |

Vector sets (`tb/verilator/make_vectors.py`):

| vectors | phases (W x H, THRESH) | input beats | frames | det beats | footers | ERR | DROP |
|---|---|---|---|---|---|---|---|
| bp_s1 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 269 | 88 | 0 | 0 |
| bp_s2 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 257 | 88 | 0 | 0 |
| bp_s3 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 271 | 88 | 0 | 0 |
| bp_s4 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 277 | 88 | 0 | 0 |
| bp_s5 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 275 | 88 | 0 | 0 |
| bp_s6 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 260 | 88 | 0 | 0 |
| csr | 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 16x16@-32768, 24x512@-32768 | 30720 | 25 | 59 | 25 | 0 | 0 |
| csrrace | 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768, 32x32@-32768 | 8192 | 8 | 15 | 8 | 0 | 0 |
| errors | 128x128@-32768, 32x32@-32768, 16x16@-32768 | 227215 | 51 | 356 | 51 | 30 | 24 |
| fuzz_s1 | 16x16@-32768, 24x16@-32768, 32x24@-32768, 40x16@-32768 | 31388 | 147 | 193 | 147 | 102 | 92 |
| fuzz_s2 | 16x16@-32768, 24x16@-32768, 32x24@-32768, 40x16@-32768 | 27789 | 141 | 183 | 141 | 102 | 92 |
| fuzz_s3 | 16x16@-32768, 24x16@-32768, 32x24@-32768, 40x16@-32768 | 29896 | 145 | 187 | 145 | 106 | 94 |
| lat16 | 16x256@-32768 | 12288 | 3 | 31 | 3 | 0 | 0 |
| lat24 | 24x256@-32768 | 18432 | 3 | 34 | 3 | 0 | 0 |
| lowthr | 128x128@-32768 | 786432 | 48 | 1037 | 48 | 0 | 0 |
| oddw | 24x24@-32768, 40x16@-32768, 56x40@-32768, 120x32@-32768, 72x24@-32768, 104x16@-32768, 88x16@-32768, 16x40@-32768, 24x136@-32768 | 43200 | 33 | 85 | 33 | 0 | 0 |
| oddw_real | 24x128@-118, 40x128@-118, 120x128@-118, 88x64@-118, 24x24@-118, 40x40@-118, 120x16@-118 | 77056 | 24 | 5 | 24 | 0 | 0 |
| real200 | 128x128@-118 | 3276800 | 200 | 508 | 200 | 0 | 0 |
| reset | 32x32@-32768, 32x32@-32768, 32x32@-32768 | 8071 | 6 | 9 | 6 | 1 | 0 |
| rsthold | 32x32@-32768, 128x128@0, 32x32@-32768 | 36440 | 5 | 9 | 5 | 0 | 0 |
| sizes | 16x16@-118, 64x128@-118, 128x64@-118, 32x48@-32768, 128x128@-118, 16x16@-32768, 128x16@-32768, 16x128@-32768 | 271360 | 90 | 127 | 90 | 0 | 0 |
| stream | 128x128@-118 | 524288 | 32 | 88 | 32 | 0 | 0 |
| tall | 16x512@-32768, 24x504@-32768, 128x512@-32768, 40x264@-32768 | 96384 | 4 | 161 | 4 | 0 | 0 |
| threq | 128x128@-1136, 128x128@-880, 128x128@297 | 393216 | 24 | 127 | 24 | 0 | 0 |
| wrap | 16x16@-32768 | 263074 | 1030 | 1030 | 1030 | 3 | 3 |

Totals: 62 runs, 101385956 simulated clocks, 24380 m_axis beats and 270834 head cells compared, 0 + 0 mismatches.

Always-valid clocks per accepted pixel (`real200`, 200 frames, tready=1): F=2: 1.9999, F=8: 7.9994

See also reports/latency.md, reports/fifo_occupancy.md, docs/verification.md.
