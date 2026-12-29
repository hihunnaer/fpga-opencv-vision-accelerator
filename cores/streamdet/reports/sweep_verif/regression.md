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
| b | 2 | bp_s1 | bp_s1 | random | random | 1 | 605533 | 163840 | 88 | 357 (269) | 0 | 2560 | 0 | 0/0 | 303080 | 3.379 | [1, 1, 1, 1] | PASS |
| c | 2 | errors_rand | errors | random | random | 12 | 659789 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 222056/222056 | 263671 | 2.678 | [1, 1, 1, 1] | PASS |
| d | 2 | stream128 | stream | periodic | one | 1 | 1104779 | 524288 | 32 | 120 (88) | 0 | 8192 | 0 | 0/0 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| d | 2 | sizes_periodic | sizes | periodic | one | 1 | 619909 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 0/0 | 0 | 2.096 | [1, 1, 1, 1] | PASS |
| e | 2 | sva_fuzz | fuzz_s1 | random | random | 48 | 178350 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 81839/81839 | 89295 | 4.014 | [1, 1, 1, 1] | PASS |
| d | 2 | lat16 | lat16 | periodic | one | 1 | 75781 | 12288 | 3 | 34 (31) | 0 | 192 | 0 | 0/0 | 0 | 2.000 | [1, 1, 1, 1] | PASS |
| a | 8 | real200 | real200 | always | one | 1 | 26287438 | 3276800 | 200 | 708 (508) | 0 | 51200 | 0 | 22935633/22935633 | 0 | 7.999 | [1, 1, 1, 1] | PASS |
| b | 8 | bp_s1 | bp_s1 | random | random | 1 | 1394850 | 163840 | 88 | 357 (269) | 0 | 2560 | 0 | 762898/762898 | 697273 | 8.164 | [1, 1, 1, 1] | PASS |
| c | 8 | errors_rand | errors | random | random | 12 | 2486207 | 227215 | 51 | 407 (356) | 0 | 4692 | 0 | 2020798/2020798 | 995266 | 10.703 | [1, 1, 1, 1] | PASS |
| d | 8 | stream128 | stream | periodic | one | 1 | 4268245 | 524288 | 32 | 120 (88) | 0 | 8192 | 0 | 0/0 | 0 | 8.000 | [1, 1, 1, 1] | PASS |
| d | 8 | sizes_periodic | sizes | periodic | one | 1 | 2324501 | 271360 | 90 | 217 (127) | 0 | 4240 | 0 | 0/0 | 0 | 8.367 | [1, 1, 1, 1] | PASS |
| e | 8 | sva_fuzz | fuzz_s1 | random | random | 48 | 560611 | 31388 | 147 | 340 (193) | 0 | 950 | 0 | 445340/445340 | 280412 | 15.989 | [1, 1, 1, 1] | PASS |
| d | 8 | lat16 | lat16 | periodic | one | 1 | 152463 | 12288 | 3 | 34 (31) | 0 | 192 | 0 | 0/0 | 0 | 8.000 | [1, 1, 1, 1] | PASS |

Vector sets (`tb/verilator/make_vectors.py`):

| vectors | phases (W x H, THRESH) | input beats | frames | det beats | footers | ERR | DROP |
|---|---|---|---|---|---|---|---|
| bp_s1 | 128x128@-32768, 16x16@-32768, 32x32@-32768 | 163840 | 88 | 269 | 88 | 0 | 0 |
| errors | 128x128@-32768, 32x32@-32768, 16x16@-32768 | 227215 | 51 | 356 | 51 | 30 | 24 |
| fuzz_s1 | 16x16@-32768, 24x16@-32768, 32x24@-32768, 40x16@-32768 | 31388 | 147 | 193 | 147 | 102 | 92 |
| lat16 | 16x256@-32768 | 12288 | 3 | 31 | 3 | 0 | 0 |
| real200 | 128x128@-118 | 3276800 | 200 | 508 | 200 | 0 | 0 |
| sizes | 16x16@-118, 64x128@-118, 128x64@-118, 32x48@-32768, 128x128@-118, 16x16@-32768, 128x16@-32768, 16x128@-32768 | 271360 | 90 | 127 | 90 | 0 | 0 |
| stream | 128x128@-118 | 524288 | 32 | 88 | 32 | 0 | 0 |

Totals: 14 runs, 47328130 simulated clocks, 4366 m_axis beats and 144052 head cells compared, 0 + 0 mismatches.

Always-valid clocks per accepted pixel (`real200`, 200 frames, tready=1): F=2: 1.9999, F=8: 7.9994

See also reports/latency.md, reports/fifo_occupancy.md, docs/verification.md.
