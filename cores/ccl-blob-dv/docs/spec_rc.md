# ccl-blob-dv — label-recycling variant (`ccl_top_rc` / `cca_core_rc`): specification

This is the contract of the stretch variant: streaming emission of every blob as soon as it is complete
(Bailey & Johnston 2007, Klaiber et al. 2016 style), label recycling through a free list, and a label memory sized
by the image width instead of by the blob count. v1 (`ccl_top`, `cca_core`, docs/spec.md) is unchanged; everything
not mentioned here is as in docs/spec.md (same RTL coding subset, single clock, synchronous reset, SDP RAMs only,
all RAM writes serialised by one FSM, same labelling rule, same feature merge, same cost of every v1 micro-op).
Golden model: `golden/ccl_model_rc.py` (bit- and cycle-exact, persistent across frames). Checker:
`tb/sva/ccl_sva_rc.sv`. Formal harness: `formal/rc/`.

## 1. Differences to v1 (top level)

| Item | v1 `ccl_top` | rc `ccl_top_rc` |
|---|---|---|
| Parameters | `MAX_W=1024`, `MAX_LABELS=4096` | `MAX_W=1024`, `MAX_LABELS=1024` (power of two), `LABEL_CAP=MAX_LABELS-1`, `FIFO_DEPTH=32` |
| Label capacity | 4,095 labels **per frame**, overflow beyond | `LABEL_CAP` labels **alive at the same time**; at most floor((3W+1)/4) are ever alive (section 4), so with `LABEL_CAP >= floor((3*MAX_W+1)/4)` overflow is impossible for every frame of width <= MAX_W and height <= MAX_W (section 4); the blob count is not limited by label memory, only by the frame size: at most ceil(W/2)*ceil(H/2), i.e. 262,144 blobs in a 1024x1024 frame |
| When are records emitted | after the last pixel (EOF scan of MT/FT) | as soon as a blob is complete: at the end of the first row that contains none of its pixels; blobs touching the last row at the end of the frame (virtual row) |
| Record order | increasing root label | **completion order**: row by row; within a row-end pass in the order the blobs' runs start in the previous row (left to right), see 3.4. Predicted exactly by the model |
| Record format | 5 beats `{ymin,xmin}`, `{h,w}`, area, sum_x, sum_y | unchanged |
| Marker M0 | `{8'hEF, frame_id, blob_count[15:0]}` | same; blob_count **saturates at 0xFFFF** (a 1024x1024 frame can hold 262,144 blobs) |
| Marker M1 | `{labels_used, 14'b0, framing_err, overflow}` | `{peak_live[15:0], 14'b0, framing_err, overflow}`: peak number of labels alive at once during the frame |
| Records when `framing_err` | none, `blob_count = 0` | records already streamed before the abort stay valid (each is a genuine, complete blob of the frame); none after the abort; `blob_count` = records streamed |
| Records when `overflow` | none | only reachable in builds deliberately sized below the bound (`LABEL_CAP < floor((3W+1)/4)`): the refused pixel is treated as background, the frame is flagged, records may be partial. Never in the product or iCE40 builds |
| Register BLOB_COUNT (0x1C) | 16 bit | **32 bit**, never saturates in practice (a frame holds at most ceil(W/2)*ceil(H/2) <= 262,144 blobs) |
| Register LABELS_USED (0x20) | labels allocated | **peak live labels** of the last frame |
| Register ALLOCS (0x34) | - | new: label allocations of the last frame (32 bit; at most W*H/2 + 1 per frame) |
| Register VERSION (0x30) | `0x43434C01` | `0x43434C02` |
| STALL_CYCLES (0x24) | cycles not ready between first and last pixel accept | same window, but cycles in which a record beat waits for `r_ready` (back-pressure) are **excluded**, so the value stays independent of the downstream; predicted exactly by the model |
| Reset / abort | - | after reset and after every abort an INIT sweep rewrites the free list (`LABEL_CAP+1` cycles, `i_ready = 0`) |

Front end (frame_guard, binarize, morph_open3, skid buffers, record FIFO, AXI4-Lite timing) is shared with v1.
`frame_id`, the one-frame-in-flight rule and the "exactly one marker per accepted frame" rule are unchanged.

## 2. Storage (`cca_core_rc`)

| RAM | Size | Content |
|---|---|---|
| LB | MAX_W x LW | label row buffer (raw labels of the previous row), as v1 |
| MT | MAX_LABELS x LW | merger table (parent pointers), as v1 |
| FT | MAX_LABELS x 121 b | feature table, as v1 (`{area u21, xmin, xmax, ymin, ymax, sum_x u30, sum_y u30}` for MAX_W=1024) |
| FL | MAX_LABELS x LW | free-list deque (circular), pointers `rp <= fp <= mark <= wp` (mod MAX_LABELS) |
| CQ | ceil(MAX_W/2) x LW | candidate queue: the root found for every run of the previous row |

LW = log2(MAX_LABELS). All five are simple dual port (1W + 1R, registered read); every write is issued by the one
FSM. For the product build that is 1024 x 121 b of FT instead of 4096 x 121 b (v1), i.e. a quarter of the label
memory, for any number of blobs a frame of up to MAX_W x MAX_W pixels can hold (at most 262,144 at 1024x1024; the
blob count is not limited by the label memory). The row counter `y` (and ymin/ymax) is log2(MAX_W) bits wide, so a
frame must have **H <= MAX_W** rows: a taller frame would wrap `y` at the core level (wrong ymin/ymax and completion
test). `ccl_top_rc` guarantees it (frame_guard clamps HEIGHT to 1..MAX_W); a core used without that top must
respect it itself (checked by the SVA `a_rc_height` in every `tb/sva/ccl_sva_rc.sv` run).

### 2.1 Free-list deque
* `[rp, fp)` free labels. Allocation pops `FL[rp]` (the RAM output register holds `FL[rp]` at all times; the next
  entry is prefetched in the allocation cycle). A **completed root** is pushed back at `rp-1` (immediately reusable).
* `[fp, wp)` pending labels: the `hi` label of every union is appended at `wp` (union cycle S_UN1).
  `[fp, mark)` are the labels killed before the current row, `[mark, wp)` those killed in the current row.
* At the end of every row-end pass: `fp <= mark` (labels killed in the row *before* the one just finished become
  free), `mark <= wp`. At the end of the virtual row: `fp <= wp` (everything is free).
* live labels = `LABEL_CAP - (fp - rp)` (roots of open blobs + pending labels); `fl_empty` is registered.
* INIT (after reset or an abort): `FL[i] = i+1` for `i < LABEL_CAP`, `rp = 0`, `fp = wp = mark = LABEL_CAP`.
  Allocation order therefore depends on the history of the stream; the model reproduces it (one persistent model).

Why a killed label must wait one more row: a label `l` killed in row r is still stored in LB (row r entries) and
can be on the MT path of an LB entry; during row r+1 those entries are read (`rawC`, row prep) and resolved with
`find`, which walks through `l`. After the row-end pass of row r+1 the LB holds only labels written in row r+1,
which were roots in row r+1, so no LB entry and no window register reaches `l` any more. A completed root is never
reachable: its blob has no pixel in the row just finished, so no LB entry resolves to it (checked by the SVA
`a_rc_complete_unref` and `a_rc_release_pending` on every event).

## 3. Labelling, completion and emission

### 3.1 Per pixel
As v1 (docs/spec.md 3.2) with: a new label is `FL[rp]` instead of `next_label++`; allocation fails only if the free
list is empty (`overflow`, unreachable when `LABEL_CAP >= floor((3W+1)/4)`); every union additionally appends `hi`
to the pending list. Find / union by smaller root / first-hop compression / run flush unchanged.

### 3.2 Candidate queue
During row y the root found for the first pixel of every run of row y-1 is queued: the row-prep find of position 0
(if `LB[0] != 0`), the row-prep find of position 1 if position 0 is background, and every pixel find whose raw upper
label starts a run (`rawC == 0`). A run whose raw labels change inside it (an older union) is queued once.

### 3.3 Row-end pass (after the EOL pixel of every row, after its union/flush)
For each queued candidate `c` in queue order: read `MT[c]`, `FT[c]` (registered), and

    complete(c) = (MT[c] == c) && (FT[c].area != 0) && (virtual_row || FT[c].ymax != y)

* complete: if `area >= MIN_AREA` the 5 record beats are emitted (waiting for `r_ready`); `FT[c]` is cleared (a
  duplicate candidate then sees area 0); `c` is pushed back at `rp-1`.
* not a root (killed by a union in row y): skipped; its new root has a pixel in row y.
* `ymax == y`: the blob continues; skipped.

Then the pending release (2.1) and the next row's prep (v1). A blob is therefore emitted at the end of row ymax+1
(the first row without its pixels; checked for every blob by `golden/gate_model_rc.py`).

### 3.4 End of frame: virtual row
After the last real row the core runs one internal all-background row (`i_ready = 0`, not counted as stall): its
finds queue the roots of the last row, its row-end pass completes every remaining blob (`virtual_row` forces
completion), then every pending label is released (`fp <= wp`) and the 2-beat marker is sent. Record order is the
order of completion events; the model reproduces it exactly.

### 3.5 Abort
An abort beat (framing error) drops the frame: free list re-initialised (INIT), marker with `framing_err`. Records
streamed before the abort were complete blobs of the frame and are not retracted.

### 3.6 Cycle model (all stall cycles, after the accept cycle of the pixel)
| micro-op | cycles |
|---|---|
| union | 4 (as v1; the pending append is in the first cycle) |
| flush | 3 |
| find(raw C') | depth + 3 |
| row-end pass after every row | 2 + 3 per queued candidate + 5 per emitted record (+ cycles waiting for `r_ready`, **not** counted) |
| row prep before row y > 0 | 4 + find(rawB) + find(rawC) (as v1) |
| virtual row, final release, marker, INIT | after the last pixel: not counted |

STALL_CYCLES = cycles strictly between the first and the last pixel accept with `i_ready = 0`, minus the cycles
in which a record beat waits for `r_ready`. Predicted exactly by `golden/ccl_model_rc.py` (`stall_cycles`, and per
row `row_stall`).

## 4. Live-label bound

**Theorem.** For 8-connectivity and a frame of width W, at most **floor((3W+1)/4)** labels are alive (allocated and
not free: roots of open blobs plus pending labels) at any time. The bound is tight for every W.

Hence `LABEL_CAP = MAX_LABELS - 1 >= floor((3*MAX_W+1)/4)` makes allocation failure impossible for every image of
width <= MAX_W (the bound itself does not depend on the height; the core additionally requires H <= MAX_W, section 2):

| MAX_W | bound | MAX_LABELS (power of two) | build |
|---|---|---|---|
| 4 | 3 | 4 (LABEL_CAP 3, exactly the bound) | formal, exhaustive `cap3` |
| 5, 6 | 4 | 8 with LABEL_CAP 4 (exactly the bound) | exhaustive `cap4` |
| 64 | 48 | 64 | mutation / coverage |
| 640 | 480 | 512 | iCE40 VGA demo |
| 1024 | 768 | 1024 | product |

### 4.1 Lemma (which labels can be alive)
Let P, Q, R be rows y-2, y-1, y (rows outside the frame are empty). While row y is processed (its row prep, its
pixels and its row-end pass), every live label belongs to one of
1. **T(P,Q)**: roots of components of rows 0..y-2 that have a run in P 8-adjacent to a pixel of Q — at most one
   per run of P that touches Q;
2. **A(P,Q)**: labels allocated in row y-1 — one per run of Q whose *first* pixel has no foreground pixel among its
   three upper neighbours (a later pixel of the run joins an upper blob by a union instead);
3. **A(Q,R)**: labels allocated in row y.

*Proof.* (i) Pending labels: the release at the end of row y-1 frees every label killed before row y-1, so a pending
label was killed in row y-1 or y; it was a root of a component touching that row, hence is in one of the three sets
(a union never creates a label). (ii) Roots: by induction, after the row-end pass of row y-1 every live root is the
root of a component with a pixel in row y-1: every root alive at the start of row y-1 is the root of a component
with a run in row y-2 (induction hypothesis), and the root of every such run is queued during row y-1 (3.2); the
pass completes and frees it unless its component gained a pixel in row y-1 (ymax = y-1) or it was killed (then it
is pending, case i). A component that touches row y-1 either existed before row y-1 (its root is in set 1: it has
a run in P touching Q) or was created in row y-1 (set 2). Roots created in row y are set 3. Unions only merge labels
of these sets. So live <= T(P,Q) + A(P,Q) + A(Q,R). □

The lemma is checked numerically for every row of every frame of the model gate (`golden/gate_model_rc.py`:
peak live of row y <= T+A+A of rows y-2..y: 5,592,970 row checks over 1,114,956 frames incl. all 3x3/4x4/5x4
frames).

### 4.2 Maximum of T + A + A
`scripts/live_bound_proof.py` (`make rc_gates`, report `reports/live_bound_rc.json`) proves
max over P, Q, R in {0,1}^W of T(P,Q) + A(P,Q) + A(Q,R) = floor((3W+1)/4):
* the three terms are sums of local column terms (a column triple plus one "run already counted" flag), so a DP over
  the 128 states of a column automaton computes the exact maximum: equal to floor((3W+1)/4) for **every W = 1..1024**;
* **all W**: an exact-rational potential function phi on the 128 states satisfies
  gain(s, a) + phi(next) <= 3/4 + phi(s) for all 1,024 transitions, phi >= 0 on end states and phi(start) <= 1/4, so
  F <= 3W/4 + 1/4 for every W (telescoping) and F is an integer;
* brute force over all (P, Q, R) for W <= 6 agrees with the DP; a witness reaching the bound is built for every W
  (period 4: P = `1010...`, Q = `0100...`, R = `0001...` — two runs of P join through one pixel of Q, one new run of R
  per 4 columns) and evaluated with the direct definition.

Tightness in RTL: the volume frame `bound_witness_1024` reaches exactly 768 live labels (M1 `peak_live`), and the
exhaustive runs with `LABEL_CAP` equal to the bound (`4x4 cap3`, `5x4 cap4`, `6x4 cap4`) never overflow while
reaching it.

### 4.3 Evidence summary
| Evidence | What it covers |
|---|---|
| paper lemma 4.1 + per-row numeric check in the model gate | live <= T + A + A |
| `scripts/live_bound_proof.py` (DP W <= 1024 + certificate for all W) | max T + A + A = floor((3W+1)/4) |
| SVA `a_rc_live_bound`, `a_rc_live_count` (every cycle of every Verilator run that binds `tb/sva/ccl_sva_rc.sv`: the `ccl_top_rc` harness builds of `make rc_exhaustive` / `rc_volume` / `rc_codecov` and the `sva` column of the mutation campaign; NOT bound in the core unit TB `tb/core_rc` or the iCE40 VGA simulation) | RTL live count (shadow life cycle) <= floor((3*cfg_w+1)/4), live + free == LABEL_CAP |
| exhaustive with LABEL_CAP = bound (`4x4 cap3`, `5x4 cap4`, `6x4 cap4`) | no overflow on every frame of those sizes, back to back |
| formal `rc_bmc_*` (MAX_W=4, LABEL_CAP=3): R3 "an allocation is never refused" | BMC PASS for every frame <= 1x3 (depth 66, incl. the complete reuse frame), <= 2x3 (depth 100), <= 3x3 (depth 110 > step 103, the marker of the longest 3x3 frame), all with input always valid, no back-pressure, no aborts; LABEL_CAP=3 makes "never refused" tight only at W=4: 4x3 / free environment UNKNOWN at depth 64 / 45 |
| volume `bound_witness_1024` | the bound is reached in RTL (peak 768) |

## 5. Counters, widths, saturation
* `blob_cnt` / BLOB_COUNT: 32 bit (max 262,144 per 1024x1024 frame); marker field 16 bit saturating at 0xFFFF.
* ALLOCS: 32 bit (max 524,288 per frame). STALL_CYCLES: 32 bit (as v1). `peak_live` <= LABEL_CAP < 2^16.
* `frame_id` mod 256 (as v1). Area u21, sums u30 (as v1).

## 6. Verification
Model gate (`make rc_gates`), exhaustive (`make rc_exhaustive`), volume (`make rc_volume`), formal
(`make rc_formal`), mutation (`make rc_mutation`), coverage (`make rc_codecov`), lint/latch (`make rc_lint`).
Results: reports/*_rc.* and the rc rows of reports/verification_closure.md.

## 7. iCE40 UP5K VGA60 demo (`rtl/ice40_vga_top.sv`)

```
12 MHz -> SB_PLL40_PAD -> 25.125 MHz pixel clock = core clock (one clock domain)
vga_pattern (640x480@60, 800x525 total; moving shapes / stress patterns, 8-bit luminance)
 -> binarize (lum > 127) -> pixel FIFO (4,096 x 2 b, EBR; overflow policy below)
 -> cca_core_rc (MAX_W=640, MAX_LABELS=512, MIN_AREA=4, r_ready=1)
 -> vga_overlay: record parser -> box FIFO (256, EBR) -> draw engine (outline, read-modify-write, 2 cycles per
    16-px word) into the DRAW buffer; DISPLAY buffer read + cleared per 16-px word; 2 x 640x480x1 b in 4 SPRAMs;
    swap at the end of every frame period (frame N's boxes are drawn over frame N+1)
 -> RGB444 (overlay red, pattern gray) on an iCEBreaker 12-bit VGA PMOD
```
* **Clock**: in the full-chip P&R the critical path lies inside the rc core (`u_core.u_core`, virtual-row EOL ->
  FSM next state; reports/ice40/nextpnr_best.log), at 29.1-30.0 MHz over 5 seeds (reports/ice40.json). A 2x core
  clock (50 MHz) is therefore far out of reach; everything runs at the 25.125 MHz pixel clock (VGA nominal
  25.175 MHz, -0.2 %). (No out-of-context core-only P&R script exists; an earlier "core alone 26.4-26.9 MHz" figure
  had no producing script and was removed.)
* **Throughput budget**: 800 cycles per line for 640 pixels: the core keeps up on average iff accepts + stall cycles
  of a line stay <= 800 on average, i.e. **<= 160 stall cycles per line**; the 4,096-entry FIFO (6.4 lines) absorbs
  bursts. The per-line stall has no small constant bound (a find walks depth + 3 cycles, depth up to live - 1; a
  row-end pass costs up to 2 + 8 x 320 cycles), so real time is a property of the input, measured below.
* **Overflow policy** (the camera cannot be stalled): if the pixel FIFO is full the rest of the frame is dropped and
  an abort token is queued; the core emits that frame's marker with `framing_err` (records already streamed are
  genuine blobs and stay drawn). A frame starting while the token is pending is skipped. Counters: drops, skips.
* **Late overlay**: if a frame's marker has not been drawn when the buffers swap, the frame is counted late and the
  rest of its boxes is discarded (never drawn into the next frame's buffer).
* Measured results (Verilator, `scripts/ice40_sim.py` -> reports/ice40_sim.json) and the P&R results
  (`scripts/ice40_build.sh` -> reports/ice40.json) are in the README and docs/design-decisions.md section 11.
