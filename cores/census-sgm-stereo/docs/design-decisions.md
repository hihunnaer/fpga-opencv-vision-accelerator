# Design decisions

The tables below use measurements recorded for the indicated RTL revisions.

## 1. The loop-carried recurrence sets Fmax

The horizontal path `L_H(x,y,d)` needs `L_H(x-1,y,·)` **and its minimum** `m(x-1)` from the previous clock: at one
pixel per clock this is a single-cycle loop that no amount of pipelining can open (adding a register changes the
recurrence). `rtl/path_h.sv` keeps the loop exactly minimal:

```text
L[d], m registers -> per d: min(L[d], L[d-1]+P1, L[d+1]+P1, m+P2) - m + C[d]   (7-8 b add/compare)
                  -> 64-input min tree (6 levels of 6-bit compare+mux) -> L[d], m registers
```

Measured on LFE5U-85F-6 (nextpnr-ecp5 0.6) [reports/ppa.md]:

| Configuration | LUT4 | DP16KD | post-route Fmax | bad-2 (Motorcycle) |
|---|---|---|---|---|
| D=64, PATHS=4 (3 seeds) | 19,819 | 71 | median 25.17 MHz, max 25.64 MHz; 20 MHz gate met on all 3 seeds | 10.30 % |
| D=64, PATHS=3 (no H loop) | 16,102 | 71 | 32.46 MHz | 11.78 % |
| D=32, PATHS=4 | 10,760 | 38 | 28.81 MHz | 63.40 % |

Critical path of the D=64 / PATHS=4 build: 13.2 ns logic + 25.5 ns routing (seed 1); see reports/ppa.md for the source/sink cells. It runs `lp1 register -> lohi compare -> step ->
64-input min tree -> m register`, i.e. exactly the loop, and about two thirds of it is routing (13 ns logic vs 25-28 ns
routing on the three seeds): 64 lanes fan into one min tree and the result fans back out to all 64 lanes, so the loop
is as much a placement problem as a logic-depth problem. PATHS=3 has the same logic depth elsewhere but only
16 ns of routing on its critical path.

**Measured iteration (v1.1 → v1.2).** The first routed build (v1.1) met
20 MHz on all three seeds (23.22 / 22.80 / 24.73 MHz). But the critical-path report showed that for D64/PATHS=3
(25.97 MHz) and D32 (23.56 MHz) the limiter was **not** the H loop. It was `W register -> x == W-1 -> median
clamp mux -> 19-exchange median network`, all in one cycle, so the PATHS ablation measured the median instead of
the recurrence. v1.2 changes three things, keeping the golden unchanged and re-running every regression:
- the border flags are precomputed when a column enters the shift register (census and median);
- the median network is split over two stages;
- the H step is rewritten as `min(u + (C-m), C+P2)` with `u = min(L, Lp1(d-1), Lp1(d+1))` and `Lp1 = L+P1`
  registered outside the loop. This is legal because every candidate is >= m: `C + min(u, m+P2) - m =
  min(C+u-m, C+P2)`.

The numbers in the table above are v1.2.

**Why the diagonal paths are feed-forward.** TL, T and TR depend only on row `y-1`, which was finished `W` clocks
earlier. Their recurrence is "read previous row word, add, compare, write": it can be pipelined freely (the only
constraint is the write-delay rule in docs/spec.md §5). The single-cycle loop exists only in the horizontal path.
That is why PATHS=3 is a meaningful ablation: it removes the loop and costs **1.5 points of bad-2** (10.30 % → 11.78 %).

**What would raise Fmax** (stretch, not done): interleave two rows so that the H loop has two cycles per
iteration (each row's recurrence advances every other clock), or run at II = 2. Both keep the golden unchanged.

## 2. Path memory: bandwidth, not capacity, sets the EBR count

Each diagonal path stores, per column, `{m, L[0..63]}` = 6·64 + 6 = **390 bits**. Per pixel the three paths read
**3 x 390 = 1,170 bits** and write another **1,170 bits**. A DP16KD in 1024 x 18 mode moves 18 bits per port per
clock, so a 390-bit word needs **22 banks per path in parallel**, 66 for the three paths (+4 census, +1 median = 71,
exactly what synthesis reports). Capacity alone would need far less at W = 741: 741 x 390 = 289 kbit ≈ 16 EBR.
The banks are written explicitly (`rtl/sdp_banked.sv`) as simple-dual-port memories; a true dual-port with two
write ports is not mapped to EBR by Yosys and would explode into LUTs.

## 3. Bit-width bound

`min(L(q,d), L(q,d±1)+P1, m+P2) - m` is in `[0, P2]` because every candidate is `>= m` and `m+P2` is a candidate.
So `L <= C + P2 <= 24 + 39 = 63` → **6 bits** if `P2 <= 39`; the P2 register clamps larger writes and sets a sticky
bit. `S <= 4 x 63 = 252` → **8 bits**. The step is computed in 8 bits and the two top bits are asserted zero:
proved with abc pdr on D=4/8 instances [reports/formal.json], asserted in every D=64 simulation (`SIM_ASSERT`).
Observed on Motorcycle: max L = 48, max S = 192.

## 4. Census 5x5 vs 7x7

| Census | bits | bad-2 (Motorcycle, 4 paths) | cost |
|---|---|---|---|
| 5x5 | 24 | 10.30 % | 24-input popcount per d, 6-bit L |
| 7x7 (P1,P2 = 4,24) | 48 | 10.51 % | 48-input popcount per d (2x), 7-bit L, 2x line buffers |
| 7x7 (P1,P2 = 8,48) | 48 | 10.13 % | same, P2 > 39 needs 7-bit L |

[reports/ablations.json] 7x7 does not buy quality on this pair, but doubles the popcount/XOR logic (64 x 48 bits)
and the census line buffers. 5x5 is the better point.

## 5. 4-path single pass vs 8-path (model only)

8-path SGM adds right→left and the three bottom-up paths. These run in the opposite raster direction, so the
cost volume or S must be stored for the whole frame and re-read: 741 x 500 x 64 x 8 b = **190 Mbit** — external
DRAM. Model result: 8-path bad-2 **9.18 %** vs 4-path 10.30 % [reports/ablations.json]. A gain of
1.12 points does not justify a frame-sized DRAM buffer and a second pass; a single-pass, line-buffered
4-path design is the natural fit for a streaming FPGA/ASIC block (for context: NVIDIA VPI's stereo disparity
estimator is SGM-based, so the algorithm family is product-relevant).

## 6. Edge replication without bubbles

The census window lags the input by `2W+2` ticks. Its last two centres in a row (x = W-2, W-1) are produced while
the input stream is already in columns 0 and 1 of the next row; the horizontal clamp mux selects only the
shift-register columns s1..s4 that still belong to the centre's row, so no stall or blanking is needed inside a
frame. Vertical replication is a mux on the line-buffer outputs driven by `clamp(y_c + k, 0, H-1)`.

## 7. Back-pressure: one global clock enable plus a 2-entry skid buffer

Every register advances on `ce`. `ce` is allowed when the output skid buffer has a free entry, decoded from its
registered count (`ce_ok = cnt != 2`), so `m_axis_tready` never reaches the ~8k clock-enable fan-out
combinationally. `s_axis_tready = ce_ok & enable & accepting-state` never depends on `s_axis_tvalid`.
Verified with 8 TVALID/TREADY profiles (30-100 % duty, random and bursty) in every regression and by formal
AXI4-Stream properties [reports/formal.json].

## 8. Verification strategy (why the numbers can be trusted)

* Golden first, frozen before RTL (git history): vectorized NumPy vs an independent Python-int loop on 50 random
  frames (0 mismatches), gray formula vs `cv2.cvtColor` on 2,000,000 colours, median vs `cv2.medianBlur`.
* External oracles: Middlebury ground truth and OpenCV StereoSGBM / StereoBM on the identical mask.
* RTL == golden on every pixel: 104 random D=16 frames, 12 procedural D=64 frames, the full Motorcycle pair
  (median on/off + 4 radiometric variants), error-injection frames.
* Row-buffer shadow model on every consumed read; 0 violations.
* Mutation test: 38/38 planted SGM bugs fail the regression (docs/bug_log.md #8 and #9 explain two that were initially
  masked).

## 9. Stretch: II=2, LR check, uniqueness, sub-pixel

**II=2 (two clocks per pixel).** The horizontal loop is split into the tick cycle (`L, L+P1, m -> step -> L`, plus
the first two min-tree levels into 16 partial minima) and the cycle after it (`16 partial minima -> m`,
`L -> L+P1`). The diagonal paths register the EBR output in the off cycle. The iterations, all on one seed at
`--freq 50` with `--timing-allow-fail`, each moved the critical path somewhere new:

| Step | Post-route Fmax | Critical path after the step |
|---|---:|---|
| II=1 baseline (v1.2) | 25.15 MHz (median of 3) | H loop, 1 cycle |
| II=2: loop split, EBR output registered, pipelined diagonal min tree and WTA | 42.44 | census vertical clamp (y -> clamp -> row mux) |
| census/median row selects moved to the input side | 33.82 | frame-guard tick outputs -> new clamp logic (worse) |
| row selects computed from the registered y, extra census stage | 38.40 | second loop cycle: 64-input min tree (8.8 ns logic + 17.2 ns routing) |
| first two tree levels moved into the tick cycle | 39.95 | first loop cycle: step + 2 tree levels (8.6 ns logic + 16.4 ns routing) |
| **v1.4:** H: `u = min(L, L(d+-1)+P1)`, `u + C` and `C + P2` moved to the off cycle (C of the next tick is already stable) | 43.94 | median network, second stage |
| median `med9_b` split over two stages (II=2 build only, +1 tick) | 44.61 | diagonal step: P2 fan-out (4.2 ns net) + full step |
| diagonal: `min(Lq, mq+P2, Lq(d+-1)+P1)` in the off cycle, straight from the EBR | 44.12 | off cycle: EBR clock-to-out (5.8 ns) + bank mux + add + 2 compares |
| diagonal rebalanced: off cycle `min(Lq(d-1), Lq(d+1))` and `mq + P2` only | 48.31 | median row-select clamp arithmetic (`y -> clamp -> j`) |
| median row selects reduced to two equality tests (all builds) | 51.02 | census vertical clamp arithmetic (`y -> clamp -> j`) |
| census row selects reduced to equality tests on registered H-1, H-2 (all builds) | **57.86 / 52.60 / 51.59** (gate `--freq 50`, 3 seeds, no `--timing-allow-fail`) | H off cycle: `L(d+-1)+P1` carry chain -> 64-input min tree -> `m` (2-5 ns logic, 12-17 ns routing) |

Final runs (RTL v1.4) [reports/ppa.md]:

| Build | II | LUT4 | FF | DP16KD | MULT18 | post-route Fmax (median / max) | gate | Mpixel/s |
|---|---:|---:|---:|---:|---:|---|---|---:|
| D=64, PATHS=4 | 1 | 19,819 | 8,580 | 71 | 0 | 25.17 / 25.64 MHz | 20 MHz, 3/3 seeds | 25.17 |
| D=64, PATHS=4, II=2 | 2 | 19,653 | 15,861 | 71 | 0 | 52.60 / 57.86 MHz | **50 MHz, 3/3 seeds** | 26.30 |
| D=64, PATHS=4, LR + uniqueness + Q4 | 1 | 23,690 | 14,778 | 72 | 10 | 22.27 MHz (1 seed) | report | 22.27 |

**Result: the 50 MHz target is met.** All three seeds pass `--freq 50` without `--timing-allow-fail` (51.59 to
57.86 MHz). Because II=2 halves the pixel rate, the gain in pixels per second is small: 26.30 Mpixel/s against
25.17 for II=1 (+4.5 %), for the same LUT4 and EBR and about 7.3 k more flip-flops (the off-cycle registers). So
II=2 is now on the Pareto front, but only just. The remaining critical path is still mostly routing (12-17 ns of
about 19 ns): the 64 lanes fan into one min tree on a half-full device. The two-row interleave (one pixel per
clock at ~50 MHz, so about twice the pixel rate) is still the right next step. It needs the raster to be reordered
(census, diagonal row buffers, median and an output re-order buffer), so it stays future work.

What changed from v1.3 (40.83 MHz) to v1.4: the per-tick work in each loop was cut to one add and one or two
compares, with everything that depends only on values stable since the previous tick (C, L(d+-1), m + P2) moved
into the off cycle, and the census and median row selects were reduced from clamp arithmetic to equality tests on
registered constants. Each step is in the table above. The golden model did not change, and every II=2 suite
(random, errors, regs, stretch) is bit-exact with CYCLES exactly 2x.

**LR check without a second aggregation.** The right view comes from the same S volume by a diagonal search,
`dR(xr) = argmin_d S(xr+d, d)`. A D-entry accumulator array shifts once per pixel. Entry k only accepts a
candidate when `k <= x`, so entries that belong to the previous row finish untouched, and the final value leaves
the array after D-1 ticks. A D-deep register chain then gives the left pixel its `dR(x - dL)` at a fixed latency
`D - WTA_LAT + 1`. The invalid flag travels through the median line buffer as one extra bit next to the row-1 slot,
so the median and the flag stay aligned with no extra delay line. Cost and result: [reports/ppa.md],
[reports/stretch_quality.md]. Bad-2 on the remaining pixels drops from 10.30 % to 5.63 %, with 7.3 % of pixels
invalidated.

**Sub-pixel without a divider.** The parabola offset is bounded: `|a - b| <= (a + b - 2c)` because c is the
minimum, so the Q4 offset is in [-8, 8]. A bank of 17 comparisons `k * 2den <= 32(a-b) + den` gives the exact
floor, which is cheaper than a pipelined divider at one pixel per clock. Bad-0.5 drops from 31.95 % to 23.73 %
(18.62 % with the median on the Q4 values).

**Mutation testing found a near-equivalent mutant.** Removing the same-row mask from the right-view
accumulator changes nothing on every frame I tried. The reason is structural: a candidate that leaks in from the
next row has `d > x`, so `C = 24` on every path and `S >= 96`, and it can only win against a previous-row minimum
above 96. The mask stays (the golden definition needs it). The mutant is reported as near-equivalent, with that
argument, instead of being silently dropped.

## 10. Stretch 5: census 7x7, D = 128, and a folded variant for the LFE5U-25F

**Census 7x7 at the same datapath width.** A 48-bit census code doubles the Hamming cost range (0..48). Carrying
that through means a 6-bit cost, a 7-bit L and a 9-bit S, so every path module, row-buffer word and formal bound
changes. Instead the 7x7 build uses `C = popcount48 >> 1` (0..24). Everything after the cost unit is unchanged:
`CENSUS_R = 3` only swaps the census module (`rtl/census_win.sv`, a generic radius-R implementation) and the
cost function, and moves the frame-drain cut-off one row. Measured on Motorcycle, RTL output
[reports/stretch5_quality.md]:

| build | bad-2 % (x >= 64) | bad-2 % (x >= 128) |
|---|---:|---:|
| 5x5, D=64 (default) | 10.30 | 9.82 |
| 7x7 (cost >> 1), D=64 | 10.14 | 9.61 |
| 5x5, D=128 | 18.58 (x < 128 invalid) | 9.98 |
| 7x7 (cost >> 1), D=128 | 18.37 (x < 128 invalid) | 9.75 |

The halved cost loses nothing: the full-width 7x7 model at P1/P2 = 8/48 gives 10.13 %, and needs P2 > 39, which
breaks the 6-bit L bound. The 7x7 build is 0.16 points better for +5.1 k LUT4 (+26 %), +2.1 k FF and 2 more DP16KD; post-route 24.72 MHz on one seed, about the same as 5x5 (25.17 median) [reports/ppa.md].

**D = 128.** The design was already parameterised up to D = 128, but it had never been built or tested. The new
`run_rtl.py bigd` suite covers 32 random frames with disparities up to 127 (W = 100..1024, every back-pressure
profile, P1/P2 extremes) and the full Motorcycle pair, with 0 mismatches for both 5x5 and 7x7. Motorcycle's
ground truth stops at 60 px, so D = 128 only costs columns there. Yosys synthesis: 37,261 LUT4, 14,639 CCU2C,
15,433 FF and 134 DP16KD. That is about 80 % of the 85F's logic slices, roughly twice D = 64. With all four paths it does not place on the 85F (83,606 of 83,640 TRELLIS_COMB after packing). With three paths (TL, T, TR; no horizontal path) it fits: 30,855 LUT4, 13,854 FF, 134 DP16KD, 64,273 TRELLIS_COMB (76 %), 31.05 MHz on one seed [reports/ppa.md].

**Folded variant (P = 16 disparities per cycle) for an LFE5U-25F. Not built; estimate only.** The 25F has
24,288 LUT4 slices, 56 DP16KD (1,008 kbit) and 28 MULT18. The fully parallel D = 64 design uses 44,021 slices,
so it cannot fit. Folding processes the 64 disparities of a pixel in 4 consecutive cycles of 16 lanes:

* **Logic.** From the measured D = 32 (23,721 slices) and D = 64 (44,021) builds, each disparity lane costs about
  0.63 k slices on top of about 3.4 k fixed. Sixteen lanes plus about 2–3 k for folding (chunk muxes, a 384-bit
  previous-pixel L register per path, running min/argmin over the 4 chunks) gives about 15–17 k slices, 62–70 %
  of the 25F.
* **Memory.** The diagonal paths still store 3 x 64 x 6 = 1,152 bits per column, now as 4 words of 288 bits.
  In 512 x 36 mode that is 8 DP16KD per 512 words. W = 640 needs a depth of 2,560, i.e. 40 DP16KD. Add 4 for
  the census line buffers and 1–2 for the median: about 46 of 56. W = 741 (Motorcycle) needs about 54, so the
  practical limit is about 760 columns.
* **Loop.** Chunk k of pixel x needs `L(x-1, 16k-1 .. 16k+16)` and `m(x-1)`. `m` is complete one cycle after
  the last chunk of x-1, so the H loop is the 16-lane step plus a 16-input min plus the running-min update. That
  is shorter than the 64-input loop. My estimate is 35–45 MHz at -6, i.e. **9–11 Mpixel/s: 24–30 fps at
  741x500, 29–36 fps at 640x480**. This is an estimate, not a measurement.
* **Verification.** The golden model is unchanged (folding is an implementation detail), so all existing suites
  apply. The only new risk is the chunk boundary at d = 16k±1, which the random suite exercises naturally.

Why it was not built: the H, diagonal, WTA, LR and sub-pixel units all become time-multiplexed, and the
row-buffer addressing changes. That is a second datapath of about the same size as the current one, and none of
the existing P&R or formal results would carry over. Recommended order if it is needed: (1) fold the cost unit
and the 3 diagonal paths, keeping the H path parallel, and check how much fits on a 25F; (2) fold H and the WTA
with running minima; (3) move LR/sub-pixel to work on the 4 chunks.

## 11. v2.0: streaming rectification in front of census + SGM

SGM searches along image rows, so it only works if the two cameras are row-aligned. On the Motorcycle pair a row
offset of 0.5 / 1 / 2 px already raises bad-2 from 10.3 % to 13.9 / 32.3 / 68.9 % [reports/rectify_quality.md].

**Reference first.** `golden/rectify_ref.py` was compared with `cv2.remap` (OpenCV 5.1.0, pinned) before any RTL
existed: 26 images, OpenCV's own dense map, the compressed map, and uniformly random coordinates including the
outside of the image, 3 x 3.73 M pixels, 0 mismatches [reports/rectify_golden.json]. The RTL regressions then compare
with `cv2.remap` directly, not with my model.

**Map compression.** A dense CV_16SC2 + 10-bit fraction map is 42 bit x 741 x 500 = 15.6 Mbit per camera; the whole
LFE5U-85F has 3.7 Mbit of EBR. Lens distortion plus a small rotation is smooth, so only the cell corners are stored
and the hardware interpolates. Storing *offsets* instead of absolute coordinates changes nothing numerically (the
identity map is linear, hence exact under bilinear interpolation) and makes an all-zero memory the identity map.

| cell | nodes (741x500) | bits per camera | EBR per camera | max error (1/32 px) | mean error (1/32 px) |
|---|---:|---:|---:|---:|---:|
| 16 x 16 (default) | 1,584 | 50.7 k | 4 | **1** (0.031 px) | 0.18 |
| 32 x 32 (`G = 5`) | 425 | 13.6 k | 2 | 3 (0.094 px) | 0.31 - 0.39 |

(Fixed evaluation camera and 20 random cameras; error against OpenCV's own fixed-point map.) Both meet the 1/8 px
target. The error of linear interpolation is about `c^2/8 * f''`, so doubling the cell multiplies the curvature part
by four; at 16 x 16 only rounding is left. I kept 16 x 16: it costs 4 EBR in total and leaves headroom for stronger
lenses.

**Decompression without per-pixel multipliers.** Horizontally it is an accumulator (`acc += V(gx+1) - V(gx)`).
Vertically a 5-clock serial FSM computes one V per 16 pixels and runs ahead through a 4-entry FIFO, so four small
multipliers serve both cameras. A new row costs two bubbles.

**How many rows to buffer.** For output row y the reader needs source rows `y-U .. y+Dn`.

* *Writer rule* (nothing still needed is overwritten): row r replaces row r-N, so r may be written once
  `r - N < y_lo - U`, i.e. `r <= y_lo - U + N - 1`, where `y_lo` is the oldest output row that has not issued its reads.
* *Reader rule* (nothing is read too early): pixel (x, y) waits until its lowest needed row is completely written.
* *No deadlock*: the reader at y waits for row `y+Dn` at most; the writer may write it if `y+Dn <= y-U+N-1`, so
  **N >= U + Dn + 1**. One more row lets the writer keep running while the reader works on row y, so full rate
  needs `U + Dn + 2`.

The evaluation camera has U = 12 and Dn = 15, so N = 28 (29 for full rate), rounded up to **32**. All 20
random cameras also fit into 32 rows at 741x500 and 640x480. Stronger misalignment needs `LOGN = 6`, which is a parameter
and is tested. Without the one spare row the design still works but at about half rate (spec section 9). Waiting for a complete row
rather than for the exact pixel costs at most one row of latency and saves two column comparators per lane.

**The node memory is a limit too.** 2,048 nodes cover 1024x480 but not 1024x768. The first version wrapped around
silently there (found in review: 286,704 wrong pixels, STATUS = 0). The node index is now computed at full width, and a
frame that runs past the memory raises STATUS[6]; `NA = 12` (tested at 1024x768) or `G = 5` lifts the limit.

**A wrong U cannot hang the design.** The reader only waits for rows inside the window, and the writer is always
allowed to fill the window, so progress is unconditional. Rows outside the window read 0 and raise a sticky flag.
The `rect_miss` suite runs with deliberately wrong U and checks the exact output.

**Four neighbours per clock from single-read-port RAM.** Any 2x2 block contains one pixel of each (row parity,
column parity) class. Each class is its own bank: 16 x 512 x 8 bit = 8192 x 8 = 4 DP16KD (2048 x 9). The even-row bank
is addressed with `(sy+1) >> 1`, the odd-row bank with `sy >> 1`, the same for columns, and two parity bits swizzle
the result. Per camera 4 banks x 4 = 16 EBR, plus 4 for the node map (2048 x 32 bit). Total
`2 x (16 + 4) = 40`, and synthesis reports 71 + 40 = 111. By capacity alone 32 rows x 1024 x 8 bit also needs
14.2 EBR per camera, so here, unlike the SGM row buffers, capacity and not bandwidth sets the count.

**Two read lanes or one shared?** The two cameras share the writer (same address), the raster position, the map FSM
and the interlock. The read lane (coordinate check, line buffer, bilinear unit) is duplicated. Time-multiplexing one
lane would save about 5 multipliers and a few hundred LUTs but not one EBR, because both images must be stored
anyway, and it would need two reads per pixel from each bank, i.e. a 2x clock or half the pixel rate. EBR is the
expensive part, so the lane is duplicated.

**Frame gap.** The reader finishes `Dn + 1` rows after the last input pixel, and the next frame is accepted only
then (its first rows would overwrite rows still in use). That is 16 rows of 500; with the two
bubbles per row the measured overhead is 3.5 % (383,358 clocks for 370,500 pixels), against 0.6 % for SGM alone.
Overlapping two frames in the buffer is possible (the writer rule still holds with a running row counter) but then the
map registers and the framing repair need double buffering; not built.

**Result** [reports/rectify_quality.md], bad-2 on Motorcycle, D=64:

| | not rectified | RTL rectified | original rectified pair (v1.x) |
|---|---:|---:|---:|
| GT known, x >= 64 | 93.88 % | **12.05 %** | 10.30 % |
| the same, source pixels seen by both raw cameras | 93.89 % | **11.26 %** | 10.34 % |

Most of the 93.88 % is a constant row and column offset, which a single shift could fix. The fair baseline is therefore the
raw pair after the *best constant shift* of the right image, scored against the true raw offset: **64.32 %**. Rotation and
distortion vary over the image, so no single shift can remove them. The 1.75 points between RTL-rectified and original have two causes: 0.8 points are border pixels the
rotated cameras never saw, the rest is the double resampling of this synthetic test (rectified -> raw by bicubic,
raw -> rectified by bilinear), which a real camera does not have.

**Area and timing** [reports/ppa.md]. The front end alone takes 2,127 LUT4, 2,281 FF, 40 DP16KD and 14 MULT18X18D and reaches
78.24 MHz (one seed). In the full design the difference to v1.x is +1,389 LUT4, +2,204 FF, +40 DP16KD, +14 MULT18X18D; Fmax is
24.29 / 24.32 / 25.03 MHz on three seeds against 24.90 / 25.17 / 25.64, because the critical path is still the
horizontal recurrence and the rest is placement. The 20 MHz gate passes on 3/3 seeds without `--timing-allow-fail`.

With the II=2 engine the three seeds give 54.73 / 49.64 / 53.30 MHz. The initial run used a 50 MHz gate, like the
v1.4 II=2 build, and **seed 2 missed it**. The gate was not lowered and the seed was not exchanged: the configuration is now a
report run that states 2/3. The figure to quote for it is the worst seed, 49.64 MHz.
