# Design decisions

Each entry: the decision, what it buys, what it costs, and the number that backs it.

## 1. Bit-exactness to OpenCV is the spec, not a nice-to-have
**Decision.** The FAST behaviour is defined as "whatever `cv2.FastFeatureDetector` (5.1.0, TYPE_9_16) returns",
not as "FAST from the paper". The NumPy golden (`model/fast_golden.py`) was reverse-engineered from
`features2d/src/fast.cpp` and checked against cv2 before any RTL existed.

Details that only an oracle comparison finds:
- the score is `max(t, max over arcs of min(d), max over arcs of min(-d)) - 1`, i.e. the largest threshold for which the pixel is still a corner (minus 1), not a SAD score;
- detection only in rows/cols 3..N-4; row N-3 is never computed, so NMS for row N-4 sees zeros below;
- NMS is strict `>` against all 8 neighbours, and non-corners count as 0;
- with NMS off, cv2's `response` is 0 (our RTL still outputs the real score; the parity gate compares (x,y) to cv2 and the score to the golden in that mode).

**Evidence.** golden == cv2 on 7,208 image/threshold/NMS/IPP combinations (7.9 M keypoints, t ∈ {0,1,5,10,20,40,80,254,255}, incl. 1280×1024 frames), 0 mismatches; RTL == cv2 on 3,600 frames (9 thresholds × NMS on/off; plus 720 DESC_EN=1 re-runs beat-exact vs golden).

## 2. A "pixel-clocked" pipeline with a padded raster
**Decision.** All datapath registers advance only on one strobe, `adv`. The ingress turns the AXI stream into a
padded raster (W+16)×(H+1): 16 virtual pixels after every row and one virtual row after the frame, inserted while
`s_axis_tready=0`.

**Why.**
- Every stage's state is a pure function of the pin index p = y·Wp + x, so AXI stalls on either side cannot change any result. Random TVALID/TREADY tests then become a correctness check, not a source of flakiness.
- The windowed operators (7×7 FAST, 3×3 NMS, 5×5 smoothing, 25×25/31×31 BRIEF) need look-ahead at row ends and frame ends. Padding flushes them with no special-case logic. 16 columns cover the geometric lag (4) plus up to 7 pipeline pins of latency (FAST LAT = 7).
- Validity is decided only from coordinates, so stale line-buffer data from the previous frame or an aborted frame never matters.

**Cost.** 16/W throughput overhead per row: 1.25 % at 1280 px, 10 % at 160 px. Acceptable for video, where real blanking is larger anyway.

## 3. Keypoint FIFO admission is specified at the pin level, and the golden mirrors it
**Decision.** BRIEF needs the window centre (lag (R+2) rows) to reach a keypoint that NMS found about 4 rows earlier.
A 1024-entry keypoint FIFO bridges the gap. When it is full, the keypoint is **dropped and counted**; the pipeline does not stall.

Spec'd timing:
- push at `lin + 4·Wp + 4 + L`, pop at `lin + (R+2)(Wp+1) + L`;
- the same L on both paths (the top adds delay registers to the faster BRIEF path, 2 × 256 FFs);
- the count used for the full check is the registered count at the start of the push cycle.

Because both events are functions of the pin index, the drop count is deterministic, and the golden `admit()`
reproduces it exactly. `admit()` uses a two-pointer algorithm; `model/selftest_golden.py` cross-checks it against a literal per-pin cycle simulation (750 cases).

**Why drop instead of stall?** Stalling the input while the FIFO is full would deadlock: only *input* progress moves the
window centre that pops the FIFO.

**Evidence.**
- 93,620 drops in the drops gate, including 44,785 natural overflows at limit 1024 (noise images, NMS off, t=1); RTL == golden.
- At t=20 with NMS on, real images showed 0 drops (quality runs).

## 4. Output back-pressure stalls the input; nothing is lost downstream
`adv = pixel_available && !out_fifo_almost_full`. The output FIFO entry is {header, 256-bit descriptor}: one write per
keypoint, but 5 output beats. During keypoint bursts the output is the bottleneck, so the core throttles the camera side
instead of dropping data. The only drops in the design are the two documented, counted ones (MAX_KP and FIFO limit).

## 5. BRIEF: fixed pair table, 256 comparators per clock, window pruning
- Pairs are drawn once from an isotropic Gaussian (σ = PATCH/5, clipped to ±R, p≠q), with a committed seed. They are emitted into `rtl/brief_pairs_<P>.svh`, so the RTL and the golden cannot disagree about the pattern.
- The full PATCH×PATCH window is described, but synthesis keeps only the pixels the pairs reference: 277 of 625 (P25) and 343 of 961 (P31), plus their shift chains. That gives about 4.3 k / 6.6 k FFs instead of 5 k / 7.7 k.
- Smoothing is the exact integer binomial `(Σ k_i k_j I + 128) >> 8`; the golden equals `cv2.filter2D` on float.
- PATCH is a parameter. 25×25 was the MVP and 31×31 was the first stretch goal; both are verified.

## 6. FAST score tree: optimise, then prove it equal to the naive version
The optimised tree:
- works on raw 8-bit pixels and arc margins rather than 9-bit d and bright/dark masks;
- computes arc minima by sliding-window decomposition (min2 → min4 → min8 → 9);
- applies the threshold only at the last stage.

That is exactly the kind of rewrite that hides corner-case bugs. A SymbiYosys miter proves it equal to a naive
16-arcs × 9-pixels reference for all inputs. The proof is split into 8 chained lemmas (`abc pdr`, plus `bmc3` for
the pipeline), because a monolithic proof did not finish in 20 minutes. The same refactoring also fixed timing:
the FAST block alone went from 66 → 91 MHz at speed grade -6; the real FAST-only `fbe_top` is 89.7 MHz.

## 7. Memory style: simple dual-port everywhere
Every line buffer and FIFO is 1 write + 1 registered read port. True dual-port memories with two writers do not infer
ECP5 block RAM in Yosys (they blow up into LUTs). The read address is pre-computed one pixel ahead, so the RAM output
register adds no latency and the RAM clock-to-out is not on the first compare stage.

## 8. Error handling: abort, report, resync — never hang
Protocol errors abort the frame:
- early EOL, late or missing EOL, early SOF, and an out-of-range W/H;
- on abort, the keypoint FIFO is flushed, `clr` is pulsed and a footer tagged `0xE` is emitted;
- an aborted frame's output is always a *prefix* of the golden stream (tested);
- an early-SOF beat is not consumed, so it starts the next frame;
- sticky ERR bits are W1C, and a set wins over a clear in the same cycle.

The system gate checks that the next good frame after every injected error is bit-exact (252 resync frames).

## 9. What I deliberately did not build
- Oriented FAST / steered BRIEF and an image pyramid: rotation and scale invariance are ORB's job. The quality table shows the cost: precision collapses at 30° rotation (0.06 vs ORB 0.96).
- DVI overlay.
- Sharing raw line buffers between FAST and BRIEF smoothing (saves about 4 EBR). The modules were kept independent to keep the verification boundaries clean.

## 10. v2 pyramid: one engine per level, not time-multiplexed
**Decision.** Each pyramid level gets its own FAST/NMS + orientation/steered-BRIEF back end, sized for its width
(MAX_W >> l line buffers). `fbe_pyrdown` emits the level-(l+1) pixels on level-l `adv` cycles, and `fbe_lvl_raster`
rebuilds a padded raster for the next level from a FIFO. In `fbe_top_v2` that FIFO is 1024 entries deep
(`RAST_DEPTH = 1024`, one DP16KD per level ≥ 1); the pyramid unit test uses 32 entries, plus a 5-entry stress build.

**Why not share one engine?** Levels 1 and 2 carry only 1/4 and 1/16 of the data, so time-multiplexing looks
attractive. But every windowed stage keeps *spatial* state: line buffers and shift-register windows. Sharing would mean
saving and restoring that state per level, or keeping per-level line buffers anyway, and those dominate the EBR cost.
What actually could be shared is the arithmetic: the score tree, the comparators and the moment accumulators. Smaller
widths make the duplicated line buffers about 1/2 and 1/4 the cost of level 0. Separate instances keep each level's
pin-domain timing independent and identical to v1. That lets every level reuse the v1 admission golden
(`admit(patch=31)` on the level size) unchanged.

**Coupling.** Levels only interact through stalls: the next level's FIFO almost-full stalls the level above, and the
descriptor engine's `stall_req` stalls its own level. All stalls are in the pin domain, so they change throughput,
never results.

**Pyramid exactness.** `cv2.pyrDown` uses BORDER_REFLECT_101. The border taps are selected from pin coordinates, the
full-precision 2-D sum is rounded once, and the 16 virtual pixels per row and 1 virtual row give the right and bottom
borders time to finish. Result: 1.1 M level-1 and 281 k level-2 pixels equal `cv2.pyrDown`, including frames aborted
mid-way (`pyr_unit.json`: 834 frame runs = 417 frames × 2 builds, 32-entry and 5-entry FIFO). Cost for a 2-level chain: about 1.0 k LUT4 and 5 DP16KD.

## 11. v2 top (`fbe_top_v2`): stall network, arbitration, footers
**Structure.** `fbe_ingress` (v1, unchanged) feeds a 2-entry *raster skid*; its head is the level-0 pin bus. Each level
has an `fbe_v2_level` (= `fbe_fast_nms` + `fbe_orb_desc`, sized `MAX_W >> l`); levels 0..NLEV-2 also feed an
`fbe_pyrdown` -> `fbe_lvl_raster` (1024-entry FIFO, one DP16KD) that builds the next level's pin bus. Records from all
levels go through a round-robin arbiter into one 512 x 322-bit output FIFO and `fbe_v2_out` (v1 serializer with an
explicit TLAST bit). v1 `fbe_regs` / `fbe_out` are untouched; `fbe_v2_regs` / `fbe_v2_out` are edited copies.

**Stall network (all inputs are registers or small AND/ORs of registers).**
- every level: `adv_l = go_l & adv_ok_l`. Both are registers. `adv_ok_l` is `fbe_orb_desc`'s registered, conservative
  permission (`adv_ok => !stall_req`, asserted in every simulation). The AND is replicated per consumer
  (`fbe_v2_advbuf`, fix 2 below), so no single LUT drives the whole enable fan-out.
- level 0 (`rtl/fbe_top_v2.sv`, `go0_r`): `go0_r <= (sk_nxt != 0) & !stall_up1 & !out_af`, cleared by reset and `clr0`.
  `sk_nxt` is the skid count after this cycle's push and pop, so `go0_r` says exactly "the skid holds a pin next cycle".
  `stall_up1` (level-1 raster FIFO almost full) and `out_af` (output FIFO almost full) are therefore seen **one cycle
  late**. That is safe because both are almost-full flags with margin:
  - `fbe_lvl_raster` uses `AF_MARGIN = 4`. Its overflow proof (header of `rtl/fbe_lvl_raster.sv`) allows a producer
    that reacts up to 3 cycles late, and up to 8 with `fbe_pyrdown` as producer, which pushes on at most every
    second level-l adv. One cycle of lag is well inside that.
  - `out_af` (`OUT_AF = 4`) only throttles level 0. Output-FIFO writes come from the arbiter, which checks `out_af`
    in the same cycle before every grant, so the late copy in `go0_r` cannot cause an overflow.
  The ingress only sees "skid full" (`sk_cnt[1]`) as its stall, so there is no combinational path back into the
  ingress. The level-0 bus `clr` is `clr0` delayed by one cycle (`clr0q`); `go0_r` is 0 in that cycle, so `adv0` and
  the bus `clr` never coincide.
- level l > 0: `go_l = raster go & !stall_up_{l+1}`; the raster's own `stall_dn_l = !adv_ok_l | stall_up_{l+1}`. A
  raster's own `stall_up` is never fed back into its own `stall_dn`.
- Output back-pressure reaches the levels through `rec_ready`: the arbiter stops granting when the output FIFO is almost
  full, the 2-entry orb buffer fills, and `fbe_orb_desc` raises `stall_req` at its next due pop.
- No deadlock: raster l+1 drains only through `adv_{l+1}`, which depends on level l+1's own back end and on level l+2's
  FIFO. Every back end drains through the arbiter into the output FIFO, which drains only through `m_axis`. So the
  wait-for graph is acyclic. The footer sequencer only runs between frames. Mutation check: removing `stall_up1`
  from `adv0` trips the raster-FIFO overflow assertion in the first parity frames.

**Frame control.** `frame_end0` is a registered pulse once the ingress is in DRAIN and the skid is empty. Levels l > 0
use the raster's `frame_done`. The ingress `drain_done` is "every level has pulsed `done` since clr0", so the next
frame's clr never reaches a raster that is still emitting (an `fbe_lvl_raster` rule).

**Abort.** The ingress ABORT pulses clr0 and the skid is flushed. clr then propagates down one level per cycle through
the raster START states. The footer is held back (`footer_room`) until a settle counter has covered the clr chain and
every orb output buffer is empty, so every record written before the abort leaves before the footers.
`fbe_orb_desc` clears its counters on clr but not its output buffer, so:
- `emitted` is counted in the top: records of that level written to the output FIFO since SOF;
- detected / drop counters of an aborted frame come from a snapshot that `fbe_v2_level` takes in the level's clr
  cycle (adv is never 1 together with clr, so nothing is lost).

An aborted frame's per-level body is a prefix of the golden record list. ERR_CFG frames (no clr) give E footers with
zero counts (`ran` flag).

**Footers.** They are latched in the ingress `footer_push` cycle (the ingress returns to WAIT_SOF at once, and the next
SOF/clr would reset the counters while footers may still wait for output-FIFO room). They are then written in level
order, with TLAST and `irq_frame_done` on the last. While footers are pending, the arbiter is blocked.

**Registers.** ID = "FBE2", INFO = {NLEV[31:28], 1 [24], MAX_W, PATCH = 31}, LAT = 0x0707, and CTRL.DESC_EN reads 1.
KP_DETECTED / KP_EMITTED / DROP_* are summed over levels, and DROP_TOTAL accumulates the sum. Per-level copies are at
0x40 + 16 l (+0 detected, +4 emitted, +8 drop_maxkp, +C drop_fifo).

**Synthesis lesson.** The first netlist used variable part-selects (`l_rec[RECW*g_idx +: RECW]`) for the arbiter and
footer muxes. Yosys turned these into `$shiftx` barrel shifters: about 9 k LUT4, 3.4 k PFUMX, 1.8 k L6MUX21 and
2 MULT18X18D, which pushed NLEV=3 to 89 % of the device. Explicit AND-OR muxes with constant selects removed all of it
(NLEV=3: 34.7 k -> 25.8 k LUT4 after Yosys, 89 % -> 78 % TRELLIS_COMB after P&R).

**Throughput.** It is set by `fbe_orb_desc`: about 114 cycles of engine occupancy per *valid* keypoint (`orb_unit.json`:
mean 114.18, max 115). The pin bus is stalled 36 cycles per valid keypoint at least, but 101.9 on average in the unit
test, because the next pop is often due while the engine is still busy. Measured on the 640 x 480 parity frames
(back-to-back, cycles per padded level-0 pin, `v2_parity.json`): 1.00 for sparse scenes, median 2.65, and 11.55 worst
case (t = 5, NMS off). The level-1/2 back ends rarely limit, thanks to the 1024-entry raster FIFOs.

**Timing closure (75 MHz, ECP5-85F).** The first complete netlists placed and routed at 46.7 MHz (NLEV=3) and
57.4 MHz (NLEV=2) at speed -6. Every critical path started in a level back end's state and ran through `stall_req` into
that level's `adv`. `adv` is a single net that enables thousands of flip-flops and line-buffer RAMs, so its driver ended
up mid-chip, with two 4-7 ns routes on the path. The fixes below change throughput by at most a few cycles per keypoint
and never change results; every gate was re-run after each step.
1. `fbe_orb_desc.adv_ok`: a registered, conservative `!stall_req`. It is computed one cycle ahead from next-state values
   (capture centre after this cycle's adv, FIFO head unless popped, read sequencer, engine, output buffer). The new
   assertion `adv_ok => !stall_req` checks it in every simulation. Mutation check: predicting the centre without its
   adv step trips the assertion in the first stall run. The "head arriving after a refill" term could not be made to
   fire (adjacent keypoints are always prefetched), so it is kept only for soundness.
2. `adv_l = go_l & adv_ok_l`, replicated per consumer by `fbe_v2_advbuf` (keep_hierarchy). Level-0 `go` is a register:
   the next-cycle skid occupancy, with `stall_up1` / output almost-full seen one cycle late (fbe_lvl_raster tolerates 3).
   The level-0 bus `clr` is delayed by one cycle so the ingress state is off the adv path.
3. Invalid-keypoint records are written one cycle after their pop (`pw`). Capture registers and the moment-accumulator
   clear are loaded on `pop_due & h_dv & !bg_busy`, without adv. This takes adv off the orb output-buffer and capture
   enables.
4. `keep_hierarchy` on the FAST and orb instances, plus one level-0 skid-head copy per consumer. This stops Yosys
   merging the identical read-ahead address logic (`px_nxt`) of the two blocks into one central copy.
5. A 292-bit holding register per level in front of the arbiter, so that `rec_ready = !hold_valid` is a register.
6. `fbe_v2_regs`: the W/H range flags are registered with the AXI write. This takes the write decode off the compare
   path.
7. `fbe_orb_desc.pxn`: a private registered read-ahead column for the 35-line buffer, set to 1 at clr and stepped on
   every adv. It replaces `px_nxt` as the RAM read address. The assertion `adv => pxn == px_nxt` checks it.
8. `fbe_orb_bin`: the multiplier constant `tk` is registered one state early. The 22x16 multiply is split into
   registered partial products (`al*T`, `ah*T`) and a separate add, so the MULT18X18D and the 38-bit carry combine are
   in different cycles (bin latency 7 -> 8 cycles; the orb waits on `done`). One run had placed the DSPs 8 ns away
   from their registers.
9. `fbe_orb_lb`: the 35-line x 8-bit buffer (280-bit word) is stored in width slices sized to fit one block RAM in
    depth (9 / 18 / 36 bit for > 1024 / > 512 / <= 512 words). The depth cascade at level 0 (1296 words) had put a
    PFUMX mux and two 4 ns routes between the RAM read data and the shift-in write data. Level 0 now uses 32 DP16KD
    instead of 24; levels 1 and 2 are unchanged (16 / 8).
10. `fbe_lvl_raster`: a 1-entry head register after the FIFO. `go` is then a register computed exactly one cycle ahead,
   and the assertion `go_r == run & (!real | head_valid)` checks it.

11. `fbe_orb_steer`: the lane byte select (a 31:1 byte mux) is registered before the slot-register load
    (start -> done = NSTEP + 5). `fbe_orb_desc` loads the capture registers and clears the moment accumulators
    whenever the engine is idle (`cap_pre = !bg_busy`), so no compare sits on those enables.
Together, fixes 8 and 11 add 2 cycles to the background latency of a valid keypoint (about 112 -> 114 cycles).

Unit tests re-run after these changes: `tb/orb_unit` (195 frames, 199,597 keypoints, 0 mismatches, plus the new
assertions) and `tb/pyr_unit --negative` (834 frame runs = 417 frames × 2 builds, 0 mismatches, the negative overflow
check still fires).

**Outcome.** NLEV=2 closes at -6 (80.15 MHz) and -8 (95.65 MHz). NLEV=3 closes at -8 (96.10 MHz) but reaches only
**75.51 MHz PASS** with nextpnr seed 3 (seeds 1/2/4: 74.96/74.92/74.65 MHz FAIL, i.e. essentially zero margin). Its last critical path is routing inside the v1 FAST score tree of level 1 at 81 %
LUT utilisation, and v1 RTL is frozen. The next steps would be a nextpnr seed sweep or freeing area. The biggest area
lever is sharing one background engine (colproc + bin + steer, most of the ~17 k LUT positions per level) between levels 1
and 2, which carry only 1/4 and 1/16 of the keypoint load.

## 12. v2 results and open issues
**Results.** All v2 gates pass with 0 mismatches: every level equals cv2 FAST on the `cv2.pyrDown` image (310 parity
frames), and every record and footer equals `golden_frame_v2` (parity, rotation, drops, stalls, errors, tiny; coverage
97.39 % line+branch). An adversarial review found no functional RTL bug. Its ad-hoc checks were a Yosys netlist vs
RTL lock-step run for `fbe_orb_steer` / `fbe_orb_bin`, heavy stall stress and footer saturation. Its findings on tests and
docs are in `docs/bug_log.md` (#17–#19).

**What the evaluation says** (`eval_v2.md`, RTL features):
- rotation is solved (sweep precision 0.970 vs v1 0.697);
- whole octaves work (scale 0.5: 0.861 vs v1 0.239);
- between octaves, a factor-2 pyramid has holes (0.63×: 0.577 vs ORB 8×1.2 0.904);
- ORB 8×1.2 still finds about 2× more correct matches (1,287 vs 614 per pair);
- with no rotation, steering costs precision and recall (0.79×: 0.781 vs v1 0.910).

The recall gap against ORB comes mainly from steering by the bin centre. The integer arithmetic is not the cause:
the bins match floor(atan2) on 299,998 / 300,000 moment pairs.

**Open issues.**
- NLEV=3 at -6: **75.51 MHz PASS** with nextpnr seed 3 (seeds 1/2/4: 74.96/74.92/74.65 MHz FAIL, i.e. essentially zero margin). Robust configs: NLEV=2 at -6, NLEV=3 at -8.
- Area lever not taken: one shared background engine (colproc + bin + steer) for levels 1 and 2, which carry 1/4 and
  1/16 of the pixels. Not tried; its area saving and throughput cost are not measured.
- Throughput depends on keypoint density (1.00–11.55 cycles per level-0 pin at 640×480). A second engine on level 0,
  or a shorter steering schedule, would be the levers.
- No upright mode (bin forced to 0) for applications without in-plane rotation; finer scale steps would need
  non-dyadic resampling.

## 13. v3 matcher: lanes vs throughput, and why the integrated top uses P = 4
**Decision.** `fbe_bfm` compares one query with P train descriptors per clock (`LANES` = P; train j lives in lane
j % P). The integrated `fbe_top_v3` uses P = 4; the G5 figures for P = 16 come from the standalone engine.

**Throughput model.** A descriptor is 256 bits and the input bus is 64 bits, so a query needs 4 beats to arrive. A
query occupies

  cycles per query = max(4, ceil(M / P))

issue clocks, and queries run back to back. For M ≤ 4P the matcher is input-bound; above that it is compute-bound at
exactly ceil(M/P). Per query set: N × max(4, ceil(M/P)) + 15 + log2(P) cycles, plus N + 6 for the crossCheck replay.
The formula reproduces the `tb/bfm_unit` measurements exactly (`bfm_unit.json`, N = 256):
| P | M | cycles per query (match) | (crossCheck) | pairs per clock (match) |
|---:|---:|---:|---:|---:|
| 1 | 64 | 64.059 | 65.082 | 0.999 |
| 4 | 256 | 64.066 | 65.090 | 3.996 |
| 16 | 16 | 4.074 | 5.098 | 3.927 (input-bound) |
| 16 | 1024 | 64.074 | 65.098 | 15.981 |

Peak rate is P × f: 1.20 G pairs/s for P = 16 at 75 MHz. At N = M = 500 descriptors a frame pair takes 16,019 cycles
(match) / 16,525 (crossCheck) at P = 16, i.e. 4,681.9 / 4,538.6 frame pairs/s at 75 MHz; at P = 4 it takes 62,517 /
63,023 cycles (`synth_v3.md`).

**Cost.** Two train banks (ping-pong) of MAX_T × 256 bits. Each lane stores whole 256-bit rows, so the train store
is width-bound: wider BRAM ports cannot be avoided, and more lanes mean more BRAMs even though the total bits stay
the same. At P = 16 the train store alone needs 128 DP16KD. The P popcount trees dominate the logic:
| build (`bfm_synth.json`, seed 1) | LUT4 | FF | DP16KD | Fmax -6 | Fmax -8 |
|---|---:|---:|---:|---:|---:|
| `fbe_bfm` P = 4 | 5,958 | 5,865 | 39 | 110.12 | 138.47 |
| `fbe_bfm` P = 16 | 21,437 | 13,709 | 131 | 86.38 | 112.61 |

**Why P = 4 in `fbe_top_v3`.**
- P = 16 does not fit: 128 DP16KD of train store plus v2 NLEV=2's 95 exceeds the device's 208.
- P = 8 fits (29,251 LUT4, 174 DP16KD, 70.6 % TRELLIS_COMB) but missed 75 MHz: -6 59.39 / 54.81 / 68.93 MHz, -8
  71.94 / 71.66 / 78.12 MHz (seeds 1/2/3; only one of six runs passed). Critical path: routing in `fbe_top_v2`'s
  output arbiter (`synth_v3.md`, informational rows).
- P = 4 is fast enough for this front end. At 640×480 the v2 front end needs about 366 k cycles per frame. With the
  sets capped at MAX_T = MAX_Q = 1,024, the formula gives 1,024 × 256 = 262,144 issue cycles at P = 4, which fits
  inside that frame time, and the matcher works on frame k while the v2 frame is still streaming. This is a
  formula-based estimate; the measured end-to-end figure is the 366 k cycles per frame of `v3_e2e.json`.

**Timing at -6: a disclosed deviation.** `fbe_top_v3` (P = 4) at 75 MHz on -6 failed on all three seeds: 56.66 /
74.37 / 52.80 MHz (seeds 1/2/3). The critical paths are routing-dominated (10–17 ns of routing on 2–4 LUT levels) and
move between modules from seed to seed: the v2 output arbiter, the matcher's issue/credit logic, the adapter FIFO
count. After three targeted fixes (bug_log #21, #23, #24) no single path was left to fix. So, **after 75 MHz had
failed**, the -6 runs were re-gated at a declared 50 MHz, still without `--timing-allow-fail`; all three pass. The
margin is thin on seed 3 (52.80 MHz, about 5.6 % over 50). At -8 the same netlist closes 75 MHz on all seeds (79.05 /
96.91 / 75.87 MHz; seed 3 has about 1 % margin). The standalone engine at P = 16 closes 75 MHz on both grades
(-6 86.38 / 91.10 / 86.69, -8 112.61 / 114.90 / 117.43 MHz).
Consequences: on a -6 part the 640×480 end-to-end rate is about 137 frames/s at 50 MHz instead of about 205 at
75 MHz. Levers not tried: pipelining the v2 output arbiter (v2 RTL is frozen), putting the matcher in its own clock
domain, or freeing area (65.4 % TRELLIS_COMB) so the placer has room.

## 14. Single-pass crossCheck
**Definition (cv2).** f(i) = argmin_j d(i, j), ties to the smallest j; b(j) = argmin_i d(i, j), ties to the smallest i.
Keep query i iff b(f(i)) == i. The direct implementation is two passes: match Q against T, then T against Q, which
needs either the N × M distance matrix (1,024 × 1,024 × 9 bits ≈ 9.4 Mbit) or a second full pass over the descriptors
(another N × M / P cycles).

**Single pass.** Queries arrive in increasing i, and every pair (i, j) is computed once anyway. So while the forward
pass runs, each pair also updates a per-train table:

  bq[j] ← (d(i, j), i)   if i == 0, or if d(i, j) < bq[j].dist   (strict)

**Why this equals b(j), ties included.** Invariant after queries 0..k: bq[j] = (min over i ≤ k of d(i, j), the
smallest i that reaches it). Base: query 0 writes every row unconditionally (every j < M is visited by query 0, so no
clearing pass is needed). Step: query k+1 replaces the row only if its distance is strictly smaller; on equality the
stored index is smaller than k+1 and stays. After the last query, bq[j].idx = b(j) for every j. The forward result
f(i) is known when query i finishes, but b(f(i)) is only final after the *last* query, so forward results
(f(i), d1, second neighbour, ratio flag) go to a MAX_Q-entry buffer. After the last query the buffer is replayed, one
entry per clock, and record i is emitted iff bq[f(i)].idx == i. Both argmins use the same strict-`<` rule as cv2,
so the result equals the two-pass definition including every tie.

**Cost.** bq: MAX_T / P rows × 19 bits per lane (LUT RAM at P = 16); forward buffer MAX_Q × 39 bits; time: N + 6
replay clocks per set (65.098 vs 64.074 cycles per query at P = 16, M = 1,024, N = 256).

**Read-modify-write hazard.** bq[j] is read at issue+5 and written at the end of issue+7. The same row is next touched
by the *next* query, at least 4 issue clocks later (the minimum query period), so its read is at ≥ issue+9: no
forwarding is needed. This is asserted in simulation and swept in `tb/bfm_unit` for every M = 1..2·P·depth (up to
M = 352 at P = 16).

**Evidence.** G1: 41,911 crossCheck results vs cv2, 0 mismatches. G2: 553 mode-2 cases (+306 mode 3) on the RTL.
G3: the `bq` lemma proves the update rule equals the lexicographic argmin over (d, i) for unbounded sequences
(k-induction), and 11 end-to-end BMC miters compare the real `fbe_bfm` with the two-pass definition on small N, M with
only 2–3 free bits per descriptor, so ties are the normal case (`bfm_formal.json`). The first G3 run
proved the `fbe_bfm` from before the timing fix 37767ab (which changed only when the input assembly registers load);
the re-run on the current RTL passes 13 / 13, and the summary gate now checks that the proved RTL equals `rtl/`
(bug log #29).

## 15. Tie rule: strict `<`, smallest index wins
**Why it matters.** With 256-bit descriptors and real images, ties are common: G1 saw 68,068 tied-best results.
"Equal to cv2" is only meaningful if ties resolve the same way.

**What cv2 does.** Measured, not assumed: in v1 (`knn_golden.json`) cv2 returned the lowest train index on all 2,770
tied-best and 1,517 tied-second queries. That is what a scan in index order with a strict `<` gives, and it is what
a stable sort by distance gives for knn2. G1 confirms it on the v3 golden for match, knn2 and crossCheck.

**How the hardware keeps it.** Every comparison is strict `<`, and in every comparison the candidate with the lower
index sits on the side that wins ties:
- top-2 tree: `t2_merge(lo, hi)` takes from `hi` only if it is strictly smaller; lanes with lower j are always `lo`;
- the running top-2 across groups of one query: earlier groups (lower j) win ties;
- bq: earlier queries (lower i) win ties, as in §14.

The `merge` lemma (abc pdr, unbounded) proves `t2_merge` equals the lexicographic (d, j) top-2 for all inputs where
`lo`'s indices are below `hi`'s. Mutation check: changing `<` to `<=` at each of the three tie points is caught by
the formal tasks (STATUS). v1 had the same lesson: its matcher with `<=` gave 186 mismatches (bug log, sensitivity).

## 16. Integer ratio test
**Form.** pass iff a second neighbour exists AND den·d1 < num·d2, with 8-bit num and den from a register (reset 4/5).
The RTL computes the two products in registered stages (`den_r * d1`, `num_r * d2`) and compares. No divider, no
floating point. With M == 1 there is no second neighbour and the test fails, as in the usual Python idiom
`len(m) == 2 and m[0].distance < r * m[1].distance`.

**Why it equals the float form.** With integer distances, d1 < r·d2 ⇔ den·d1 < num·d2 holds exactly when r = num/den
is exact. In Python, r is a double such as 0.7, which is not exactly 7/10, and r·d2 is rounded, so the two forms
could in principle disagree when r·d2 lands on an integer. The G1 golden checks it exhaustively: every d1, d2 in
[0, 256] (66,049 pairs) for each of r ∈ {0.5, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9} (as 1/2, 3/5, 13/20, 7/10, 3/4,
4/5, 17/20, 9/10): 0 mismatches. That is a check of these 8 ratios, not a theorem for all r; a new ratio should be
added to the check before it is claimed.

**Where it applies.** `pass` is always computed with the true second neighbour, in every mode; `ratio_en` only filters
records (in crossCheck after the crossCheck filter, which itself uses all distances). The G3 `ratio` task runs the
end-to-end miter with symbolic num/den.
