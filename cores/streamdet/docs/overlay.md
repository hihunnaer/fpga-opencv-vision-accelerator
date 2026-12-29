# Stretch 1 — annotated video output (`--overlay`)

The core can optionally emit, next to the 64-bit detection packets, the **input video with every
detection's box drawn on it**, as an AXI4-Stream RGB video stream (UG934). Nothing is stored as a
frame: the input pixels wait in a delay line until the boxes that can touch their row are known.
`m_axis_det` is unchanged and stays bit-exact.

| item | where |
|---|---|
| drawing rule (normative) | [contract.md §4.6](contract.md) |
| golden reference | `python/streamdet/golden.py`: `overlay_frame(img, dets, hmax_half)`, `overlay_tdata`, `PALETTE` |
| RTL | `rtl/sd_overlay.sv` (delay line, record ring, painter, row banks, emitter), `rtl/sd_ovl_progress.sv` |
| generator | `python3 python/streamdet/gen_rtl.py --model model/streamdet_int.npz --F 4 --overlay [--hmax-half 32]` → `rtl/generated/F4_ovl/` (also `F16_ovl`); sizing in `params.json` → `overlay` |
| tests | `tb/cocotb/overlay/` (unit, `make test-ovl-unit`), `tb/verilator/run_ovl_regress.py` (system, `make test-ovl`), `tb/verilator/mutate_ovl.py` (mutants) |
| reports | `reports/overlay.md` (results, resources), `reports/overlay_regression.md`, `reports/overlay_mutation.md` |
| demo | `make demo-overlay` → `docs/img/demo_overlay.gif` (RTL frames only) |

Without `--overlay` the generator output is byte-identical to before (checked with `git diff` on
`rtl/generated/F4`, `F16` after regeneration).

## 1. Architecture

```
 s_axis ─► sd_in_stage ─► px ──fork──► L1 … L5 ─► hd ─► sd_peak ─► pk ──fork──► sd_det_fmt ─► m_axis_det (unchanged)
                               │                  │ (observed)        │ (observed)│
                               │                  ▼                   ▼           │
                               │           ┌─ sd_ovl_progress ◄───────┘           │
                               │           │     prog_rows                        │ records
                               ▼           ▼                                      ▼
   sd_overlay  ┌──────────────────┐  ┌───────────┐ scan  ┌──────────────────────────────┐
               │ delay line       │  │  painter  │◄──────│ record ring (256 x 35 b)     │
               │ sd_fifo {sof,px} │  │  row y    │ free  │ {eof,y,x,cls,hw,hh,dx,dy}    │
               │ 9,600 x 9 b      │  └─────┬─────┘──────►└──────────────────────────────┘
               └────────┬─────────┘        │ paint (1 px/clk, later record overwrites)
                        │            ┌─────▼──────┐
                        │            │ row bank 0 │  2 x MAX_W x {valid, cls}, ping-pong;
                        │            │ row bank 1 │  the emitter clears what it read
                        │            └─────┬──────┘
                        └───────► emitter ◄┘ ─► palette / grey ─► m_axis_vid (RGB, TUSER=SOF, TLAST=EOL)
```

* **Pixel fork.** The accepted pixel stream after `sd_in_stage` (zero-filled, always complete
  frames) goes to L1 and to the delay line; a pixel moves only when both accept
  (`px_ready = l1_ready && dl_ready`). `dl_ready` is a register compare, L1's `s_ready` does not depend on
  its `s_valid`, so there is no combinational loop.
* **Record fork.** The `sd_peak` records (detections in raster order, then one end-of-frame record) go to
  `sd_det_fmt` and to the overlay's record ring; again both must accept. With the ring never full (§6)
  the detection path sees exactly the handshakes it saw before: `m_axis_det` content is unchanged by
  construction, and its timing too as long as the ring has room.
* **Record ring.** One entry per record, written in arrival order; the half-sizes are clamped to
  HMAX_HALF on the way in (6-bit fields). A free pointer `fp` removes records from the head once their
  box can no longer reach the current or any later output row.
* **Painter.** For output row y: wait until the row bank is free and the progress rule (§3) holds, then
  scan the ring from `fp` and paint the outline pixels of row y into the bank, one pixel per clock: two
  side pixels for a row strictly inside a box, the clipped span `[max(x0,0), min(x1,W-1)]` for its
  top/bottom row. The scan stops at the first record whose box top `8r+4-HMAX_HALF` is below y (all later
  records are lower: raster order), at the end-of-frame record, or at the write pointer. After the last
  row of a frame the rest of the frame's records, up to and including its end-of-frame record, are freed.
* **Row banks + emitter.** Two banks of MAX_W × 5 bit: the painter fills row y's bank while the emitter
  sends row y−1 from the other one. The emitter pops the delay line in lockstep with its own (x, y)
  counters (the stored SOF bit is checked against them in simulation), reads the bank, outputs the
  palette colour or (p,p,p), and clears the bank entry one clock after reading it (never the read address
  of the same clock: simple dual port). After reset the banks are cleared in MAX_W clocks.
* **Memories.** Delay line (sd_fifo storage), ring and banks are 1W/1R simple dual-port arrays
  (`sd_ram_sdp` / `sd_fifo`), contract §8.

## 2. Drawing rule

Normative text: [contract.md §4.6](contract.md). In short: centre = the decoded packet centre
`(8c + dx, 8r + dy)` of contract §3.3 (v2.2 sub-cell offset; `(8c+4, 8r+4)` before v2.2 / for packet v1),
`hw = min(w//2, HMAX_HALF)`, `hh = min(h//2, HMAX_HALF)`, inclusive rectangle `x0 = cx−hw … x1 = cx+hw`,
`y0 = cy−hh … y1 = cy+hh` (so the drawn box is `(2hw+1) × (2hh+1)`), 1-px outline, pixels outside the
frame not drawn, **later detection in raster order wins** where outlines overlap, colour `PALETTE[class]`.
Boxes larger than 65 px are clipped to 65 px around their centre (HMAX_HALF = 32): this bounds how far
below its cell a box can reach, which bounds the delay line (§5). The trained model's boxes are at most
39 × 36 px on the test video and the 200-frame test set, so nothing is clipped in practice.

Why "later wins" is cheap: the painter visits the records in ring order = raster order and simply
overwrites the bank entry, the same painter's algorithm `overlay_frame` uses.

## 3. Correctness does not depend on timing: progress

Row y may be emitted only when every box that can touch it is known. A box of grid row R reaches up to
`8R + 4 − HMAX_HALF`, so row y needs all grid rows `R ≤ K(y) = floor((y + HMAX_HALF − 4) / 8)`.
The painter's condition is

```
eof_of_this_frame_received  ||  8 * prog_rows + 4 > y + HMAX_HALF      (⇔ prog_rows > K(y))
```

`prog_rows` comes from `sd_ovl_progress`, which only observes handshakes:

* `sd_peak` decides grid row R−1 while it processes head row R and runs the end-of-row evaluation of
  row R−1 right after the last cell of row R, **before** it is ready for the next cell. This is a
  documented property of `sd_peak` (header comment, "Property relied on by sd_ovl_progress").
  So: after the head cell with `eol` of row R is accepted, the first later clock with `hd_ready = 1`
  means "every detection of rows ≤ R−1 has been loaded into the peak output register".
* That candidate (count R) is applied only in a clock in which the peak output register is empty
  (`!pk_valid`): then everything loaded before has passed the fork into the ring, and anything loaded
  later is of row ≥ R. Applying later is always safe, never earlier.
* Candidates carry a frame tag (head SOF count) and apply only to "the frame after the last end-of-frame
  record handed over"; `prog_rows` returns to 0 when an end-of-frame record is handed over. The painter
  uses `prog_rows` only while the end-of-frame record of its own frame has not arrived, and in exactly
  that situation the peak is still on the painter's frame. Rows `R ≥ Hg−2` never get a candidate before
  the frame ends (the last head row goes to the flush row and the end-of-frame record), so the bottom
  ~HMAX_HALF+12 rows of every frame wait for the end-of-frame record.
* The RTL checks the contract in simulation: `sd_overlay` raises `$error` if a detection record of a row
  `< prog_rows` ever arrives (it never did in any run; mutants P1–P3 that break the rule trigger it).

The painter itself never assumes anything about time: it waits for progress, the emitter waits for the
painter (bank flags) and the delay line, the input waits for delay-line space. If the boxes are late,
the video is late, never wrong.

## 4. Back-pressure and deadlock freedom

Wait-for edges: fork(px) → {L1 space, delay-line space}; pipeline → downstream; `sd_peak` → {`sd_det_fmt`
(det FIFO, frame-info FIFO), ring space}; painter → {bank free, progress}; emitter → {painter, delay-line
data, `m_axis_vid` space}; delay-line space → emitter. The only cycle that does not pass through an
external TREADY is

```
painter waits for progress  →  progress needs input rows ≤ 8K(y)+30 in the pipeline (fork)
   → fork needs delay-line space  →  delay line drains only when the emitter passes row y  →  painter
```

plus its variant through the ring (`sd_peak` blocked by a full ring that only the painter frees).
Both are broken by sizing, and the generator asserts the bounds:

1. **Delay line ≥ deadlock-free minimum.** When the painter waits for row y, the emitter has sent every
   row < y, so the delay line holds rows y, y+1, … If it is full it holds `D/W` rows from y. Progress for
   row y needs the pipeline to have received input rows ≤ `8·K(y) + 30` (3×3 convs need the next input row,
   2×2 pools both rows: `gen_rtl.input_rows_for_grid_row`, = 8K+30 for this network) ≤ `y + HMAX_HALF + 30`
   (v2.2: K(y) ≤ (y + HMAX_HALF)/8; v2.1: `y + HMAX_HALF + 26`).
   With `D ≥ (HMAX_HALF + 31) · MAX_W` = 63 lines = 8,064 px (v2.1: 59 lines, 7,552 px) those rows have all passed
   the fork, so the pipeline can produce the progress (the peak is not blocked: see 2). The frame end needs the
   rows from `H − HMAX_HALF − 16` to the last one, 48 lines, also below the bound.
2. **Ring never full while the painter waits.** Live records lie between the painter's row (minus
   HMAX_HALF + 8 rows since v2.2; + 4 before) and the newest decided grid row, which is at most D pixels of input ahead of the
   emitter. The 3×3 NMS allows at most one detection per 2×2 cells; per width W ≥ 16 the generator bounds
   live records + end-of-frame records (frames of ≥ 2 grid rows) and takes the worst width: 145 → 256 entries.
3. **External stalls only delay.** `m_axis_det` TREADY low: det FIFO fills, `sd_peak` stalls, progress
   stops, the painter waits, the video stops at the next row that needs new boxes, the delay line fills,
   `s_axis_tready` falls. `m_axis_vid` TREADY low: delay line fills, input stalls, the pipeline drains into
   its FIFOs; the detection output keeps running until it needs new input. Both resume when TREADY returns.
   The two outputs are therefore **coupled**: a long stall on one eventually stalls the other (documented
   in contract §4.6) — the price of having no frame buffer.

Tested: runs `bp_s3_vid_stalled` (m_axis_vid held low in bursts of 20k–200k clocks), `bp_s4_det_stalled`
(m_axis_det held low in bursts), `bp_s2_both_burst`, `bp_s1_both_random`: delay line full (max level
= depth), input stalled millions of clocks, every pixel and beat exact, no watchdog trip.

## 5. Delay-line sizing (analytic, `gen_rtl.overlay_sizing`)

Let A = 30 (grid row K is decidable once input row 8K + A is in), L4 needs 64F clocks per grid cell, i.e.
**8 input lines** for one head row (Wg cells × 64F / (W·F)), and c ≈ a few hundred clocks of pipeline
latency that do not scale with W.

* Row y becomes paintable when grid row K(y) is decided: input row `8K+A` complete, + 8 lines (L4 computes
  head row K+1), + c. The input is then at row `8K + A + 8 + c/(W·F)`, while the emitter is at row y.
* Occupancy at that moment ≤ `(8K + A + 8 − y + 1) · W + c/F` ≤ `(HMAX_HALF + A + 9) · W + c/F`
  = `(HMAX_HALF + 39) · W + c/F` (K(y) ≤ (y + HMAX_HALF)/8: since v2.2 a box centre of grid row K can be anywhere
  in rows 8K..8K+7, so row y needs every grid row K with 8K ≤ y + HMAX_HALF; with the fixed cell centre 8K+4
  of v2.1 it was K(y) ≤ (y + HMAX_HALF − 4)/8 and 4 rows less).
* After that the emitter catches up at 1 px/clock against 1 px/F input; + 2 rows of slack for the
  painter (it needs ≤ (F−1)·W clocks per row, see below) and the row in emission.
* **Depth = (HMAX_HALF + 41) · MAX_W + 256 = 73 · 128 + 256 = 9,600 px** (v2.1: 9,088 px; `LAT_CONST_PX = 256` covers c/F:
  the measured latency table `reports/latency.md` fits `30·W + 160` px from the cell's last row, i.e.
  c/F ≈ 160 px at W = 16 and ≈ 30 px at W = 128).
* Deadlock-free minimum (timing-free, §4): `(HMAX_HALF + 31) · MAX_W` = 8,064 px (v2.1: 7,552). The generator
  uses the larger of the two.

Measured in v2.1 (max delay-line level, input exactly 1 px / F, both TREADY = 1): 8,630 (32 real 128×128
frames and the size sweep), 8,643 (48 frames, every local maximum a detection), 8,618 (frames up to 128×512);
depth 9,088 → margin ≈ 450 px = 3.5 lines at W = 128. v2.2 (depth 9,600, +4 rows waited for): see
reports/overlay_regression.md (max level per run). Zero input stall in all zero-stall runs.

**Painter budget.** Painting row y costs 2 clocks per scanned record + 2 per side row or up to 65 per
top/bottom row of a box. The no-stall argument assumes this stays below ~(F−1)·W clocks per row (384 at
F = 4, W = 128), true for the trained model and for the all-local-maxima stress (`lowthr_periodic`,
21.8 boxes / frame: zero stall). A pathological frame with many boxes whose top edges share one row
exceeds it; then the input stalls (back-pressure), the content stays exact.

**Memory cost (honest).** 9,600 × 9 bit = 86.4 kbit = **75 lines** of 128 px (v2.1: 9,088 px, 71 lines): 66 % of a
128 × 128 grey frame (131 kbit) or 16 % of the largest legal frame (128 × 512). It is far from "a few lines": the
boxes of grid row K are only known ~31 input lines after that row's last pixel (`reports/latency.md`) and a box
can start HMAX_HALF lines above the top row of its cell (its centre can be anywhere in the cell since v2.2). Smaller HMAX_HALF shrinks it by MAX_W pixels per pixel of
half-size (`--hmax-half 16`: 7,040 px = 55 lines); the latency part (~39 lines) is fixed by the network's
receptive field and the folded L4. The ring is 256 × 35 bit (9.0 kbit; 29 bit before the v2.2 dx/dy fields) and the banks 2 × 128 × 5 bit.

## 6. Ring sizing

See §4 item 2; `params.json` → `overlay.ring_live_records_bound` (145) and `ring_depth` (256). Measured max
ring level: 72 (back-pressure runs with every local maximum detected), 5 with the trained threshold.

## 7. CSR / reset

* `STATUS.busy` additionally includes `ovl_busy` (delay line non-empty, ring non-empty, a bank full, the
  emitter or painter inside a frame). The overlay finishes a frame up to ~HMAX_HALF + 12 rows after the
  footer (bottom rows wait for the end-of-frame record), and it uses `cfg_w`/`cfg_h`; with the extra term
  the size/THRESH protection of contract §6 also covers it. (Bug OVL-1: the bank clear after reset first
  counted as busy and refused the first CSR writes; it now does not — it uses no frame state.)
* Reset drops everything like the rest of the core; the banks are cleared in MAX_W clocks after reset.
  The system harness does not model the video of a frame killed by a reset (RESET scripts are rejected
  in the overlay build): see "skipped".

## 8. Verification

* **Unit (cocotb, Icarus, `tb/cocotb/overlay`).** The bench plays a *legal* peak/progress producer with
  random timing: records paced by the pixel stream (grid row r released 8r + 8 + lag input rows after the
  frame start, random lag), `prog_rows` raised after random delays (sometimes less than allowed, sometimes
  never → end-of-frame only), returned to 0 with the end-of-frame handshake; random pixel valid, random
  and bursty `m_vid_tready`. Detections: random incl. corners and edges, zero and huge w/h (clamp),
  clusters of adjacent cells (overlapping outlines, NMS deliberately violated), outlines exactly on / one
  pixel beyond each frame border, frames without detections; "slow peak" holds of up to 3,000 clocks between
  a row's progress and the next row's records.
  Sizes 16×16, 128×64, 64×128, 24×40; configs HMAX_HALF 32 (generated default), HMAX_HALF 8 with a
  64-entry ring, and a 300-entry delay line with unpaced records (s_px back-pressure from a full delay line).
* **System (Verilator, `tb/verilator/run_ovl_regress.py`).** `make_vectors.py --overlay` writes the
  expected video (`golden.overlay_frame(frame, golden.peaks(head))` for every frame incl. zero-filled ones);
  the harness compiled with `-DSD_OVL` compares every `m_axis_vid` beat (24 bit + TUSER + TLAST) in order,
  checks stability under back-pressure on both outputs, and keeps all old checks (every det beat, every head
  cell, CSR counters, watchdog). 18 runs per F (F=4 and F=16): real frames, every-local-maximum stress, back-pressure seeds on
  both outputs, size sweep incl. 16×16 / 128×64 / 64×128 / 16×128 / 512-row frames, odd widths, protocol
  errors, fuzz, 1,030-frame frame_id wrap, CSR safety / race.
* **Mutants (`tb/verilator/mutate_ovl.py`).** 11 deliberate bugs (progress ignored / off by one, bank not
  cleared, clamp missing, edge/side rule, clipping, ring freeing, scan stop, three progress-tracker bugs);
  see `reports/overlay_mutation.md`.

Results: `reports/overlay.md`.

## Skipped / limitations

* **Reset scenarios with the overlay** (`reset_mid`, `reset_hold`): not run in the overlay harness (the
  expected video of a frame killed by a reset is not modelled; RESET scripts are rejected in the `-DSD_OVL`
  build). The overlay's reset itself is simple (all state reset, banks cleared), but it is not
  system-tested.
* **SVA bind checkers** were not extended to the overlay; the overlay has three simulation `$error` checks
  (delay-line SOF alignment, progress contract, flush past the write pointer).
* **F16_ovl** is generated, lint/yosys-clean and passes the same 18-run system regression as F4_ovl, but was
  not included in the current routing checks.
* The worst-case painter load (many boxes with an edge on the same row) can stall the input (§5);
  correctness is unaffected.
