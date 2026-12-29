# Design decisions

## 1. Single-pass union-find instead of two-pass or run-based CCL
* A streaming two-pass CCL needs a frame buffer (1 Mbit at 1024x1024); single-pass with an equivalence (merger)
  table needs only one label row (1024 x 12 b) plus per-label tables.
* Features (area, bbox, sum_x, sum_y) are accumulated on the fly and merged on union, so the label image is never
  stored. The price is a per-label feature table (4096 x 121 b = 28 DP16KD) and a capacity limit of 4,095 labels per
  frame (overflow flag, label recycling is the stretch goal).

## 2. Window registers hold *roots*, the row buffer holds *raw* labels
* A, B, C, D are always resolved roots (`a_window_roots` SVA checks it every accept cycle against a shadow MT).
* The row buffer stores whatever label was a root when the pixel was written; it can be stale. `find()` resolves it
  only when the raw upper label changes (`rawC' != rawC`), otherwise C' = B' (same raw label, already resolved).
* Consequence: at most **one union per pixel** (D or A against C). If B != 0 it is 8-adjacent to A, C and D, so
  X == B == C and no union is possible; this also made the hi->lo substitution trivial (A' = B, B' = union ? lo : C),
  which removed two comparators from the critical path.

## 3. Simple-dual-port RAMs only, all writes serialised by one stall FSM
* A 4096x12 merger table with two write ports does not map to EBR on ECP5 (265k LUT4 in a prior experiment).
  MT, FT and LB are `sdp_ram` (1W + 1R, registered read, read enable) -> 36 DP16KD, 2.6k LUT4 for the whole top.
* Every micro-op has a fixed cost (spec §3.3): union 4, flush 3, find depth+3, row prep 4 cycles. The Python model
  counts the same costs, so STALL_CYCLES is predicted **exactly** (10,345 volume frames, 0 differences).

## 4. Timing closure moved the cost model (bug-for-bug agreement kept)
First P&R gave 38 MHz. Each fix changed a micro-op cost, and the model/spec were changed in the same commit:
| fix | Fmax |
|---|---|
| baseline | 38 MHz |
| register slices between guard / morph / core | 54-58 MHz |
| register FT read data before the 121-bit merge (union 3->4, flush 2->3) | 65 MHz |
| scanner decision on registered RAM data (SC_DEC) | 69 MHz |
| find: speculative chase `mt_ra = mt_q`, decision on registered data (depth+2 -> depth+3) | 67-69 MHz |
| LB prefetch one more pixel ahead into a register (row prep 3 -> 4) | 67 MHz |
| registered FIFO flags, scanner prefetch independent of TREADY | 69 MHz |
| `labeled` without the lo/hi compare, registered `lab_full`, state-only RAM addresses | **82-83 MHz** |
The ECP5 DP16KD clock-to-out (~5.8 ns without the output register) dominates: every path that starts at a RAM
output had to end in a register. 100 MHz would need the EBR output register (2-cycle reads) — reported, not done.

## 5. One frame in flight
frame_guard accepts a SOF only after the core has pushed the previous marker. It costs the morph drain (one row)
between frames but makes config latching trivial and makes "exactly one marker per accepted frame" a provable
property (`a_one_in_flight`, `a_marker_le_start`).

## 6. Malformed frames become an abort beat, not silent garbage
Early/late EOL and mid-frame SOF produce one abort beat that travels in order through morph to the core; the core
runs the EOF scanner in discard mode (clears MT/FT, emits no records) and sends a marker with `framing_err`.
Overflow is handled the same way (`overflow` bit, no records): a frame is either right or flagged, never wrong.

## 7. Features: sum_x / sum_y instead of centroids
Centroid = sum/area needs a divider; the host does it. sum_x, sum_y are exact integers and compare bit-exactly with
values computed from OpenCV's label image. Area is u21 (the plan's u20 cannot hold a 1024x1024 all-ones frame).

## 8. Verification strategy: independent oracles + methods that find different bugs
* Golden model (a) mirrors the RTL's allocation order and stall cycles -> ordered, cycle-exact comparison.
* OpenCV and an independent C++ BFS oracle share no code with the union-find -> protect against "model and RTL
  both wrong". The model itself is gated against OpenCV first (300 images, 44,691 blobs).
* Exhaustive enumeration (every 5x5 frame, back to back, no reset) catches rare shapes and state leaks; SVA catches
  internal invariant violations even when outputs happen to be right; formal proves invariants for all inputs on a
  small build; the mutation kill matrix measures what each method actually adds.

## 9. Why pyuvm and Verilator both
cocotb 2.1 refuses Verilator 5.020, so the UVM-style environment (agents, sequences, scoreboard, coverage) runs on
Icarus at ~20k cycles/s with <= 64x64 frames; volume/exhaustive/SVA run in a Verilator C++ harness at ~100x that.

## 10. Label recycling (stretch, `cca_core_rc`, docs/spec_rc.md)
* **Why a second core instead of changing v1:** v1's results (71.3 M exhaustive frames, formal, mutation, P&R) stay
  valid only if its RTL does not move. The rc core reuses v1's datapath line by line (labelling rule, window of
  roots, union by smaller root, first-hop compression, run flush and their costs) and replaces the EOF scanner.
* **Completion detection without scanning the label space:** the root of every run of row y-1 is queued while row y
  is processed (the finds that v1 already does for `rawC` give it for free), and a row-end pass checks each queued
  root: still a root, area != 0, `ymax != y`. Cost 3 cycles per candidate + 5 per record, paid at the end of the
  row. In a video system this is NOT generally hidden in horizontal blanking: a row-end pass costs up to
  2 + 8 x ceil(W/2) cycles (4,098 at W=1024, 2,562 at W=640) against 160 blanking cycles per 640-pixel VGA line, so
  for dense rows it is absorbed by an input FIFO (the iCE40 demo's 4,096-entry pixel FIFO) and only the per-line
  average must fit the budget. Duplicate candidates are harmless (FT is cleared when a
  blob is emitted, so the second visit sees area 0).
* **Free list as a deque in one SDP RAM:** completed roots are pushed back at the head (`rp-1`, reusable at once);
  labels killed by a union are appended at the tail and released one row later (`fp <= mark`), because the row
  buffer of the next row and find paths still reach them. A single RAM with four pointers keeps "one write port,
  one FSM"; the head entry is prefetched so allocation stays a 1-cycle pixel accept.
* **End of frame without a scan:** an internal background row (virtual row) after the last row reuses exactly the
  same machinery, so the last row's blobs complete the same way as all others; there is no second code path.
* **Sizing by width:** at most floor((3W+1)/4) labels are alive (section 4 of the spec; the maximum of T+A+A is
  machine-checked by `scripts/live_bound_proof.py`, the link RTL live labels <= T+A+A is a paper lemma, checked
  numerically per row in the model gate and by the SVA `a_rc_live_bound` in simulation), so
  1,024 labels (FT 1024 x 121 b) serve W <= 1024, H <= 1024 and any number of blobs such a frame can hold (at most
  262,144; the blob count is not limited by the label memory); v1 needed 4,096 labels and still capped at
  4,095 blobs per frame. The overflow flag is kept for undersized builds; it is reachable only there.
* **Order of records** is completion order (row by row, then queue order), not label order; the model predicts it
  exactly (persistent model: allocation order depends on the free-list history).
* **STALL_CYCLES excludes record back-pressure** (records are now emitted mid-frame); otherwise the value would depend
  on the downstream and could not be predicted from the image alone.

## 11. iCE40 UP5K VGA60 demo
* One clock domain at the 25.125 MHz pixel clock (PLL from 12 MHz). The full-chip P&R critical path lies in the rc
  core and closes at 29.1-30.0 MHz (5 seeds; reports/ice40/nextpnr_best.log), so a 2x core clock (the usual fix for a stalling core) is not available; instead a
  4,096-entry pixel FIFO (2 EBR) absorbs line-to-line bursts and the per-line average must stay <= 160 stall cycles.
* The camera cannot be stalled: on FIFO overflow the frame is aborted with the core's existing abort path (marker
  with `framing_err`), so a frame is either complete and exact or flagged; already streamed records are genuine.
* Overlay: drawing boxes per line would need all boxes per line (or 4x10-bit comparators per box per pixel); a
  1-bit 640x480 frame buffer in SPRAM (19,200 x 16-bit words, 2 SPRAMs) costs no EBR. Double buffering uses all 4
  SPRAMs; the display buffer is cleared as it is read, so no separate clear pass is needed.
* Resources (yosys synth_ice40 + nextpnr-ice40, SG48): 3,159 LUT4, 1,288 FF (4,180/5,280 logic cells), 29/30 EBR
  (24 of them the rc core at 640/512), 4/4 SPRAM, 1 PLL, 0 DSP; Fmax 29.11-29.95 MHz on 5 seeds (25.125 MHz
  required, no --timing-allow-fail), icetime 29.27 MHz.
* First P&R missed timing (23.75 MHz) in the pattern generator, not in the core (bug_log BUG-13).
