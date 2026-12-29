# CCL chain demo: RTL vs golden (bit-exact)

`depth_ccl_chain` (MAX_W=64, MAX_H=64, MAX_LABELS=255, Verilator) against `golden/ccl_ref.py`; every output record (box words + trailer, TUSER, TLAST) compared. Seeds [0, 1, 2] (0 = full speed; >0 = random input gaps and output stalls). Category `big` runs on a second build (MAX_W 256, MAX_H 160, 255 labels) for the 15-bit count saturation.

| category | stimuli | frames/seed | boxes/seed | overflow | truncated | too wide | too tall | saturated counts | runs | mismatches | violations | failures | max input stall (clk) | max pixel period, seed 0 (clk) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| scenario | 6 | 608 | 2289 | 0 | 0 | 0 | 0 | 0 | 18 | 0 | 0 | 0 | 1284 | 22 |
| directed | 1 | 56 | 1551 | 5 | 5 | 8 | 2 | 0 | 3 | 0 | 0 | 0 | 2336 | 19 |
| random | 8 | 2000 | 26279 | 89 | 0 | 0 | 0 | 0 | 24 | 0 | 0 | 0 | 3652 | 19 |
| big | 1 | 12 | 55 | 4 | 0 | 0 | 0 | 5 | 3 | 0 | 0 | 0 | 1254 | 19 |

**Total: 2676 frames x 3 seeds = 8028 frame runs, 30174 boxes per seed, 0 mismatches, 0 violations, 0 harness failures.**

Random shape families (frames): blobs 121, border 125, checker 117, checker2 110, dots 112, e_comb 118, empty 128, full 126, hstripes 110, random 260, spiral 124, staircase 103, u 112, u_nested 119, vstripes 124, w_comb 91

Golden cross-check vs `scipy.ndimage.label` (8-connected, find_objects): 574 frames without label overflow, 0 mismatches; on uneven / too-wide lines (zero-padded, cropped to MAX_W): 600 frames, 0 mismatches.

Max input stall = longest TVALID && !TREADY run (includes end-of-frame emission and output stalls). Max pixel period = longest accept-to-accept time of a non-SOF pixel with no record sent meanwhile (seed 0: pure pixel processing incl. parent-chain hops).

## Photons to boxes (`dtof_ccl_chain`, engine + threshold + CCL)

conf_th 16, depth_th 6000 mm, min_area 4, cfg_h = each frame's H (multiframe: register writes of frame k before its SOF, cfg_h switched when frame k's SOF depth word reaches the CCL). depth = words between engine and threshold vs the engine golden (.exp); boxes vs the CCL golden on that golden depth; on time = one untruncated packet per frame, each emitted after the frame's last depth word (max latency at seed 0: 237 clk).

**138 runs (69 cases incl. 4 multiframe x seeds 0, 1; 150 frames, 150 packets): on time in 138, depth words bit-exact in 138, box packets bit-exact in 138, 404432 depth words, 234 boxes.**

| case | seed | depth words | depth bit-exact | boxes | boxes bit-exact | sim s |
|---|---|---|---|---|---|---|
| h00_b0p05_n1000 | 0 | 3072 | True | 2 | True | 0.6 |
| h00_b0p05_n200 | 0 | 3072 | True | 2 | True | 0.6 |
| h00_b0p5_n1000 | 0 | 3072 | True | 2 | True | 0.7 |
| h00_b0p5_n200 | 0 | 3072 | True | 2 | True | 0.6 |
| h00_b2_n1000 | 0 | 3072 | True | 2 | True | 0.7 |
| h00_b2_n200 | 0 | 3072 | True | 2 | True | 0.7 |
| e_n0010 | 0 | 3072 | True | 13 | True | 0.6 |
| e_n0030 | 0 | 3072 | True | 2 | True | 0.6 |
| e_n0100 | 0 | 3072 | True | 2 | True | 0.6 |
| e_n0300 | 0 | 3072 | True | 2 | True | 0.6 |
| e_n1000 | 0 | 3072 | True | 2 | True | 0.6 |
| m00 | 0 | 1728 | True | 4 | True | 0.4 |
| m01 | 0 | 432 | True | 3 | True | 0.1 |
| m02 | 0 | 184 | True | 1 | True | 0.0 |
| m03 | 0 | 192 | True | 3 | True | 0.1 |
| (other rows: reports/json/ccl_bitexact.json) | | | | | | |
