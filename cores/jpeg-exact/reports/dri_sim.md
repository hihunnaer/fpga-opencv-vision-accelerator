# v4.2 R1-R3: encoder RTL with RESTART (DRI / RSTn) == Pillow restart_marker_blocks

* R1: 120 frames (gray / 4:4:4 / 4:2:0; 60 OPTIMIZE, 60 baseline; q 1..100; intervals 1..65535 MCUs; 1972 RSTn markers in total), random TVALID gaps and TREADY profiles: **120/120 byte-exact** (golden == Pillow: 120/120; RESTART readback 120/120)
* R2: decoder RTL on every file, pixels == Pillow decode: **120/120**
* R3 directed: dri_then_no_dri_and_readback ok, optimize_dri_then_baseline_dri ok, progressive_ignores_restart ok, optimize_restart_changed_after_pass1 ok, gray_interval_1_slow_sink ok

| mode | opt | frames | exact | RSTn markers |
|---|---|---|---|---|
| gray | no | 20 | 20 | 541 |
| gray | yes | 20 | 20 | 202 |
| 444 | no | 20 | 20 | 418 |
| 444 | yes | 20 | 20 | 672 |
| 420 | no | 20 | 20 | 97 |
| 420 | yes | 20 | 20 | 42 |

Overall: **PASS** (3.8 s)
