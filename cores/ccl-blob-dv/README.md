# ccl-blob-dv — a verified streaming blob analyzer

**Equal to `cv2.connectedComponentsWithStats` (8-connectivity) on every 5x5 binary image — all 33,554,432 frames,
streamed back to back without reset with concurrent SVA running — and on 10,365 volume frames (825,483 blobs).**

An 8-connected, single-pass union-find connected-component labeller in SystemVerilog (AXI4-Stream in, blob records
out, AXI4-Lite control), closed with a UVM-style pyuvm environment, a bound concurrent-SVA checker, exhaustive
enumeration, SymbiYosys proofs and a per-method mutation kill matrix.

**v2.0** adds a LiDAR range-image front end (ground segmentation + atan-free link test) feeding a new link-gated
union-find core with 3D object records: see [v2.0](#v20-lidar-range-image-front-end) and [docs/spec_v2.md](docs/spec_v2.md).

| Evidence | Result |
|---|---|
| Exhaustive, every frame of 3x3, 4x4, 5x4, 5x5, 6x4, 8x3, 7x3, 1x20, 20x1 (back-to-back, no reset, SVA on) vs independent C++ BFS | **71.3 M frames, 0 mismatches** (5x5: 214 s in the v2.1 clean-room run, 4 vCPU) |
| Volume vs OpenCV (independent cv2.threshold/morphologyEx front end) and vs the cycle-exact model; random TVALID/TREADY | 10,365 frames, 825,483 blobs, **0 mismatches**; STALL_CYCLES equal on 10,350/10,350 frames |
| Extremes | exactly 4,095 labels OK, 4,096 -> overflow flag + next frame OK; union-find chains of depth 299; 1024x1024 frames; 20 malformed frames |
| pyuvm (UVM methodology), MAX_LABELS=256 build | 73/73 functional bins (100 %), 2,376 frames, 0 mismatches, 6 seeded runs |
| Concurrent SVA (Verilator `--assert`, `bind`) | 0 failures in every Verilator regression; all cover properties hit |
| Code coverage (Verilator) | line 98.2 %, toggle 92.5 % |
| Formal (SymbiYosys, 6-wide, small label table) | see [reports/formal.md](reports/formal.md) |
| Mutation (yosys `mutate`, cca_core + eof_scanner) | see [reports/mutation.md](reports/mutation.md) |
| ECP5 LFE5U-85F-6 (product build: 1024 wide, 4096 labels) | 2,853 LUT4, 34 DP16KD, 0 DSP; **79.7-85.5 MHz on 5 seeds** (gate 75 MHz met; 100 MHz target not met) |

![union-find merge, rendered from an RTL trace](docs/img/uf_merge_w.gif)

*Rendered from a Verilator VCD of `cca_core` on a W shape: provisional labels written to the row buffer (left), the
label row buffer (middle) and the merger table's parent pointers (right). A spiral version is in
[docs/img/uf_merge_spiral.gif](docs/img/uf_merge_spiral.gif).*

> **How this differs from earlier work.** *Sobel HLS* was a stateless window filter; *rtl-portfolio* measured
> mutation and coverage on small datapaths; *pcb-aoi* found defects in Python. Here the DUT has real data-dependent
> state (a merger table, rare merge chains, label exhaustion, state carried between frames), and the point is the
> verification method mix: which method finds which bug class, measured with a kill matrix — not the line buffer.

## Architecture
```
s_axis (8b gray; TUSER=SOF, TLAST=EOL; up to 1024x1024)
 -> frame_guard   early/late EOL, mid-frame SOF -> abort beat; config latched per frame; binarize v > THRESH
 -> skid -> morph_open3 (optional 3x3 opening: erode outside=1, dilate outside=0) -> skid
 -> cca_core      window A B C D (always roots), label row buffer LB (SDP), merger table MT (SDP),
                  feature table FT 121b (SDP RMW), run features in registers, overflow flag
     eof_scanner  walks labels 1..N, emits roots with area >= MIN_AREA, clears MT/FT
 -> record FIFO -> m_axis_blob (32b): 5 beats/blob {xmin,ymin} {w,h} area sum_x sum_y + 2-beat EOF marker
AXI4-Lite: THRESH POLARITY MASK_MODE MORPH_EN MIN_AREA WIDTH HEIGHT | BLOB_COUNT LABELS_USED STALL_CYCLES FRAME_COUNT STATUS(W1C) VERSION
```
* Union by smaller root (`MT[hi] = lo`), feature merge on union, first-hop path compression, at most one union per
  pixel. Every micro-op has a fixed stall cost (union 4, flush 3, find depth+3, row prep 4), so the golden model
  predicts STALL_CYCLES exactly. Contract: [docs/spec.md](docs/spec.md); design decisions:
  [docs/design-decisions.md](docs/design-decisions.md); code walkthrough (zh-TW):
  [docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md).
* Only simple-dual-port RAMs; all writes serialised by one stall FSM (a two-write-port 4096x12 merger table would
  be ~265k LUT4 on ECP5).

## Verification architecture
```
seeded generators (golden/stimgen.py) --+--> pyuvm env on Icarus: video / blob-record / AXI-Lite agents,
                                         |    sequence library, scoreboard vs model (a), cocotb-coverage
                                         +--> Verilator C++ harness (exhaustive / volume / random / regtest)
                                              + C++ BFS oracle + bound concurrent SVA (--assert)
oracles: (a) golden/ccl_model.py  (b) OpenCV  (c) tb/verilator/bfs_oracle.cpp  — (a),(c) each gated vs (b) first
formal/  : SymbiYosys (yosys-0.33 tag), clocked immediate-assertion mirror of the SVA + auxiliary counters
mutation/: yosys mutate -> mutant netlists -> kill matrix per method
```
Testplan with status: [docs/verification_plan.md](docs/verification_plan.md). Closure table:
[reports/verification_closure.md](reports/verification_closure.md). Bug log (RTL, checker and spec bugs, with the
first method that caught each): [docs/bug_log.md](docs/bug_log.md).

### Pre-RTL gates
| Gate | Result |
|---|---|
| model (a) == OpenCV | 300 images (salt, combs, U/W, spirals, lattices, ...), 44,694 blobs, 0 mismatches |
| BFS oracle (c) == OpenCV | 1,000 frames, 34,179 blobs, 0 mismatches |
| 3x3 opening == cv2.morphologyEx(MORPH_OPEN) | 500 masks incl. borders, 0 mismatches |

### Results figures
* Coverage-closure curve (pure random vs constrained-random vs directed): [reports/coverage/closure_curve.png](reports/coverage/closure_curve.png)
* Kill-matrix heatmap: [reports/kill_matrix.png](reports/kill_matrix.png)
* Blob overlays produced by the RTL on scikit-image sample photos and a synthetic PCB-defect mask (each panel checked
  == OpenCV): `make figures` renders `docs/img/overlays.png`. The rendered figure is **not committed** because it
  contains scikit-image sample photos, and one of them (`page`) has no stated licence (see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). The photos are loaded from the installed scikit-image package
  at run time.

## Application: PCB AOI hardware back end (stretch)

`apps/pcb_aoi/pcb_aoi.py` (`make pcb_aoi`) connects this core to a classical reference-comparison PCB inspection
flow, the approach of the author's separate pcb-aoi project; no code from that project is reused. Synthetic
640x480 boards (traces, pads with drilled holes, a copper pour) get 7 defect types: missing hole, mouse bite,
open circuit, short, spur, spurious copper and pinhole. Reference and test images each get their own blur, noise
and illumination gradient. `|test - ref|` is streamed into `ccl_top`
(THRESH=70, 3x3 opening on, MIN_AREA=8), and software classifies each returned box from the reference/test copper.

| Check (100 boards, 535 injected defects) | Result |
|---|---|
| RTL blob list == cv2.threshold -> morphologyEx -> connectedComponentsWithStats flow (boxes, areas, centroid sums) | 100/100 boards |
| RTL emission order == model | 100/100 |
| Each injected defect hit by exactly one RTL box / false alarms | 535/535 / 0 |
| Classifier on RTL boxes == injected type (all 7 types) | 535/535 |

![PCB AOI](docs/img/pcb_aoi.png)
Animated: `docs/img/pcb_aoi.gif`. Registration is out of scope (images are pixel-aligned). The
ground truth is checked by construction: a mouse bite must keep the trace connected and an open must split it. An
early version labeled a notch that cut a 6 px trace in two as a "mouse bite"; the classifier was right and the label was wrong.

## Stretch: label recycling + iCE40 UP5K VGA60 demo

A second core, `cca_core_rc` / `ccl_top_rc` (v1 RTL untouched), emits every blob **as soon as it is complete** —
at the end of the first row without its pixels (Bailey & Johnston 2007 / Klaiber et al. 2016 style) — and puts its
label(s) back on a free list. Label memory is sized by the image **width**: at most **floor((3W+1)/4)** labels are
ever alive, so 1,024 labels (a quarter of v1's FT) serve every image up to 1024x1024 (H <= MAX_W: the row counter is
log2(MAX_W) bits) with **every blob it can hold** — up to 262,144 per frame; the blob count is not limited by the
label memory. Contract and every difference to v1: [docs/spec_rc.md](docs/spec_rc.md); decisions:
[docs/design-decisions.md](docs/design-decisions.md) sections 10-11.

| Evidence (label-recycling core) | Result |
|---|---|
| Live-label bound | lemma (paper proof) + `scripts/live_bound_proof.py`: max T+A+A = floor((3W+1)/4) by exact DP for every W = 1..1024 and a rational potential-function certificate for **all W**; tight for every W |
| Model `golden/ccl_model_rc.py` (bit-, order- and cycle-exact) vs OpenCV | 320 images, 39,371 blobs, 0 mismatches, one persistent model; per-row lemma checked 5,592,970 times; 1024x64 and 1024x1024 spacing-2 lattices (16,384 / 262,144 blobs) without overflow |
| Exhaustive vs BFS oracle, back to back, SVA on | 3x3, 4x4 (+ random handshakes), 5x4, 1x20, 20x1, **5x5 (33,554,432 frames)**, and with LABEL_CAP exactly at the bound: 4x4 cap 3, 5x4 cap 4, **6x4 cap 4 (16,777,216)**: **0 mismatches**, no overflow; undersized 4x4 cap 2: overflow flagged, never silently wrong |
| Volume vs OpenCV + model (exact record order, peak, ALLOCS, STALL_CYCLES), random TVALID/TREADY | 10,368 frames, **1,839,973 blobs, 0 mismatches**; STALL_CYCLES equal on 10,358/10,358 (= every frame except the 10 aborted malformed ones; 0 uncompared frames, 0 unreadable result files — both fail the run); incl. 76,800- and 262,144-blob frames (marker field saturates, 32-bit BLOB_COUNT exact) and the bound witness reaching **exactly 768** live labels at W=1024 |
| Concurrent SVA `tb/sva/ccl_sva_rc.sv` (shadow label life cycle) | free-list invariants, release only of unreachable labels, live+free == capacity, live <= bound, exactly-once emission, stream stability, bounded stalls, H <= MAX_W: 0 failures in every run that binds it (ccl_top_rc harness: exhaustive, volume, random, coverage, mutation `sva` column; not bound in the core unit TB or the iCE40 sim); covers: [reports/coverage_rc/code_coverage_rc.md](reports/coverage_rc/code_coverage_rc.md) |
| Formal (abc bmc3, MAX_W=4, LABEL_CAP=3) | BMC PASS: every frame <= 1x3 to depth 66 (contains the complete label-reuse frame, cover witness at step 59), every frame <= 2x3 to depth 100, every frame <= 3x3 (unions, pending release) to depth 110 (the longest 3x3 frame, 101/101/101, hands over its marker at step 103, so the end-of-frame check of all 512 3x3 images is reached; the earlier depth 90 missed 20 of them). These PASS runs are restricted: input always valid, no back-pressure, no aborts; LABEL_CAP=3 makes "allocation never refused" tight only at W=4, where the runs (and all runs with back-pressure / bubbles / aborts) are UNKNOWN; covers REACHED (reuse, early record, pending release); larger environments UNKNOWN with depth — [reports/formal_rc.md](reports/formal_rc.md) |
| Mutation (54 source mutants of `cca_core_rc`, 6 kill columns) | **47 killed + 7 argued equivalent = 100 % of non-equivalent**; only the directed core test kills 4, only the undersized build kills 2 ([reports/mutation_rc.md](reports/mutation_rc.md), `reports/kill_matrix_rc.csv`, `mutation/equivalent_rc.md`) |
| Code coverage of the new modules (rc + iCE40) | line **98.89 %**, every rc SVA cover hit; toggle **87.42 % — 90 % target NOT met** (459 of the 584 unhit points are upper bits of 32-bit blob/alloc/stall and 16-bit demo counters); the flow gates on line >= 98 % + covers and reports toggle, so the shortfall no longer stops `make rc` |

**iCE40 UP5K VGA60 demo** (`rtl/ice40_vga_top.sv`, `make ice40`): pattern generator in 640x480@60 timing ->
binarize -> 4,096-entry pixel FIFO -> rc core (640 wide, 512 labels) -> overlay engine drawing the previous frame's
boxes into a 1-bit SPRAM frame buffer (double-buffered, cleared as displayed). One 25.125 MHz clock (the P&R critical path
is in the rc core, 29.1-30.0 MHz, so a 2x core clock is out of reach).

| iCE40 result | |
|---|---|
| Resources (SG48) | 3,159 LUT4, 1,288 FF, 29/30 EBR, 4/4 SPRAM, 1 PLL — [reports/ice40.json](reports/ice40.json) |
| Timing (nextpnr-ice40, no `--timing-allow-fail`) | 25.125 MHz required; 29.11-29.95 MHz on 5 seeds; icetime 29.27 MHz; `make ice40` writes the bitstream to `reports/ice40/ice40_vga_top.bin` (not committed) |
| Verilator, moving shapes, 300 frame periods | 301 frames: records == model (order) and OpenCV, STALL_CYCLES == model, every fed frame has its marker, overlay pixels == outline of the previous frame's boxes on 300/300 displayed frames, display == binarized pattern; **real time**: 0 drops / skips / late overlays, max 70 stall cycles per line, steady-state pixel-FIFO peak 45 of 4,096 (periods 1-299; budget: <= 160 stall cycles per line on average). Start-up transient: FIFO peak 510 in period 0 (the core initialises its 512-entry free list for 512 cycles after reset while the first frame is already arriving) |
| What breaks real time | per-line work 640 + stall must average <= 800 cycles: 4x4 blocks on an 8x8 grid (4,800 blobs: 1,056 cycles/line), period-2 stripes (3,520), spacing-2 lattice (2,084): the FIFO overflows, the frame is aborted and flagged (`framing_err`), already streamed boxes stay valid — measured in RTL and predicted by the model (reports/ice40_sim.json) |

![iCE40 VGA frame](docs/img/ice40_vga_frame.png)
*Displayed frame 3 of the Verilator run (RGB outputs of `ice40_vga_core`, 2x): red = boxes of frame 2 (one frame
behind the moving shapes); the gray rectangle is below the binarize threshold and has no box.*

## v2.0: LiDAR range-image front end
Spec: [docs/spec_v2.md](docs/spec_v2.md). `make v2` runs every v2 step (also part of `make all`).

A rotating LiDAR revolution arrives as a **transposed** AXI4-Stream video: one row is one azimuth column of 32 rings
(TLAST on ring 31, SOF on column 0), `TDATA = {intensity, range}` with range in 2 mm units. The front end
(`rtl/v2/rimg_fe.sv`, 10-stage pipeline since v2.1: S1-S4, SQ, SC, S5-S8; v2.0 had 9) converts each return to rho / z / x / y with Q1.15 ring and azimuth ROMs,
segments the ground per column (seed = first valid ring with |z| <= Z_TOL, then a chain with a slope limit and a
height cap) and decides a **link** to the left (previous ring), up (previous column) and wrap (last column <-> column 0)
neighbour with the atan-free angle test below. A new core, `rtl/v2/cca_link_core.sv`, runs a 4-neighbour union-find
gated by those links, accumulates per-label count, ring / column / x / y / z min-max and x / y / z sums, merges objects
across the azimuth wrap at end of frame and emits every object with count >= N_MIN as 8 x 32-bit beats plus a
footer. A debug stream carries the per-pixel {class, links, provisional label} and the parent table.

Everything below is measured on RTL output (Verilator, SVA bound), from a Python LiDAR simulator with fixed seeds
(32 rings -25..+15 deg, 1024 azimuth steps, sigma 2 cm, 3 % dropout, 100 m; cars, pedestrians, poles, trees, walls,
sloped ground with a kerb; per-pixel ground and object ground truth).

The table below records the **v2.0** measurements; v2.1 changed the pipeline (next sections), and the v2.1
clean-room values are in the "v2.1 evidence" table and in [reports/verification_closure.md](reports/verification_closure.md).

| v2.0 evidence | Result |
|---|---|
| Regression: 48 simulator scenes + 24 stress + 8 overflow + 10 config + 4 framing + 15 register-writes-in-flight + 16 reset-in-flight frames, random TVALID / TREADY on all streams | **118 checked frames, 0 frames with any error**: object + debug streams == bit-exact model; per-pixel class and link bits == independent golden (48 scenes, 0 px) |
| Partition and records vs an independent golden (own fixed-point front end + BFS, no union-find, no shared code; the RTL output is decoded and the parent table resolved by the golden's own code) | labels resolved from the RTL parent-table dump == BFS components; records sorted by (min col, min ring) == golden; 15,047 objects |
| Synchronous reset with frames in flight (added after BUG-21) | 7 resets: during the pixels (early, late), with pixels still in the front-end pipeline after the last input beat, during the wrap pass, during the parent-table dump, during the object records, during the footer, all under random back-pressure; the phase each reset hit is checked from the abandoned frame's partial output; the 8 frames after a reset == model and BFS; FRAME_COUNT, STATUS and register reset values after reset |
| Register writes while a frame is in flight | after the previous frame's input, and while its pixels still stream in (flipping DBG_EN, WRAP_EN and the link constants on wrap-car scenes); empty frames; an 8-column wall across the wrap on every ring; partial WSTRB; STATUS W1C; final read-back == an independent register model |
| Stress: spiral, nested U / W, combs, checkerboards, full frame, azimuth-wrap joins (incl. the last ring), a 4-hop find, 1,023 / 1,024 fragments, 16,384-fragment checkerboard | 32 patterns pass; overflow behaviour (spec section 7) checked on the overflow frames (see Overflow below); the normal scene after each of the 3 catalogue overflow frames is exact |
| Invariants | 14,949 boxes contain all their points; object + filtered + dropped points == obstacle pixels on every frame |
| Core: every contract-valid {obstacle, link} frame of 11 small geometries, back to back, random gaps / back-pressure | **243,950 frames, 0 mismatches**: streams == model; RTL partition (debug labels resolved through the dumped parent table) == BFS components on the 8 geometries without overflow; on the 3 undersized builds the partition refines the components and the dropped pixels match the footer |
| Quality vs ground truth (50 test scenes, seeds disjoint from tuning) | ground P / R **0.992 / 0.984**; object recall@IoU0.5 **0.888**; over-seg 0.081, under-seg 0.002 |
| Q2.14 link test vs float atan2 | 12 flips in 212,356 obstacle pairs; 2 frames of 50 change the object count by 1 |
| Coverage (v2 RTL) | line 100 %, toggle 93.97 %, 29/29 SVA covers hit, 0 SVA failures |
| Formal (SymbiYosys BMC of cca_link_core only, small parameters; K1-K5: union-find invariants, cache coherence, point conservation, number of objects == number of components, stream stability, bounded completion) | **lk_bmc_2x2 PASS at depth 110** (every contract-valid 2x2 frame with left, up and wrap links completes and is checked; 2334 s, budget 4,800 s); **lk_bmc_2x2_d160 PASS at depth 160** (the second back-to-back repetition of every 2x2 frame, worst 2 x 77 cycles, also completes and is checked; 3514 s); **lk_bmc_2x2_nmin PASS at depth 82** (symbolic N_MIN: emitted / filtered objects and points == component sizes vs N_MIN, one complete repetition of every frame; 1258 s); per-cycle symbolic pixels with bubbles and back-pressure (lk_bmc_pix) PASS to depth 60; covers wrap union / dropped pixel / path compression REACHED; at the 2,400 s budget: 3x2 UNKNOWN (not proven; no violation to step 71), 2x3 UNKNOWN (not proven; no violation to step 77), ovf UNKNOWN (not proven; no violation to step 80), 3x3 UNKNOWN (not proven; no violation to step 49), free UNKNOWN (not proven; no violation to step 38). Environment of the frame tasks: core only (no front end), input valid every cycle, no back-pressure, debug off, N_MIN = 1 (symbolic in the nmin task), overflow impossible except in lk_bmc_ovf. No formal property checks feature values or the partition (K3 compares the number of objects with the number of components and the point sums); registers, top and front end are not in the formal model. |
| Mutation (142 source mutants of cca_link_core, rimg_fe, rimg_top, rimg_regs; kill columns: core exhaustive, top vs model, top vs independent golden, SVA) | **138 killed, 4 argued equivalent (m8, m9, m46, m123; [mutation/equivalent_v2.md](mutation/equivalent_v2.md)), 100 % of non-equivalent**; 87 core, 32 front end, 9 top, 14 register bank; the reference (m0) passes every column; results cached only under a hash of every input |
| ECP5 LFE5U-85F-6 (yosys + nextpnr, no `--timing-allow-fail`) | **83.18 / 83.80 / 82.58 / 81.65 / 85.34 MHz, 75 MHz gate PASS on 5 seeds; 100 MHz NOT met** (judged from the same runs' Fmax; no separate 100 MHz P&R); 4,291 LUT4, 3,904 FF, 17 DP16KD, 13 MULT18X18D, 0 latches ([reports/v2/ppa.md](reports/v2/ppa.md)); BUG-22 (after BUG-21 seed 3 fell to 72.64 MHz) fixed by restructuring the core's drop decision and registering the flush operand |
| xc7z020 (yowasp synth_xilinx estimate, no P&R) | 3,423 LUT, 2,957 FF, 8 RAMB36 + 1 RAMB18, 13 DSP48; Vivado TCL 尚未執行，需在 Vivado 主機上跑 (NOT RUN) |

![RTL clusters on the range image](docs/img/v2_range_clusters.png)
![Bird's-eye view with RTL 3D boxes](docs/img/v2_bev.png)

### Link criterion without atan
Bogoslavskyi & Stachniss decide whether two neighbouring returns belong to the same object from the angle beta
between the beam to the farther point and the line joining the two points. With d1 = max(r1, r2), d2 = min(r1, r2)
and psi the angle between the two beams:

    beta = atan2(d2 sin psi, d1 - d2 cos psi)          link  <=>  beta > theta

For 0 < psi < 90 deg and d1 >= d2 > 0 the second argument is positive (d1 - d2 cos psi >= d2 (1 - cos psi) > 0),
so beta = atan(d2 sin psi / (d1 - d2 cos psi)) lies in (0, 90 deg) where tan is strictly increasing. For
0 < theta < 90 deg:

    beta > theta  <=>  d2 sin psi > tan(theta) (d1 - d2 cos psi)
                  <=>  d2 (sin psi + tan(theta) cos psi) > d1 tan(theta)
                  <=>  min(r1, r2) * A > max(r1, r2) * B,   A = sin psi + tan theta cos psi,  B = tan theta

Both sides are a 16-bit range times a constant, so the hardware needs two multipliers and a compare per direction,
no division, no atan. A and B are AXI4-Lite registers in Q2.14 (per direction: left = between rings,
psi = 40/31 deg; up and wrap = between columns, psi = 360/1024 deg; theta = 10 deg by default). The only error is the
rounding of A and B to 14 fractional bits: a pair whose exact margin is below that rounding can flip.
`scripts/v2_quality.py` evaluates three tests on every neighbour pair of the 50 test scenes: the Q2.14 test (exactly
the RTL), the float atan2 test, and the inequality with unrounded float64 constants. The last one agrees with atan2
on every pair (checks the derivation); the Q2.14 test differs on 12 of 212,356 obstacle pairs, all in the direction
"float links, fixed does not".

**psi for up / wrap neighbours: exact per ring since v2.1.** The true angle between two beams of one ring in
neighbouring columns is arccos(cos^2(el) cos(d_az) + sin^2(el)) ~= d_az cos(el), up to 9.4 % smaller than the azimuth
step on the -25 deg ring. v2.0 used the azimuth step for every ring (one A_UP); v2.1 adds a 32-entry case ROM
`rimg_aup_rom` with the per-ring A (theta = 10 deg), selected by CTRL.UP_RING (reset 1; 0 = v2.0 behaviour). The
independent BFS golden derives its own per-ring constants from the dot product of the two beam directions.
`scripts/v2_psi_check.py` (obstacle up and wrap pairs of the 50 test scenes 500..549, 115,010 pairs): the step
approximation changes 23 float decisions against the exact angle, among them the 2 pairs on scenes 500..509 quoted in
v2.0 (scene 508, column 6 ring 18 and column 515 ring 6); fixed-point vs exact-float flips on these pairs **21 with the
single A_UP (v2.0) -> 6 with the per-ring ROM (v2.1)**; the remaining 6 are Q2.14 rounding, like the left flips.
These numbers are from the item-3 commit (no kerb handling yet). On the final v2.1 code (kerb on, which turns some
kerb pixels from obstacle into ground; reset values 75 / 400 / 75 since BUG-25) the same check sees 105,473 up / wrap obstacle pairs: step vs exact 22,
fixed vs exact 20 (single A_UP) -> 6 (per-ring ROM); of the 2 quoted pairs only scene 508 column 6 ring 18 is still
an obstacle pair (reports/v2/psi_check.json).

### v2.1 changes to the range-image pipeline (all v2 gates rerun on the combined code)
* **Exact per-ring psi** for up / wrap links (above).
* **Kerb handling in the ground chain** (`KERB_H` 0x40, `KERB_DRHO` 0x44, `KERB_DRHO_MIN` 0x48; 2 mm units, resets
  75 / 400 / 75 = 0.15 m / 0.8 m / 0.15 m; `KERB_DRHO` = 0 switches it off). A ring whose return is
  KERB_DRHO_MIN <= d_rho <= KERB_DRHO farther than the last ground point, no more than KERB_H higher, below Z_MAX,
  and not directly after another kerb step, continues the ground chain from the new base. Implemented in the bit-exact
  model first, then the independent BFS golden (own code), then RTL (0 mismatches against both). The three values
  were chosen by evaluating settings on dev seeds 1000..1019 only, with a rule fixed before the sweep (maximise
  cluster precision subject to ground P >= 0.992, R >= 0.984 and object recall >= the no-kerb value;
  reports/v2/tune_kerb.json). **Two caveats found in review (BUG-25):** (1) the first v2.1 values 75 / 250 / 50
  passed the 0.992 floor only after rounding (dev P = 0.991983); applied to exact ratios the same rule picks
  75 / 400 / 75 (dev P 0.992182), now the reset values; (2) the floors 0.992 / 0.984 are the v2.0 ground P / R
  measured on the test seeds, so the test set did inform the rule's thresholds (not the parameter evaluation).
  Test scenes 500..549 (seeds disjoint from the dev seeds), RTL:

  | metric | v2.0 (no kerb) | v2.1 (kerb 75 / 400 / 75) |
  |---|---|---|
  | ground precision | 0.9920 | **0.9909** |
  | ground recall | 0.9841 | 0.9945 |
  | object recall @ IoU 0.5 | 0.8879 | 0.8904 |
  | cluster precision @ IoU 0.5 | 0.5272 | 0.6985 |
  | over-segmentation | 0.0806 | 0.0806 |
  | under-segmentation | 0.0015 | 0.0020 |
  | unmatched clusters that are mostly ground (at the kerb) | 477 (458) | 151 (132) |

  (The withdrawn values 75 / 250 / 50 gave 0.9906 / 0.9953 / 0.8904 / 0.7140 on the test seeds.)
  **Ground precision falls below the 0.992 floor (0.9909)**: the rule held on the dev seeds (P 0.99218), but not
  on the test seeds (false ground pixels 7,045 -> 8,031, missed ground 14,016 -> 4,811). During tuning the extra
  false ground came from the lowest returns on object faces (car sides) that look like a kerb step; the test-seed
  residual was not analysed further. This is a real trade-off, reported as such; it was not re-tuned on the test
  seeds. KERB_DRHO = 0 switches the kerb rule off (the regression runs that configuration against the model and the BFS).
* **Timing (100 MHz attempt, two rounds)**: round 1 adds a front-end stage SC that evaluates the ground slope /
  kerb tests against both the old and the new ground base one cycle early (the loop is a 2:1 select); round 2 moves
  the core's run accumulation one cycle after the accept. Behaviour and cycle counts are unchanged (the front-end
  latency grows by one cycle, which the model and BFS do not see). ECP5 seeds 1 / 2: 84.45 / 84.03 (items 3 + 2) ->
  85.98 / 84.25 (round 1) -> 88.07 / 82.67 MHz (round 2). Final 5 seeds **88.07 / 82.67 / 89.26 / 82.77 / 86.65 MHz:
  75 MHz gate PASS, 100 MHz NOT met.** Remaining critical path: the feature-table merge write data in S_UN4 / S_FL3
  (u_loq / flush operand -> ft_merge adders and compares -> FT write data); breaking it costs one cycle per union and
  per flush, which was out of the two-round budget.

| v2.1 evidence (final combined code) | Result |
|---|---|
| Lint | verilator -Wall clean (rimg_top, cca_link_core 3x2) |
| Regression (incl. kerb_off, kerb_wide, up_ring_off, register extremes, kerb corner frames, UP_RING / KERB_* written in flight, read-back of every register incl. reset values) | **126 checked frames, 0 frames with any error**; per-pixel class and link bits == independent golden on 48 scenes (0 px); 15,150 objects (rerun after BUG-25) |
| Core exhaustive (11 geometries) | 243,950 frames, 0 mismatches |
| Coverage | line 100 %, toggle 94.17 %, every SVA cover hit |
| Q2.14 link flips vs float atan2 (test scenes) | left 2, up 6, wrap 0 obstacle-pair flips; 1 frame's object count changes by 1 |
| ECP5 LFE5U-85F-6 | 4,324 LUT4, 4,428 FF, 17 DP16KD, 13 MULT18X18D, 0 latches; 88.07 / 82.67 / 89.26 / 82.77 / 86.65 MHz |
| xc7z020 estimate (synthesis only) | 3,630 LUT, 3,228 FF, 8 RAMB36 + 1 RAMB18, 13 DSP48 |
| Mutation (177 mutants incl. 35 new v2.1 ones) | **170 killed, 7 argued equivalent (m8, m9, m46, m123, m162, m166, m169), 100 % of non-equivalent**. The first run on the final RTL scored 90.8 % (16 survivors, all v2.1 test gaps); closed with kerb corner frames, UP_RING / KERB_* writes in flight and a reset suite ending on reset values (also added to the regression); rerun in full after the BUG-25 reset-value change, same result |
| Formal (cca_link_core changed in item 1: every task rerun) | lk_bmc_2x2 PASS (1,504 s), lk_bmc_2x2_d160 PASS (4,524 s), lk_bmc_2x2_nmin PASS, lk_bmc_pix PASS; covers wrap / drop / compress REACHED; 3x2 (depth 69), 2x3 (78), ovf (82), free (39), 3x3 (49) UNKNOWN, not proven (2,400 s budget each) |

### v2.0 design choice
The v1 core is an 8-connected binary labeller whose window of roots, record and end-of-frame logic are built
around 8-connectivity; it is not the "all links = 1" special case of a 4-neighbour link-gated core. v2 therefore
adds a new core that **copies the verified structure** (union by smaller root, first-hop path compression, run
accumulation + flush, the same union / flush / find micro-op sequences and costs, SDP RAMs written by one FSM)
instead of parameterising the v1 core, so the v1.x RTL and its gates stay untouched (only `sdp_ram.sv` and
`axis_skid.sv` are reused unchanged).

### Overflow
More fragments than MAX_LABELS-1 (1,023): a pixel that would need a new label is dropped (label 0, no features, no
links through it), the frame completes, the footer counts the dropped pixels and sets the overflow bit (sticky
STATUS bit). The labelled pixels' partition is a refinement of the true one (checked against the BFS), the point
conservation invariant includes the dropped pixels, and the next frame is exact. Besides the overflow catalogue,
two regression frames overflowed by accident and are therefore checked only as a refinement against the BFS (plus
the exact model): `ground_tie_h0` (H_SENSOR = 0 turns most ground into obstacle fragments: 9,551 dropped pixels on the v2.1 code, 8,334 on v2.0)
and `regs_all_ones` (2,707 dropped on v2.1, 1,724 on v2.0; reports/v2/regress.json).

### v2.0 limitations
* Simulated data only. The SemanticKITTI comparison with depth_clustering (`scripts/vivado_host/semantickitti_compare.py`)
  and the Vivado xc7z020 implementation (`scripts/vivado/impl_v2_xc7z020.tcl`) are **尚未執行，需在 Vivado 主機上跑
  (NOT RUN)**. No SemanticKITTI data is included in this repository; the script downloads nothing and expects the
  user to supply the dataset (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
* Cluster precision at IoU 0.5 is 0.53: most unmatched clusters are ground pixels at the kerb, where the step breaks
  the ground chain (458 of 477 such clusters lie within 1 m of the kerb line); the ground model has no kerb handling.
  (v2.1 adds kerb handling: 0.6985, at the cost of ground precision 0.9909 < 0.992; see above.)
* Ground segmentation is a per-column chain; there is no cross-column smoothing.
* One frame in flight (next SOF waits for the footer); worst-case find depth is not a small constant (as in v1).
* Formal covers the core only, at small parameters, as bounded model checking: complete frames are proved only for 2x2 (incl. a second back-to-back repetition, and a symbolic N_MIN for one repetition); 3x2 and larger frame tasks end UNKNOWN (not proven) within 40 min. Environment: no back-pressure, debug off, N_MIN = 1, no overflow (except lk_bmc_ovf). No formal property checks feature values or the partition itself; the front end, registers and top are verified by simulation against two independent references.
* 100 MHz is not met (best seed 85.34 MHz); the remaining critical path is the core's per-pixel accept decision
  (line-buffer label -> cache compare -> accept). (v2.1, after two pipelining rounds: best seed 89.26 MHz, still not
  100 MHz; the critical path is now the feature-table merge write in union / flush.)
* Counters and sums do not saturate: they wrap or truncate, which is unreachable at the supported sizes (sums fit
  up to 64 x 2048; a 128 x 2048 frame could overflow them; spec section 1.1).

## v2.1: run-length front end at 2 pixels / clock
Spec: [docs/spec_rle.md](docs/spec_rle.md). `make rle` runs every step (also part of `make all`).

`rtl/rle/rle_top.sv` takes a 16-bit AXI4-Stream (two 8-bit pixels per beat, ceil(W/2) beats per row; for odd W the
high pixel of each row's last beat is padding and is ignored), binarizes both pixels as v1, turns them into runs
(`rle_runs`, at most one FIFO entry per beat), buffers runs in a 512-entry FIFO and labels **runs** with a
union-find core (`cca_rle_core`) built from the v1 core: the same merger table, feature word, union / flush / find
micro-ops and the **unchanged** v1 `eof_scanner`. Output records, marker, order and register map are those of v1;
differences: no morphology (MORPH_EN reads 0), VERSION 0x524C4532, LABELS_USED counts run labels (never more than
v1's), STALL_CYCLES = labeller work cycles. No v1 file was modified.

Why the v1 core and not the label-recycling core: the v1 MT / FT / scanner give the identical record stream and
order without new output logic (the root of a blob is the label of its raster-first run, as in v1), and a run
labeller allocates at most as many labels as v1, so the 4,095-label capacity covers every frame v1 covers; the rc
core's row-end emission and free list would have to be re-derived and re-proved for runs for no throughput gain.

| v2.1 RLE evidence | Result |
|---|---|
| model == OpenCV (`scripts/rle_gate.py`) | 400 images (195 odd widths), 51,774 blobs, 0 mismatches; emission order == v1 model on all 400; labels_used == run-label count; 62,031 run labels vs 66,984 v1 labels |
| Exhaustive, back to back without reset, SVA on, vs C++ BFS | 15 sweeps (reports/rle/exhaustive.json), 0 mismatches: every 3x3, 3x5, 4x4, 5x4, 7x3, 6x4 (16,777,216), 8x3 (16,777,216), 5x5 (33,554,432), 1x20, 20x1 frame; odd widths 3/5/7 included; 4x4 also with random gaps + back-pressure; 4x4 / 5x4 / 6x4 with a 4-entry run FIFO (4x4 and 6x4 with gaps + back-pressure); 4x4 with 4 labels (overflow path) |
| Volume vs OpenCV + model, random TVALID / TREADY | 10,674 frames (v1 volume set without morphology, 300 odd widths, run-capacity 4,095 / 4,096 frames, malformed frames), 917,404 blobs, 0 mismatches vs OpenCV and vs the model (exact order, labels_used, overflow, STALL_CYCLES on 10,659 frames); 0 frames uncompared |
| Throughput (every well-formed volume frame back to back) | 10,654 frames, input stall cycles and accept span == the cycle model on every frame; **6,102 frames accepted without one stall cycle** (one beat per clock: 2 px/clk; for the 147 stall-free odd-width frames W / ceil(W/2) px/clk) (all 1,000 gray64, 100 PCB, 20 after-malformed); overall 0.797 px/clk over 115 M pixels, held down by the dense synthetic sets (9,000 random 64x64 at 1.02 px/clk, 200 VGA shape frames incl. salt / lattice / comb at 0.66 px/clk, 300 odd-width at 0.65 px/clk; worst frame: a 300-deep chain at 0.50 px/clk); per-frame table in reports/rle/throughput.csv |
| Reset with a frame in flight | 641 resets (product build, a back-to-back stream, the undersized build), 598 following frames all == BFS, register reset values checked |
| SVA / coverage | 0 SVA failures; every rle cover hit; line **98.36 %** raw (2 unreachable area == 0 branches of ft_merge, asserted dead by a_merge_nz_un / a_merge_nz_fl, 100 % after that waiver), toggle 92.55 %; directed staircase frames drive finds of 4..11 hops |
| Formal (SymbiYosys BMC, rle_runs -> run FIFO -> cca_rle_core + scanner, MAX_W 4) | **rle_bmc_4x3, rle_bmc_3x3 (odd width) and rle_bmc_ovf (MAX_LABELS 4) PASS**: every image of the size, one complete frame, blob count == 8-connected components, area / sum checks; covers union / overflow / FIFO-full stall REACHED; 4x4 (depth 58 of 115), two back-to-back 4x2 frames (94 of 120) and the free environment (38 of 80) UNKNOWN, not proven |
| Mutation (80 source mutants of rtl/rle/; columns exhaustive, random, model incl. STALL_CYCLES and the cycle model, SVA) | **76 killed, 4 argued equivalent (m15, m34, m65, m80; [mutation/equivalent_rle.md](mutation/equivalent_rle.md)), 100 % of non-equivalent** |
| ECP5 LFE5U-85F-6 | 2,587 LUT4, 1,242 FF, 35 DP16KD, 0 DSP; 75 MHz gate PASS on 5 seeds, Fmax 77.23 / 80.65 / 81.41 / 80.24 / 80.95 MHz (--timing-allow-fail not used); 100 MHz not met (critical path: run area -> FT merge write) |

## PPA
See [reports/ppa.md](reports/ppa.md). ECP5 LFE5U-85F-6 CABGA381, product build:

| LUT4 | FF | DP16KD | DSP | Fmax (5 seeds) | Bitstream |
|---|---|---|---|---|---|
| 2,853 | 1,238 | 34 | 0 | 79.7 / 79.7 / 79.9 / 83.9 / 85.5 MHz | `make ppa` writes reports/pnr/ccl_blob_ecp5.bit (not committed) |

xc7z020 estimate (yowasp-yosys synth_xilinx, synthesis only): ~1,880 LUT, 1,241 FF, 14 RAMB36 + 4 RAMB18.
Vivado implementation script `scripts/vivado/impl_xc7z020.tcl` — **尚未執行 / NOT RUN, needs a Vivado host**.
The v2 and RLE builds have their own PPA reports ([reports/v2/ppa.md](reports/v2/ppa.md),
[reports/rle/ppa.md](reports/rle/ppa.md)); their bitstreams (`make v2_ppa`, `make rle_ppa`) are not committed either.

## Run it
Prerequisites: Ubuntu 24.04 (the results below were produced on a 4 vCPU / 15 GB machine), GNU make, internet
access for `make setup` (it pip-installs the Python packages from PyPI into `.venv/` and clones SymbiYosys from
github.com/YosysHQ/sby at tag `yosys-0.33` into `tools/`).
```bash
sudo apt-get install -y yosys iverilog verilator nextpnr-ecp5 fpga-trellis nextpnr-ice40 fpga-icestorm z3 git make g++ python3-venv zip
make setup      # venv (cocotb 2.1.0, pyuvm 5.0.0, cocotb-coverage 2.0, opencv 5.1.0.95, ...) + SymbiYosys @ yosys-0.33
make all        # every gate, regression, proof, mutation run, P&R and report: v1, rc + iCE40, v2 range image, RLE
                #   (10 h 34 min in the v2.1 clean-room run on 4 vCPU)
make rc         # only the label-recycling variant + iCE40 VGA demo
make v2         # only the v2 LiDAR range-image front end (docs/spec_v2.md)
make rle        # only the 2 px/clk run-length variant (docs/spec_rle.md)
make quick      # ~10 min smoke subset (v1 only)
```
Knobs: `EXH_BIG=5x5|6x4|none`, `SKIP_PNR=1`, `SKIP_MUT=1`, `SKIP_FORMAL=1`, `SKIP_PYUVM=1`. `make all` ends with
`scripts/summarize.py`, which writes `reports/verification_closure.md` and marks every report not regenerated in that
run as STALE (FAIL). Bitstreams, P&R work directories, waveforms and `build/` are not committed (see `.gitignore`).

### Tool versions
Versions recorded by `scripts/versions.sh` in the clean-room run (`reports/versions.txt`); the fpga-icestorm version
was read with `dpkg -s` on the same machine. Other versions may work but have not been tested.

| Tool | Version |
|---|---|
| OS | Ubuntu 24.04.5 LTS, 4 vCPU |
| Verilator | 5.020 2024-01-01 (Debian 5.020-1) |
| Yosys | 0.33 (git sha1 2584903a060) |
| SymbiYosys (sby) | tag `yosys-0.33` (85dd50b), z3 4.8.12 |
| nextpnr-ecp5 / nextpnr-ice40 | 0.6-3build5; ecppack (fpga-trellis) 1.4-2build4; fpga-icestorm 0~20230218gitd20a5e9-1 |
| Icarus Verilog | 12.0 (stable) |
| g++ | 13.3.0 (Ubuntu 13.3.0-6ubuntu2~24.04.1) |
| Python (venv) | 3.13.18 |
| OpenCV (cv2) | 5.1.0 (opencv-python-headless 5.1.0.95) |
| numpy / scikit-image / matplotlib / imageio | 2.5.5 / 0.26.0 / 3.11.2 / 2.38.2 |
| cocotb / pyuvm / cocotb-coverage | 2.1.0 / 5.0.0 / 2.0 |
| yowasp-yosys (xc7z020 estimates only) | 0.71 |

### Clean-room result (v2.1)
The v2.1 tree was unpacked into an empty directory and `make all` was run from scratch (venv and SymbiYosys built
by `make setup`): 2026-12-21 07:54 to 18:28 UTC (10 h 34 min, 4 vCPU), exit code 0. The summary table
(`scripts/summarize.py`) has **85 rows: 84 PASS, 0 FAIL, 1 NOT MET**, and every report was regenerated in that run
(stale: none). The committed `reports/` directory holds that run's text reports; the full table is
[reports/verification_closure.md](reports/verification_closure.md). Wall-clock times and the depth reached by formal
tasks that end UNKNOWN depend on machine load and differ slightly between runs; the numbers in this README's prose
come from the development runs unless they say "clean-room".

| Area | Rows | PASS | FAIL | NOT MET |
|---|---|---|---|---|
| v1 core (gates, exhaustive, volume, pyuvm, SVA, coverage, formal, mutation, PPA, PCB AOI, lint) + "every report regenerated" check | 24 | 24 | 0 | 0 |
| Label-recycling core (`rc:` rows) | 20 | 19 | 0 | 1 |
| iCE40 UP5K VGA demo (P&R + simulation) | 2 | 2 | 0 | 0 |
| v2 LiDAR range-image pipeline (`v2:` rows) | 14 | 14 | 0 | 0 |
| 2 px/clk run-length variant (`rle:` rows) | 25 | 25 | 0 | 0 |
| **Total** | **85** | **84** | **0** | **1** |

The NOT MET row, verbatim:

| Criterion | Measured | Status |
|---|---|---|
| rc: new modules toggle >= 90 % | toggle 87.42 %; 459 of the unhit points are bits of over-wide status counters (excluding them 97.01 %, informational) | NOT MET |

Several PASS rows pass through a bounded criterion: the v1 "Formal" row is PASS by BMC (the `abc pdr` proofs end
UNKNOWN within budget), the rc, v2 and RLE formal rows require BMC PASS on small frames only (larger tasks end
UNKNOWN, not proven), and the toggle rows of v2 / RLE are "reported, not gating". See the per-area formal reports
under `reports/`.

## Honest limitations
* **Never run on a physical board.** Every FPGA result (ECP5 and iCE40, all variants) is synthesis, place-and-route
  and simulation only; no bitstream has been loaded into hardware.
* **Not run: the Vivado flows and the SemanticKITTI comparison.** `scripts/vivado/*.tcl` (xc7z020 implementation,
  xsim SV-UVM/SVA) and `scripts/vivado_host/semantickitti_compare.py` (SemanticKITTI vs depth_clustering) have never
  been executed; the xc7z020 figures are yowasp-yosys synthesis estimates. All LiDAR results come from the project's
  own simulator (`golden/lidar_sim.py`), not from real scans.
* **Toggle coverage of the label-recycling modules is NOT MET** (87.42 % against the 90 % target; the only non-PASS
  row of the clean-room summary).
* **100 MHz was not achieved** by any ECP5 build (v1 79.7-85.5 MHz, v2.1 range image 82.67-89.26 MHz, RLE
  77.23-81.41 MHz on 5 seeds; the 75 MHz gate passes for all). The iCE40 demo runs one 25.125 MHz clock.
* **pyuvm is not SystemVerilog UVM.** It is UVM methodology implemented in Python on Icarus (no SV constraint solver,
  covergroups via cocotb-coverage). Mapping: [docs/pyuvm_vs_sv_uvm.md](docs/pyuvm_vs_sv_uvm.md). The SV-UVM/xsim
  scripts are **NOT RUN** (no Vivado in the cloud).
* **Label capacity without recycling:** 4,095 labels per frame; beyond that the frame is flagged `overflow` and no
  blobs are emitted (never silently wrong). A 640x480 salt-noise frame can exceed this.
* **Find depth is not bounded by a small constant.** Union by smaller root + first-hop compression keeps typical
  chains at 0-3, but a crafted staircase gives depth k-1 (verified to 299): worst-case throughput on adversarial
  input drops by ~100x (STALL_CYCLES reports it exactly).
* One frame in flight: the next SOF waits until the previous marker is pushed (morph drain + EOF scan of N + 5*blobs
  cycles).
* 100 MHz is not met on ECP5 (79.7-85.5 MHz); it needs the EBR output register (2-cycle reads).
* RO status registers update when the marker enters the record FIFO, up to ~4 cycles before it leaves m_axis.
* Formal runs on a 6-wide build with a small label table; front-end blocks (frame_guard, morph, AXI-Lite) are
  verified by simulation only; mutation targets cca_core and eof_scanner only.
* **Label-recycling variant:** formal is bounded model checking on tiny frames only (complete frames <= 1x3, <= 2x3 and
  <= 3x3, and only with valid input every cycle, no back-pressure and no aborts; 4x3 with back-pressure / free-environment runs end UNKNOWN at depth 63 / 45 within 30 min in the v2.1 clean-room run); the bound for all W rests on the
  paper lemma plus the machine-checked maximisation, not on a formal proof of the RTL. Per-line stall has no small
  constant bound (find depth up to live-1), so real time is a property of the input. In builds deliberately sized
  below the bound an overflowed frame can carry partial records (flagged).
* **iCE40 demo: simulation and P&R only, not run on a board** (no hardware here). The PLL is bypassed in simulation;
  the "late overlay" path is reachable only through the `dbg_hold` test hook (draw engine held) because 45 lines of
  blanking (36,000 cycles) always suffice for the real-time patterns.

## References
* A. Rosenfeld, J. L. Pfaltz, "Sequential operations in digital picture processing," J. ACM 13(4), 1966.
* D. G. Bailey, C. T. Johnston, "Single pass connected components analysis," IVCNZ 2007 (also the basis of the
  v2.0 core's run / union-find structure).
* M. Klaiber, D. G. Bailey, S. Simon et al., resource-efficient single-pass CCL hardware architectures (2013-2019).
* I. Bogoslavskyi, C. Stachniss, "Fast range image-based segmentation of sparse 3D laser scans for online operation,"
  IROS 2016; and "Efficient online segmentation for sparse 3D laser scans," PFG 85(1), 2017 (v2.0 link criterion).
* A. Reich, H.-J. Wuensche, 2023, range-image based LiDAR segmentation (cited per the v2.0 brief; the full
  bibliographic entry was not looked up, no network access was used).
* LinkRunCCA, OpenCores. • Accellera UVM 1.2. • pyuvm (Ray Salemi). • OpenCV `connectedComponentsWithStats`.
* Tools: Yosys, SymbiYosys, nextpnr/Project Trellis, Verilator, Icarus Verilog, cocotb, cocotb-coverage, scikit-image.

## License
MIT — see [LICENSE](LICENSE). Copyright (c) 2026 the author. Third-party tools, packages and sample data used by the
flow (none of them vendored; no dataset included): [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
