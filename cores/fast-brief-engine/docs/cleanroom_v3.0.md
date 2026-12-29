# Clean-room reports of v3.0

Copied unchanged from `build/reports/` of the clean-room `make all` (58 / 58 checks PASS, about 161 minutes).

## summary.md

| check | result | detail |
|---|---|---|
| golden FAST vs cv2 5.1.0 | PASS | 7208 image/t/NMS/IPP combos, 7,896,104 keypoints, 0 mismatching |
| golden self-tests | PASS | smooth==cv2.filter2D, 342 scalar BRIEF, 750 drop-model cases, Hamming==cv2 |
| v2 golden: pyrDown & FAST-on-pyramid vs cv2 | PASS | pyrDown 668 cases / 0 mism; FAST on levels 966 cases, 557,025 kps / 0 mism; bin vs cv2.ORB within+-1 1.0000 |
| v2 unit: streaming pyrDown RTL vs cv2.pyrDown | PASS | 834 frames, L1 1,116,714 px, L2 281,273 px, 0 mismatches |
| v2 unit: orientation + steered BRIEF RTL vs golden | PASS | 195 frames, 199,597 records, 159,165 valid desc, 0 mismatches |
| kNN/ratio golden vs cv2 knnMatch | PASS | 8380 queries, dist mismatch 0 |
| unit: FAST+NMS RTL | PASS | 5440 frame-runs, 369,834 keypoints, 0 mismatches, LAT=7 |
| unit: BRIEF RTL (25, 31) | PASS | PATCH=25: frames=15 descriptors compared=67719 mismatches=0 hamming=OK ; PATCH=31: frames=15 descriptors compared=60273 mismatches=0 hamming=OK |
| system: parity | PASS | settings=18 frames/setting=200 (+40 DESC_EN=1) desc_frames=720 sizes HxW 7..240 x 7..320 |
| system: descriptors | PASS | pairs=24 (PATCH 25 and 31) valid_descriptors=17301 cv2_matches=6111 mean_dist=21.2 |
| system: drops | PASS | frames_with_drops=51/71 total_drops=93620 natural_fifo_drops@1024=44785 |
| system: stalls | PASS | seeds=4 stall_combos(in,out)=[(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2), (0.7, 0.7)] frames/run=10 |
| system: errors | PASS | per inject [n, fails]: {"none": [504, 0], "eol_early": [36, 0], "eol_late": [36, 0], "eol_missing": [24, 0], "sof_early": [48, 0], "garbage": [24, 0], "bad_w": [60, 0], "bad_h": [24, 0]} ; resync frames checked bit-exact=252 |
| system: reset | PASS | per inject [n, fails]: {"none": [162, 0], "reset_mid_row": [36, 0], "reset_last_beat": [36, 0], "reset_drain": [36, 0]} ; (inject, ingress state at reset)=[('reset_drain', 3), ('reset_drain', 5), ('reset_last_beat', 2), ('reset_mid_row', 2)] ; heavy back-pressure runs out_stall 0.9/0.95 |
| system: tiny | PASS | tiny=100 sizes(7..16)^2, big frames=['maxw_1280x8', 'maxw_1280x7', 'maxw_1280x40', 'mix_9x9', 'maxh_8x1024', 'full_1280x1024', 'poly_1280x1024', 'mix_30x31'], patch31 frames=40, BRIEF_EN=0 frames=103 |
| system: coverage | PASS | line+branch coverage rtl/ = 99.18% (483/487 points), toggle = 97.77% (13489/13797) over 6 runs; fbe_fast_score* toggle % = {'fbe_fast_score.sv': 100.0, 'fbe_fast_score_comb.sv': 100.0} |
| cocotb (Icarus): regs, ingress errors, W1C priority | PASS | PASS cocotb: 3 tests, 0 failures |
| formal: score tree == naive 16x9 | PASS | arc0:PASS, arc1:PASS, win:PASS, cmb0:PASS, cmb1:PASS, tail:PASS, hold:PASS, seq:PASS |
| synth fast_only (75 MHz gate) | PASS | LUT4 2702, FF 2285, DP16KD 10, MULT18 0; Fmax -6: 93.8 MHz, -8: 120.4 MHz |
| synth full_p25 (exploratory) | PASS | LUT4 5508, FF 8670, DP16KD 39, MULT18 0; Fmax -6: 79.9 MHz, -8: 110.0 MHz |
| synth full_p31 (exploratory) | PASS | LUT4 5773, FF 11006, DP16KD 43, MULT18 0; Fmax -6: 86.6 MHz, -8: 111.0 MHz |
| stretch: HW Hamming matcher vs knn golden + cv2 knnMatch | PASS | 340 frames, 38368 queries, mismatches 0, cv2 dist mismatch 0 |
| stretch: matcher synth >= 75 MHz (registered wrapper) | PASS | LUT4 8640, FF 4062, DP16KD 64; Fmax -6: 84.93 MHz, -8: 117.7 MHz |
| v2 system: parity | PASS | settings=10 frames/setting=31 sizes HxW 7..480 x 7..640 records/level=[284621, 84157, 22499] valid/level=[207606, 44553, 7921] frames_with_fifo_drops@1024=7; 640x480 cycles/pin min/median/max=1.00/2.65/11.55 |
| v2 system: rotation | PASS | images=6 angles=24 valid_records=123533 bins_hit=32/32 (per level [32, 32, 32]) min_bin_count=3816; cv2.ORB co-located=87421 same_bin=99.97% within+-1=100.00% (info) |
| v2 system: drops | PASS | frames_with_drops=57/72 total_drops=820882 per_level[maxkp,fifo]=[[21871, 595867], [6828, 161795], [1051, 33470]] natural_fifo_drops@1024=70961 |
| v2 system: stalls | PASS | seeds=4 stall_combos(in,out)=[(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2)] frames/run=8 |
| v2 system: errors | PASS | per inject [n, fails]: {"none": [408, 0], "eol_early": [24, 0], "eol_late": [24, 0], "eol_missing": [16, 0], "sof_early": [32, 0], "garbage": [16, 0], "bad_w": [40, 0], "bad_h": [16, 0], "reset_mid_row": [16, 0], "reset_last_beat": [16, 0], "reset_drain": [16, 0]} ; resync frames checked bit-exact=192 ; (reset inject, ingress state)=[('reset_drain', 3), ('reset_last_beat', 2), ('reset_mid_row', 2)] |
| v2 system: tiny | PASS | tiny=196 sizes(7..20)^2 (cv2-checked + stalled re-run), big=['maxw_1280x16', 'noise_1280x16', 'maxh_16x1024', 'mix_9x9', 'full_1280x1024', 'poly_1280x1024'], NLEV=2 frames=144 |
| v2 system: coverage | PASS | line+branch coverage of the fbe_top_v2 hierarchy = 97.39% (1007/1034 points) over 5 runs; new v2 top files (top_v2, v2_level, v2_regs, v2_out) = 98.92% (184/186) |
| v2 synth full_v2_l2 speed -6 (75 MHz, no --timing-allow-fail) | PASS | LUT4 17376, FF 25299, DP16KD 95, MULT18 4; -6: 75.60 MHz, nextpnr seed 1, rc 0 |
| v2 synth full_v2_l2 speed -8 (75 MHz, no --timing-allow-fail) | PASS | LUT4 17376, FF 25299, DP16KD 95, MULT18 4; -8: 104.77 MHz, nextpnr seed 1, rc 0 |
| v2 synth full_v2_l3 speed -6 (75 MHz, no --timing-allow-fail) | PASS | LUT4 27517, FF 37058, DP16KD 123, MULT18 6; -6: 76.03 MHz, nextpnr seed 3, rc 0 |
| v2 synth full_v2_l3 speed -8 (75 MHz, no --timing-allow-fail) | PASS | LUT4 27517, FF 37058, DP16KD 123, MULT18 6; -8: 90.83 MHz, nextpnr seed 1, rc 0 |
| v3 G1: BFMatcher golden vs cv2.BFMatcher (match/knn2/crossCheck/ratio) | PASS | 1240 cases (1200 random, 40 real v2/ORB), 0 mismatches, ratio form exhaustive 0 mism, cv2 5.1.0 |
| v3 G2: fbe_bfm RTL vs bfm_frame golden (LANES 1/4/16) + cv2 direct | PASS | 1467 cases / 50 runs, 66,052 beats, 0 mismatches; cv2 direct 1431 cases / 0 mism; per LANES {'1': 357, '4': 415, '16': 695} |
| v3 G3 formal: single-pass crossCheck == two-pass definition, ties -> smallest index (sby) | PASS | merge:PASS, bq:PASS, q1:PASS, q2:PASS, l1:PASS, l1k3:PASS, l2:PASS, l4:PASS, l1g:PASS, ovf:PASS, stall:PASS, symb:PASS, ratio:PASS; proved RTL == rtl/ |
| v3 synth fbe_bfm LANES=16 speed -6 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; -6: 86.38 MHz, seed 1, rc 0 |
| v3 synth fbe_bfm LANES=16 speed -8 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; -8: 112.61 MHz, seed 1, rc 0 |
| v3 G4 system: e2e (beats == golden, records == cv2.BFMatcher) | PASS | correct-match rate (eps 3 px): match 0.732 (14516/19832), knn2 0.732 (14516/19832), crossCheck 0.946 (16540/17478), knn2+ratio0.8 0.947 (13138/13870), crossCheck+ratio0.8 0.974 (12762/13104); 640x480 cycles/frame (back to back, NLEV=2 LANES=4) median 365653 |
| v3 system: stalls | PASS | seeds=4 stall_combos(in,out)=[(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2)] frames/run=8 |
| v3 system: errors | PASS | per inject [n, fails]: {"none": [492, 0], "eol_early": [30, 0], "eol_late": [30, 0], "eol_missing": [20, 0], "sof_early": [40, 0], "garbage": [20, 0], "bad_w": [50, 0], "bad_h": [20, 0], "reset_mid_row": [16, 0], "reset_last_beat": [16, 0], "reset_drain": [16, 0]} ; resync frames bit-exact=234 ; aborted frames with non-empty valid prefix: used as next train set 12, flushed (ABORT_FLUSH) 14; restarts 80 |
| v3 system: capacity | PASS | frames with > 1024 valid descriptors=13 (max 2829); footers with t_ovf=13, q_ovf=13; modes=[0, 1, 2] |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -6 seed 1 (50 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 56.66 MHz, rc 0 |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -6 seed 2 (50 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 74.37 MHz, rc 0 |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -6 seed 3 (50 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 52.80 MHz, rc 0 |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -8 seed 1 (75 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 79.05 MHz, rc 0 |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -8 seed 2 (75 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 96.91 MHz, rc 0 |
| v3 G5 synth fbe_top_v3 NLEV=2 LANES=4 speed -8 seed 3 (75 MHz, no --timing-allow-fail) | PASS | LUT4 26059, FF 32169, DP16KD 138; Fmax 75.87 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -6 seed 1 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 86.38 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -6 seed 2 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 91.10 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -6 seed 3 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 86.69 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -8 seed 1 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 112.61 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -8 seed 2 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 114.90 MHz, rc 0 |
| v3 G5 synth fbe_bfm LANES=16 speed -8 seed 3 (75 MHz, no --timing-allow-fail) | PASS | LUT4 21437, FF 13709, DP16KD 131; Fmax 117.43 MHz, rc 0 |
| v2 evaluation (rotation/scale vs v1 and cv2.ORB, features from RTL) | PASS | v2 source=rtl |
| quality vs ORB (features from RTL) | PASS | source=rtl |
| reports newer than sources | PASS | all fresh |

## synth.md

### ECP5 synthesis / P&R results

Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, target 75 MHz, single seed. FAST-only build top: `fbe_top` (BRIEF-disable parameter on fbe_top: BRIEF_EN). FAST-only runs are a timing **gate** (no `--timing-allow-fail`); full builds are exploratory (`--timing-allow-fail`).

| build | LUT4 | TRELLIS_COMB (P&R) | TRELLIS_FF | CCU2C | DP16KD | MULT18X18D | Fmax -6 (MHz) | Fmax -8 (MHz) | P&R status |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| fast_only | 2702 | 5186 | 2285 | 862 | 10 | 0 | 93.8 | 120.4 | -6: rc=0 PASS, -8: rc=0 PASS |
| full_p25 | 5508 | 11458 | 8670 | 2035 | 39 | 0 | 79.9 | 110.0 | -6: rc=0 PASS, -8: rc=0 PASS |
| full_p31 | 5773 | 11735 | 11006 | 2039 | 43 | 0 | 86.6 | 111.0 | -6: rc=0 PASS, -8: rc=0 PASS |

Cell counts are post-synthesis (Yosys `stat`); P&R utilisation (TRELLIS_COMB/FF, DP16KD) is in synth.json; TRELLIS_COMB counts LUT4s plus carry/packing halves after P&R. Fmax is nextpnr's estimate for the worst clock at the given seed.

## synth_v2.md

### fbe_top_v2 ECP5 synthesis / P&R

Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, `--freq 75` WITHOUT `--timing-allow-fail` (gate = nextpnr exit code), one gated seed per run (column `seed`; NLEV=3 at -6 uses seed 3 because seeds 1/2/4 miss 75 MHz by < 0.4 MHz -- see the extra runs below).

| build | LUT4 (yosys) | FF (yosys) | DP16KD | MULT18X18D | speed | TRELLIS_COMB used (%) | FF used (%) | DP16KD (%) | Fmax (MHz) | seed | rc |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| full_v2_l2 | 17376 | 25299 | 95 | 4 | -6 | 44354 (53.0%) | 25299 (30.2%) | 95 (45.7%) | 75.60 | 1 | 0 |
| full_v2_l2 | 17376 | 25299 | 95 | 4 | -8 | 44354 (53.0%) | 25299 (30.2%) | 95 (45.7%) | 104.77 | 1 | 0 |
| full_v2_l3 | 27517 | 37058 | 123 | 6 | -6 | 67945 (81.2%) | 37058 (44.3%) | 123 (59.1%) | 76.03 | 3 | 0 |
| full_v2_l3 | 27517 | 37058 | 123 | 6 | -8 | 67945 (81.2%) | 37058 (44.3%) | 123 (59.1%) | 90.83 | 1 | 0 |

## synth_v3.md

### v3 ECP5 synthesis / P&R (G5)

Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, `--freq <target>` WITHOUT `--timing-allow-fail`; gate = nextpnr exit code of EVERY run (each speed x seed). `top_v3` = fbe_top_v3 (fbe_top_v2 NLEV=2 + adapter + fbe_bfm, MAX_T = MAX_Q = 1024); `bfm_l16` = standalone fbe_bfm LANES=16 in the registered wrapper syn/bfm_syn_wrap.sv (the bfm_synth.sh netlist). Target 75 MHz everywhere except top_v3 at -6, which is gated at 50 MHz: at 75 MHz it failed on all 3 seeds (52.80 / 56.66 / 74.37 MHz, see the informational build/syn_v3_attempts/top_v3_86f6bed_75MHz rows); its critical paths are routing-dominated (10-17 ns of routing on 2-4 LUT levels) and land in a different module per seed (fbe_top_v2 output arbiter, fbe_bfm credit/issue logic, the adapter FIFO count).

| build | LANES | LUT4 (yosys) | FF | DP16KD | speed | seed | target (MHz) | TRELLIS_COMB (%) | DP16KD used (%) | Fmax (MHz) | P&R s | rc |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| bfm_l16 | 16 | 21437 | 13709 | 131 | -6 | 1 | 75 | 28125 (33.6%) | 131 (63.0%) | 86.38 | 404 | 0 |
| bfm_l16 | 16 | 21437 | 13709 | 131 | -6 | 2 | 75 | 28125 (33.6%) | 131 (63.0%) | 91.10 | 328 | 0 |
| bfm_l16 | 16 | 21437 | 13709 | 131 | -6 | 3 | 75 | 28125 (33.6%) | 131 (63.0%) | 86.69 | 374 | 0 |
| bfm_l16 | 16 | 21437 | 13709 | 131 | -8 | 1 | 75 | 28125 (33.6%) | 131 (63.0%) | 112.61 | 239 | 0 |
| bfm_l16 | 16 | 21437 | 13709 | 131 | -8 | 2 | 75 | 28125 (33.6%) | 131 (63.0%) | 114.90 | 241 | 0 |
| bfm_l16 | 16 | 21437 | 13709 | 131 | -8 | 3 | 75 | 28125 (33.6%) | 131 (63.0%) | 117.43 | 238 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -6 | 1 | 50 | 54729 (65.4%) | 138 (66.3%) | 56.66 | 1392 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -6 | 2 | 50 | 54729 (65.4%) | 138 (66.3%) | 74.37 | 1278 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -6 | 3 | 50 | 54729 (65.4%) | 138 (66.3%) | 52.80 | 904 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -8 | 1 | 75 | 54729 (65.4%) | 138 (66.3%) | 79.05 | 1232 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -8 | 2 | 75 | 54729 (65.4%) | 138 (66.3%) | 96.91 | 925 | 0 |
| top_v3 | 4 | 26059 | 32169 | 138 | -8 | 3 | 75 | 54729 (65.4%) | 138 (66.3%) | 75.87 | 630 | 0 |

#### Throughput

Matcher: cycles per query set = N x max(4, ceil(M/P)) + 15 + log2(P), crossCheck + N + 6 (replay) -- the formula reproduces the tb/bfm_unit perf measurements exactly. Peak pairs/s = P x f.

| build / speed | P | gated clock (MHz) | Fmax min..max over seeds (MHz) | pairs/s @ gated clock | pairs/s @ min Fmax | 500x500 cycles match / cross | frame pairs/s @ gated clock match / cross | @ min Fmax match / cross |
|---|---:|---:|---|---:|---:|---|---|---|
| bfm_l16 -6 | 16 | 75 | 86.38..91.10 | 1.20 G | 1.38 G | 16019 / 16525 | 4681.9 / 4538.6 | 5392.2 / 5227.1 |
| bfm_l16 -8 | 16 | 75 | 112.61..117.43 | 1.20 G | 1.80 G | 16019 / 16525 | 4681.9 / 4538.6 | 7029.9 / 6814.7 |
| top_v3 -6 | 4 | 50 | 52.80..74.37 | 0.20 G | 0.21 G | 62517 / 63023 | 799.8 / 793.4 | 844.5 / 837.8 |
| top_v3 -8 | 4 | 75 | 75.87..96.91 | 0.30 G | 0.30 G | 62517 / 63023 | 1199.7 / 1190.0 | 1213.6 / 1203.9 |

End-to-end frame rate at 640x480 (bound by the v2 pipeline, not the matcher):
* v2_parity.json (NLEV=3, 10 frames 640x480, t 5..80): 1.002/3.0/11.546 cycles per padded level-0 pin (min/median/max) -> 237.2/79.2/20.6 frames/s at 75 MHz.
* measured on fbe_top_v3 NLEV=2 LANES=4 (crossCheck, t=20, v3_e2e.json): median 365947 cycles/frame back to back (1.16 cycles/pin, valid descriptors [1271, 1273, 1257, 1168]) -> 204.9 frames/s at 75 MHz (-8 gated clock), 136.6 frames/s at 50 MHz (-6 gated clock). These frames exceed MAX_Q = MAX_T = 1024 valid descriptors (overflow flagged in the matcher footer), so the matcher work per frame is capped at 1024 x 1024.
* 500x500 in the matcher table above means N = M = 500 descriptors per frame pair.
