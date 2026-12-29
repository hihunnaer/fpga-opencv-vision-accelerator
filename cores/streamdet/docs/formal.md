# Stretch 3 — formal verification (SymbiYosys)

> Archived verification record. See [current checks](../PUBLIC_STATUS.md) for tests completed after the signed-clamp correction.

Spec item: *prove, on a reduced configuration, one of: inter-layer handshake no-loss /
no-duplication; the peak unit equals a naive reference.* Both are done:

| proof | DUT (unchanged RTL) | kind | result (see `reports/formal.md` for times) |
|---|---|---|---|
| **A1** | `sd_fifo`, WIDTH 8, DEPTH 2, 3, 4, 5, 8, 16 | **unbounded** (`abc pdr`) | PASS for every depth |
| **A2** | `sd_maxpool2` (C=1, MAX_W=4) → `sd_fifo` (DEPTH 2) chain | **unbounded** (`abc pdr`) | PASS for every configuration (enumerated) |
| **B**  | `sd_peak` (MAX_WG=4) vs a naive contract-§3 reference | **bounded** (`abc bmc3`) over whole frames + footer | PASS (no counterexample) up to the stated depths |

Every proof is paired with deliberately broken RTL copies (**mutants**) that must produce a
counterexample — they all do. Nothing in `rtl/` was modified: all properties live in harnesses
under `formal/` (`ifdef FORMAL`), the RTL is read with `-DSYNTHESIS` (which only hides its
simulation `$error` checks; behaviour is identical).

```
make formal          # formal/run_formal.sh: all tasks, exit != 0 if a proof fails or a mutant survives
make formal-quick    # same without the slow tasks (A1 DEPTH 16, A2 cover, B 4x4 / free timing / wide)
formal/run_formal.sh --mutants-only   # only (re)generate the mutant copies in build/formal/mut/
```

Not part of `make all`. Work directories (traces, logs) go to `build/formal/run/<job>_<task>/`,
the summary table to `build/formal/run/results.tsv`.

## 0. Tools and engines

* SymbiYosys built from the yosys-0.33 tag (`/opt/sby/bin/sby`, override with `SBY=`), Yosys 0.33,
  `yosys-abc`, z3. No boolector/yices: every sby file sets `aigsmt z3` (ABC counterexamples are
  replayed with z3).
* `abc pdr` — IC3/PDR, unbounded: PASS means an inductive invariant was found, i.e. the
  properties hold in **every reachable state, for traces of any length**.
* `abc bmc3` — bounded model check: PASS at depth N means no trace of ≤ N clocks (from reset)
  violates a property.
* `smtbmc z3` — cover traces (reachability) for A1/A2 and the mutant BMC of A1.
* All runs of B go through a combinational resynthesis of the flattened model first
  (`flatten; memory_map; opt; techmap; abc -g AND`, equivalence preserving) — about 3× fewer
  SAT variables.
* Yosys 0.33 has no concurrent SVA with `##` and no hierarchical references in `read -formal`;
  every property is an immediate `assert`/`assume`/`cover` inside `always` blocks, with
  `$past` and `(* anyconst *)`. Harnesses only observe the DUT ports.

## 1. Proof A1 — `sd_fifo` no loss / no duplication (unbounded)

Harness `formal/fv_fifo.sv`, job `formal/fifo.sby`. All DUT inputs (`s_valid`, `s_data`,
`m_ready`) are free every clock — no assumption about the source or the sink at all (not even
AXI hold rules); `rst_n` is low in the first clock and free afterwards (the scoreboard resets with
the DUT, so a reset at any time is covered).

**Tagged-token scoreboard.** `f_cnt` = pushes − pops. On an arbitrary push (the solver raises a
free input `pick`, at most once per reset epoch) the harness latches the pushed value and the
number of items ahead of it. Each pop decrements that number; the pop at which it is 0 must
deliver exactly the tagged value, and the tag retires. Because the tagged push is arbitrary,
**every** item leaves exactly once, in order, unmodified.

| property | assertion |
|---|---|
| no loss / no duplication / in order / data intact | tagged item: `tr_ahead < f_cnt` while inside; at its pop `m_data == tr_val` |
| no extra items, bounded occupancy | `level == f_cnt`, `f_cnt <= DEPTH` |
| AXI-stream output | `m_valid & !m_ready` ⇒ next clock `m_valid` and `m_data` unchanged |
| no output bubble | `level != 0 ⇒ m_valid` |
| ready only drops when (almost) full | `!s_ready ⇒ f_cnt >= DEPTH-1` (the documented one-clock refill transient) |
| drain bound (liveness, bounded form) | `m_ready=1, s_valid=0` for DEPTH consecutive clocks ⇒ `level == 0` |

Configurations: WIDTH = 8 (data-independent design: wider words add nothing), DEPTH = 2, 3, 4,
8, 16 (every depth instantiated in the design: inter-layer FIFOs 2/3/4, frame-info 8, detection
output 16) and 5 (non-power-of-two storage, pointer wrap at 3). Covers (`cover_d3`): full FIFO,
tagged item passing through a full FIFO, simultaneous push+pop at DEPTH-1.

## 2. Proof A2 — reduced inter-layer chain `sd_maxpool2 → sd_fifo` (unbounded)

Harness `formal/fv_pool_chain.sv`, job `formal/pool_chain.sby`:

```
free source ──valid/ready, sof/eol──► sd_maxpool2 (C=1, MAX_W=4) ──► sd_fifo (DEPTH 2, {sof,eol,data}) ──► free sink
```

Configuration: `cfg_w ∈ {2,4}`, `cfg_h ∈ {2,4,6,8}` (anyconst: fixed for the whole trace, the CSR
only changes the size while idle). Source valid/data and sink ready are free every clock; the
source's `sof/eol` are assumed to follow the raster position (contract §4.3: frames inside the
pipeline are always whole); `rst_n` is low in the first clock and free afterwards. Scoreboard on
the **output grid**:

* `pend` = outputs owed: +1 when the pixel completing a 2×2 block is accepted, −1 per sink
  handshake; asserted `pend == fifo.level + pool.m_valid ≤ 3` (nothing lost, nothing invented,
  everything owed is buffered).
* An arbitrary output position (`oy, ox`, anyconst) and an arbitrary frame (`pick` on the
  completing pixel) are tagged: the harness records the 4 pixels of that block, latches
  `max(4 pixels)` and the number of owed outputs ahead; the sink handshake at which that reaches 0
  must deliver exactly that value **at sink raster position (oy, ox)**.
* Every sink beat has `sof`/`eol` matching the sink's own raster counters (so frames are
  delimited correctly back to back).
* AXI-stream hold/stability on both links (pool → FIFO and FIFO → sink); drain bound (sink ready,
  no input for 4 clocks ⇒ `pend == 0`); bookkeeping lemmas (raster counters in range, the
  input/output position relation modulo the frame size).

A single PDR run with the size free did not converge within 40 min; the configuration space is
therefore **enumerated**: 8 PDR runs (`prove_wWhH`), one per (W, H), each with 8 free data bits,
plus `prove_db2` (size free, 2 free data bits). Together they prove the chain for every reduced
configuration.

## 3. Proof B — `sd_peak` equals a naive reference (bounded)

Harness `formal/fv_peak.sv`, job `formal/peak.sby`. DUT `sd_peak #(MAX_WG=4)`, grid fixed per
task (2×2, 3×2, 3×3, 4×4), THRESH anyconst (all 16 bits free).

**Reference (written from the contract text, not from the RTL).** For the arriving cell: a serial
argmax loop over the 10 class logits with strict `>` (⇒ smallest index on ties), `w/h =
clamp(logit, 0, 1023)`. Detection: `score > THRESH` (signed) and every in-grid 3×3 neighbour that
precedes in raster order is `<` score, every later one `<=` score. (The DUT uses a 3-stage
tournament argmax, a 2-row cell memory and a sliding 3×3 window — structurally unrelated.)

**Decomposition (symbolic cell + tagged frame).** A first version stored whole frames and compared
every record with a full-frame reference; BMC did not get past ~25 clocks. The final harness:

* an arbitrary cell `(tr_r, tr_c)` (anyconst) and an arbitrary frame (`pick` on its SOF cell)
  are chosen; while that frame is received the harness records the cell's naive argmax/class/score,
  clamped w/h and the scores of its in-grid neighbours;
* in the tagged frame's output (located by counting end-of-frame records, like a FIFO token) the
  chosen cell is emitted **at most once**, **only if** the reference says detection, with exactly
  the reference class/score/w/h, never before all its neighbours were received; at the tagged
  frame's end-of-frame record it has been emitted **iff** the reference says detection;
* for **every** frame: records strictly increasing in raster order and inside the grid, the
  end-of-frame record only after the whole frame was received, the input never more than one frame
  ahead of the record output, AXI-stream hold/stability on the record output.

Since cell and frame are arbitrary, each frame's record sequence equals the raster-ordered list
of reference detections, so the per-frame count also matches.

**Data narrowing.** Comparator networks over 10 × 16-bit logits (tournament vs serial argmax,
in every window position) make the SAT problems grow exponentially with depth (measured: with all
10 classes free and arbitrary timing, ×1.5–2 per clock from clock ~20 on, where the first
detection decision becomes possible). The main runs therefore build each class logit
*structurally* in the harness from 4 free bits: `{-4..3, -32768, 32767}` (`FV_NARROW`) — ties and
plateaus become likely and the int16 extremes are kept; w/h logits (16 bits) and THRESH (16 bits)
stay completely free. Two runs keep the full width: `bmc_w22` (all 192 input bits free) and
`bmc_w22c1` (one class: score, w, h full 16 bit).

**Timing.** Arbitrary valid/ready also makes BMC grow quickly. The deep runs use `FV_EAGER`
(`s_valid = m_ready = 1`); `bmc_f22` keeps valid and ready free every clock (with 3 free classes)
over a whole 2×2 frame + footer; the covers and the back-pressure mutant `mut_no_bp` run with
free timing.

| task | grid | timing | class logits | other inputs | depth | covers |
|---|---|---|---|---|---|---|
| `bmc_e22` | 2×2 | eager | 10 × narrow | w/h, THRESH 16 bit | 45 | whole frame + footer (taken at clock 34) + start of the next frame |
| `bmc_e32` | 3×2 | eager | 10 × narrow | 16 bit | 55 | whole frame + footer (clock ~49); 2 detections per frame possible |
| `bmc_e33` | 3×3 | eager | 10 × narrow | 16 bit | 75 | whole frame + footer (clock ~68); a cell with all 8 neighbours |
| `bmc_e44` | 4×4 | eager | 10 × narrow | 16 bit | 120 | whole frame + footer (clock ~114) |
| `bmc_f22` | 2×2 | **free valid/ready** | 3 × narrow | 16 bit | 40 | whole frame + footer when stalls leave room; every trace ≤ 40 clocks |
| `bmc_w22` | 2×2 | eager | **10 × 16 bit** | 16 bit | 24 | the records of grid row 0 (decided at clocks 18 / 21) |
| `bmc_w22c1` | 2×2 | eager | **1 × 16 bit** | 16 bit | 36 | whole frame + footer |

**Reachability (non-vacuity).** Six witnesses, each searched with `abc bmc3` on a 3×2 grid with
free valid/ready (`reach_k`: the harness is compiled with `FV_REACH`, its only assertion is "cover k
is never reached", so the expected counterexample *is* the witness trace; `run_formal.sh` checks
that it is exactly that assertion which fails): a frame with ≥ 2 detections; a detection on a
plateau (equal later neighbour); a detection whose argmax had a class tie; a cell above THRESH
suppressed by a neighbour; a cell decided only after its frame was completely received (virtual
flush row); the next frame's first cell accepted while the record output is stalled. (`sby` cover
mode with `smtbmc z3` ran out of memory at this depth with free timing.) The same six `cover`
statements remain in the harness for cover mode.

Results and times: `reports/formal.md`.

## 4. Mutants (sanity: each proof must catch an injected bug)

`formal/run_formal.sh` writes one-line mutants of the RTL into `build/formal/mut/` (exact-text
replacement, fails if the text is not found) and runs them with the same harnesses; each must
FAIL (counterexample found).

| mutant (task) | one-line change | caught by (first failing assertion) |
|---|---|---|
| `fifo mut_noready` | `sd_fifo`: `s_ready = 1` (ignores full) | `f_cnt <= DEPTH` (overflow) |
| `fifo mut_bypass` | `sd_fifo`: bypass also when the output stage is stalled | `level == f_cnt` (stalled word overwritten = lost) |
| `fifo mut_rptr` | `sd_fifo`: read pointer does not wrap at DEPTH-1 (DEPTH 4) | tagged token data `m_data == tr_val` |
| `pool_chain mut_pool_noready` | `sd_maxpool2`: `s_ready = 1` (ignores a stalled output register) | payload stability on the pool → FIFO link (stalled output overwritten) |
| `pool_chain mut_pool_nolb` | `sd_maxpool2`: output `max(h, px)` without the line buffer | tagged output value `k_data == max(block)` |
| `peak mut_tie_earlier` | `sd_peak`: earlier neighbour `<` → `<=` | emitted cell is not a reference detection |
| `peak mut_tie_later` | `sd_peak`: later neighbour `<=` → `<` | reference detection missing at end of frame |
| `peak mut_thresh_ge` | `sd_peak`: `score > THRESH` → `>=` | emitted cell is not a reference detection |
| `peak mut_argmax_tie` | `sd_peak`: tournament keeps the larger index on ties | record fields (class) ≠ reference |
| `peak mut_no_bp` | `sd_peak`: S_EV loads a detection without waiting for the output slot | AXI stability of the record output (pending record overwritten) |

The four `sd_peak` mutants mirror the simulation mutants M1/M10/M11/M12 of `reports/mutation.md`
(there they needed real-data vector sets; here the solver constructs the tie/threshold case).

## 5. Limitations — what is NOT proven

* **Reduced configurations ≠ the full design.** A1 covers WIDTH 8 at the design's depths (FIFO
  logic is data-width independent; the 66…258-bit instances are the same RTL with wider words).
  A2 covers one pooling layer with C = 1 and MAX_W = 4 (W ∈ {2,4}, H ≤ 8 — below the contract's
  16 px minimum, which the RTL does not depend on), not the 8/16/32-channel pools at W ≤ 128 and
  not the conv engines. B covers `sd_peak` with MAX_WG = 4 (grids ≤ 4×4), not the 16×16 grid.
* **B is bounded**, not unbounded: it says nothing about traces longer than the stated depths
  (one frame + footer + start of the next frame; with eager timing). The deep runs use fixed
  timing and narrowed class logits; the free-timing run uses 3 free classes; the full-width run is
  2×2 only. No unbounded proof of B was obtained (§6).
* Assumptions: frames inside the pipeline are whole (sof/eol consistent with the raster position —
  guaranteed by `sd_in_stage`, which is not formally verified), configuration registers constant
  while a frame is in flight (guaranteed by the CSR busy protection, not formally verified),
  reset low in the first clock.
* Not covered at all: `sd_in_stage` protocol-error handling, conv engines/requant, `sd_det_fmt`,
  CSR, the overlay, the full top-level composition, X-propagation, timing.
* The RTL is read with `-DSYNTHESIS` (its simulation-only `$error`/`$fatal` blocks are skipped);
  these checks are subsumed by the harness assertions (sof/eol, FIFO overflow).
* Run times depend on the machine load (4 vCPU; several runs in parallel).

## 6. Skipped / not reached

* **A2 with the size free and 8 data bits in one PDR run** (`pool_chain.sby` task `prove`): no
  invariant within the 40-min timeout (PDR at frame 34). Replaced by the 8 fixed-size PDR runs
  plus `prove_db2` (size free, 2 data bits), which together cover the same configuration space.
* **A2 by k-induction** (`smtbmc z3`, depth 48): induction fails — the harness cannot name the
  pool's internal row/col or the FIFO's stored sof/eol bits (no hierarchical references in Yosys
  0.33 `read -formal`, and adding ports to the RTL was ruled out), so unreachable states with a
  stalled sink can hold inconsistent data forever. PDR finds the needed invariants itself.
* **B unbounded** (PDR / k-induction on `sd_peak`): not reached. PDR on the 2×2 harness was not
  pursued further after the BMC scaling measurements (the window/memory state plus 16-bit
  comparators is far beyond what PDR closed for the much smaller pool chain).
* **B with the full-frame reference** (first harness version, every record checked against a
  stored copy of the whole frame, `build/formal/fv_peak_fullref.sv.bak`): BMC stalled at ~25 clocks
  (Yosys `proc` also took > 10 min on the procedural reference until it was rewritten with
  generate loops). Replaced by the symbolic-cell decomposition of §3.
* **B with all 10 × 16-bit logits over a whole frame**: only grid row 0 (`bmc_w22`, depth 24);
  whole frames use the narrowed logits or one full-width class.
* **B with free valid/ready on grids larger than 2×2**: only 2×2 (`bmc_f22`); 3×2 with free timing
  is used for covers and the back-pressure mutant only (bounded, cex/cover search).
* **B cover mode** (`smtbmc z3`, 3×2, free timing, depth 55): the solver was killed for lack of
  memory after 23 min; replaced by the `reach_k` witness searches with `abc bmc3` (all found in
  ≤ 13 s, at clock 50 for the end-of-frame witnesses, clock 25 for `reach_4`).
* Not attempted: `sd_in_stage` (protocol errors), conv engines, `sd_det_fmt`, CSR, overlay.
* Process note: during development several exploratory sby runs were started without a
  timeout and could not be stopped under the session's rules (no `kill`); they ran in parallel
  with the final run, so the run times in `reports/formal.md` are pessimistic.

## 7. Files

| file | |
|---|---|
| `formal/fv_fifo.sv`, `formal/fifo.sby` | A1 |
| `formal/fv_pool_chain.sv`, `formal/pool_chain.sby` | A2 |
| `formal/fv_peak.sv`, `formal/peak.sby` | B |
| `formal/run_formal.sh` | mutant generation + all tasks + summary; exit ≠ 0 on any unexpected result |
| `reports/formal.md` | results table of the last full run |
| `Makefile` | `formal`, `formal-quick` |

## v2.2 (sub-cell centre offset, packet v2)

`sd_peak` gained the parameters `NCH` (12 / 14 head channels) and `WH_MAX` (1023 / 511) and the outputs
`m_dx`/`m_dy`. `fv_peak.sv` follows: with `define FV_V2` the DUT is `sd_peak #(NCH=14, WH_MAX=511)` (the
configuration of every generated F-top), the reference computes the offset codes `clamp(ch12/13, −4, 3) + 4`
(written as a case table, independently of the RTL's bit trick) and the 511 clamp, and the symbolic cell's record
must carry them; with FV_NARROW the offset logits are drawn from {−4..3, −5, 4, −32768, 32767}. Without FV_V2 the
harness asserts dx = dy = 4. New tasks: `bmc_v2e22`, `bmc_v2e32` (PASS) and the mutants `mut_ofs_swap`,
`mut_ofs_clamp`, `mut_wh1023` (FAIL, as required). Every sby task now runs with a solver time limit
(`timeout 2400` in each .sby, plus an outer `timeout` in `run_formal.sh`). Results: reports/formal.md.

## v2.3 — proofs of the variant tops (F4_320, F4_pcb, nano)

Before v2.3 the proofs above covered only the parameterisations of the main F-tops. Every module or
parameterisation that a variant instantiates and the main suite does not now has its own proof. All tasks
are in `formal/run_formal.sh` (descriptions start with `[v2.3 <variant>]`), with a solver time limit, and
each new proof has mutants that must fail and witnesses that must be reached.

```
make formal-variants         # formal/run_formal.sh --variants: only the variant tasks
make formal-variants-quick   # same, without the slow tasks
make formal / formal-quick   # main + variant tasks together
```

| proof | variant | DUT (configuration) | harness / job | kind |
|---|---|---|---|---|
| **B320** | F4_320 | `sd_peak #(NCH 14, WH_MAX 511)` with **non-power-of-two MAX_WG** 3 / 5 / 6 (F4_320: 40) | `fv_peak.sv` / `peak_npow2.sby` | bounded (`abc bmc3`) |
| **A2-320** | F4_320 | `sd_maxpool2 (MAX_W 6) → sd_fifo`: a 3-entry line buffer (F4_320: 160 / 80 / 40 entries) | `fv_pool_chain.sv` / `pool_chain.sby` | **unbounded** (`abc pdr`) |
| A1-32 | F4_320, F4_pcb | `sd_fifo` DEPTH 32 (the detection FIFO, OUT_DEPTH 32) | `fv_fifo.sv` / `fifo.sby` | v2.3: **not reached** (`abc pdr` and `abc bmc3` depth 70 both hit the 40-min limit). **v2.5: unbounded PASS** with helper invariants (`fifo_kind.sby`, see "v2.5") |
| **P1** | F4_pcb (+ all) | `sd_in_stage #(PXW 16)` and `#(PXW 8)` vs a beat-level reference of contract §4.2 | `fv_in_stage.sv` / `in_stage.sby` | bounded (`abc bmc3`) |
| **P2** | F4_pcb | `sd_in_stage #(16)` ≡ two `sd_in_stage #(8)` byte lanes | `fv_in_stage_lanes.sv` / `in_stage.sby` | **unbounded** (`abc pdr`) |
| **N1** | nano | `sd_nano_peak` (NCH 14 / WH_MAX 511 as generated, and the NCH 12 / 1023 defaults) vs the contract-§3 reference | `fv_peak.sv` (`FV_NANO`) / `nano_peak.sby` | bounded (`abc bmc3`) |
| **N2** | nano | `sd_nano_conv` (3x3 / 1x1, CIN 1–2, COUT 1–2, fused 2x2 pool) vs a contract-§2 reference | `fv_nano_conv.sv` / `nano_conv.sby` | bounded (`abc bmc3`) |

**B320 — non-power-of-two grid width.** `fv_peak.sv` now derives its index widths from MAX_WG
(`IW = clog2(MAX_WG)`; identical to before for MAX_WG 4). Proof B only ran MAX_WG 4, where 2·MAX_WG is already
a power of two, so the v1.4 addressing bug of the 320-wide top (docs/bug_log.md S5-1: cell-memory depth
2·MAX_WG, the odd-row half `{1, col}` overflowed) was invisible to it. `peak_npow2` runs the packet-v2
configuration at MAX_WG 3 (3x2, 3x3 grids), 5 (5x2) and 6 (6x2), eager timing, plus a 3x2 run with free
valid/ready; the mutant `mut_md2x` re-introduces the S5-1 memory depth and fails (it is an equivalent mutant
for every power-of-two MAX_WG, i.e. for every other top).

**A2-320 — non-power-of-two pool line buffer.** `fv_pool_chain.sv` gained a MAX_W parameter; with MAX_W 6
the line buffer has 3 entries (2-bit address, last entry 2). Unbounded at W 6 for H 2 and H 4. Mutant
`mut_pool_lbd` (line buffer one entry short) fails.

**P1 — input stage against contract §4.2.** The source is completely free (TVALID, TUSER, TLAST, all PXW data
bits every clock, no hold assumption): every protocol error can happen at any position. Frame size 2..3 x 1..3
(anyconst). The reference keeps a queue of accepted beats and consumes it lazily, in order: a non-SOF beat
is discarded at once while no frame is open (one error per junk run unless dropping after an error) or during
zero fill; on every load of the DUT's pixel output register (observable at the ports: `m_valid` rises or stays
high after a handshake) it produces the expected pixel (IDLE: the first SOF beat opens the frame, junk ahead of
it is discarded; RUN: an SOF beat at the head is a protocol error — not consumed, zero fill —, otherwise the
next pixel, an EOL that does not match the last column is an error; FILL: 0). Asserted: pixel data / sof /
eol, frame-info push exactly with the frame's last pixel and with the reference dropped flag, FRAME / ERR /
DROP counters equal to the reference counts after 3 idle clocks, no TREADY in reset or in the first clock
after it, AXI hold on the pixel output, at most 3 beats buffered. Witnesses: a dropped 3x2 frame closes, a
second clean frame closes, an SOF inside an open frame, counters compared after 3 errors. The six system
mutants of the input stage (M5, M7, M8, M9, M18, M23 of `tb/verilator/mutate.sh`) and the PXW-specific
`mut_pxw_last` (TLAST taken from bit 8, i.e. the 8-bit slice layout) all fail. *No z3 replay*: yosys-smtbmc
/ z3 grew past 7 GB replaying 6-step counterexamples of this design, so `in_stage.sby` uses `aigsmt none`; FAIL /
REACH come from `abc bmc3` alone and no failing source line is reported.

**P2 — PCB lanes.** Three copies with identical control inputs: `sd_in_stage #(16)` on `{hi, lo}`, and
`sd_in_stage #(8)` on `lo` and on `hi`. Every input free, frame size free (all 11 bits). Proved in every
reachable state: all control and status outputs equal (TREADY, valid / sof / eol, frame-info push and
dropped flag, all four 32-bit counters, err_evt, in_busy) and `m_data16 == {hi.m_data, lo.m_data}`. This
transfers every result about the grey-scale input stage (P1 at PXW 8, the unit benches, the system
regressions) to the PCB configuration. `mut_pxw_last` fails here too.

**N1 — nano peak.** The harness of proof B with `define FV_NANO` instantiates `sd_nano_peak` (same ports and
record stream) and `FV_HOLD` adds the AXI source rule (the head cell is held until accepted: the serial argmax
reads the logits in place over 10 clocks). The w/h logits are 16 free bits, so the packet-v2 **511 clamp**
is checked on every value — before v2.3 nothing killed the `peak_wh511` mutant (reports/nano_mutation.md);
`mut_wh1023` now fails here, and the new cocotb test `peak_wh_clamp` (tb/cocotb/periph, config
`nano_peak_fmt`) kills it too. A 2x2 frame with eager timing ends at clock 100 (the `reach_e22` witness),
3x2 at ~150; depths 115 / 165. Back-pressure: `bmc_v2b22` (s_valid = 1, m_ready free; `FV_VALID1`); with
valid *and* ready free (`bmc_v2f22`) the solver gave no result within 90 min. All ten one-line mutants (the six
simulation mutants of `tb/verilator/mutate_nano.py` plus the offset swap / clamp, the w/h clamp and a
back-pressure mutant) fail. The back-pressure mutant `mut_no_bp` runs on the 3x2 grid with s_valid = 1: on a 2x2
grid it is unobservable (at most one detection per frame, and the end-of-frame state still waits for the slot).

**N2 — nano conv.** `fv_nano_conv.sv` stores the tagged frame and builds the reference with generate loops
only: conv(co, r, c) = bias + Σ w·x (zero pad), `y = clamp(((conv·M0) + 2^(s−1)) >> s, 0, 255)`, P×P max; weights
and q-parameters come from the same ROM files as the DUT (`formal/nano_conv_roms.py`: int4 weights incl. −8 / +7,
negative / positive bias, M0 > 1). Every output pixel of the tagged frame is compared (all channels), every
frame's sof / eol must follow the output raster, outputs never overtake input frames, AXI hold on the output.
Input bytes are narrowed to {0, 1, 2, 7, 64, 127, 128, 255} (the datapath is exact over the full uint8 range in the
unit tests, `tb/cocotb/conv/run_nano_conv.py`). Configurations: a = 3x3, CIN 1, COUT 2; b = 3x3, COUT 1 with the
fused 2x2 pool; c = 1x1, CIN 2, COUT 2. A frame is completely delivered by clock 119 (a, 2x2), 87 (b), 58 (c)
(`reach_*` witnesses). **Proven (bounded, whole frame): config b 2x2 (depth 110, 23 min) and config c 2x2
(depth 65).** Config a is much harder for the solver (two output channels, no pooling): `bmc_a22e` (depth 125),
the 3x2 / 4x2 frames and free timing gave no result within 90 min each and are listed as such
(reports/formal.md). All ten mutants (the nano system mutants for sd_nano_conv plus a CIN-specific one on the 1x1
path) fail; `mut_overwrite` runs on config b (no result on config a in 90 min), `mut_no_bottom_pad` needs ~75 min.

**v2.3 limitations.** B320, P1, N1, N2 are bounded (stated depths; one frame + footer at small sizes);
N2 uses narrowed input bytes and small fixed weights; P1 uses frames ≤ 3x3 (the RTL counters are 11 bit, and
nothing in the decoder depends on the contract's 16-pixel minimum); the 40-wide grid itself (MAX_WG 40) is not
run formally — B320 covers the same non-power-of-two addressing at MAX_WG 3 / 5 / 6, the 40-wide grid is covered
by the unit bench `v320_peak_fmt` (grids up to 64x40) and the 320x240 system regression. Conv engines with MAX_W 320 /
CIN 2 and the CSR are still verified by simulation only. Seven slow tasks produced no result within their time
limits (B320 free timing, P1 3x3 frames, N1 free timing, N2 config a and the longer N2 frames) and `sd_fifo`
DEPTH 32 was not reached at all; reports/formal.md lists them.

### v2.3 timing fix and the main proofs

`sd_conv3x3`, `sd_conv1x1`, `sd_maxpool2` and `sd_peak` now register their frame-size limits (W−1, H−1,
grid size) instead of deriving them combinationally from the CSR registers (STATUS.md v2.3). The harnesses
of A2 and B apply reset in the first clock, so the registers hold the anyconst sizes before the first
handshake; every main task was re-run on the changed RTL (reports/formal.md).

## v2.5 — closing the v2.3 gaps (FIFO DEPTH 32, slow variant tasks)

v2.3 left `sd_fifo` DEPTH 32 (the detection FIFO of F4_320 / F4_pcb) without any formal result and seven slow
variant tasks without a result within their limits. v2.5 adds three new jobs to `formal/run_formal.sh`
(descriptions `[v2.5 ...]`, part of `make formal-variants`) and re-runs the three slow bounded tasks that are not
nano-conv with a 3-h limit. RTL unchanged. Every solver run has a limit (sby `timeout` + outer `timeout`).

**Observing DUT internals.** Yosys 0.33 has no hierarchical references (§6). v2.5 harnesses declare undriven
`(* keep *) wire obs_*` and tie them to the flattened DUT signals in the .sby script after `flatten`
(`connect -set obs_x \dut.x`; `memory_map` first for memory words). No RTL copy, no extra ports. An undriven
observation wire would be a free value, which can only make an assertion fail, never pass; in addition each
harness has *link* assertions that recompute DUT outputs from the observations (FIFO: `level == cnt + m_valid`,
`m_data == sel_b ? bq : rq`). Yosys reports no undriven wire after the connect step.

### A1-inv — `sd_fifo` DEPTH 32 (job `fifo_kind`, generated by `formal/gen_fifo_kind.py`)

`fv_fifo.sv` gained an `FV_INV` block (appended after the A1 assertions, whose line numbers are unchanged) with
helper invariants over the DUT state: `cnt ≤ DEPTH−1`, `rptr, wptr < DEPTH−1`, `wptr = (rptr + cnt) mod (DEPTH−1)`,
`m_valid = 0 → cnt = 0`, the drain bound `level ≠ 0 → level + drain_run ≤ DEPTH`, and the position of the tagged
token (0 ahead: it is the output stage, `m_data = tag`; j ≥ 1 ahead: storage word `(rptr + j − 1) mod (DEPTH−1)`
holds it). The invariants are *asserted* (proven together with the unchanged A1 properties), not assumed, so
nothing is weakened; they make the property set inductive and PDR converges much faster: D16 104 s instead of
799 s. Results (all **unbounded**, `abc pdr`, every input free incl. reset):

* WIDTH 8: DEPTH 2..17, 24, 31 and **32: PASS** (D32: 37 min; D24 7 min, D31 20 min).
* WIDTH 1 for **every DEPTH 2..32: PASS** (D32: 1 min). Data-independence reduction: `sd_fifo` only moves data
  (`mem`, `rq`, `bq` are written from `s_data` / `mem` and never inspected; control does not read data), so each
  data bit is an identical lane with shared control, and the tagged-token property for a 1-bit lane (the solver
  picks the tagged bit and every other bit freely) implies it for every width. The WIDTH-8 runs at D2..17, 24,
  31, 32 confirm the reduction where they were affordable.
* The A1 mutants (`bypass`, `noready` at D32, `rptr` at D4 — D5 has 4 storage words, where the missing wrap is
  an equivalent mutant) FAIL under the invariant harness too.
* Depth enters the RTL only through `MD = DEPTH−1` (pointer wrap value) and the pointer / count widths
  (`$clog2`); DEPTH 2..32 covers every pointer width 1..5 bit, power-of-two and non-power-of-two wrap values.
* Engine notes: k-induction with `smtbmc z3` was tried first (the invariants are 1-inductive by hand), but z3
  did not finish even step 0 of the DEPTH-4 model once the observation wires were connected (> 20 min), and the
  z3 replay of ABC traces hangs the same way. `fifo_kind.sby` therefore uses `abc pdr` (proofs) / `abc bmc3`
  (mutants) with `aigsmt none` (as `in_stage.sby`): status from ABC, no source line for the mutants.
* The v2.3 attempt without invariants (`fifo.sby bmc_d32`, pdr / bmc 40 min) stays out of the suite.

### N2 decomposed — `sd_nano_conv` (jobs `requant`, `nano_conv_split`)

The v2.3 whole-frame proof compares the DUT's requant (a 16×16 split multiplier fed by the q-ROM register)
with the reference's direct product. Proving that two different multiplier structures are equal is what SAT
solvers handle worst, and the COUT-2 / larger-frame tasks gave no result. v2.5 cuts the engine at the requant
lane and proves three parts:

| part | harness | statement | kind |
|---|---|---|---|
| **N2-rq** | `fv_requant.sv` / `requant.sby` | the requant lane (`sd_conv_requant`, LAT 5) equals `clamp((acc·M0 + 2^(s−1)) >>> s)` of contract §2 for **every** acc (ACCW-bit) and **every** M0 (uint16) | **unbounded** (k-induction, smtbmc z3; the lane is feed-forward) |
| **N2-acc** | `fv_nano_conv_split.sv` (`FV_ACC`) / `nano_conv_split.sby` | every accumulator event of the tagged frame (`dut.a_v`: the complete acc + bias of channel `a_co`, the value the lane reads in that clock) equals the contract sum for (co, r, c); M0 / shift of channel co at the lane inputs; events of every frame in channel / raster order; never before the inputs they need were accepted; ≤ 3 frames in flight. The lane output `dut.y` is a cut point, so no multiplier is in the model | bounded (`abc bmc3`) |
| **N2-out** | same (`FV_OUT`) | with `dut.y` a **free byte every clock** (cut point): the lane's output events are the accumulator events delayed by exactly 5 clocks (same channel / pixel-last flag); every output pixel equals the P×P maximum of the y bytes of its block, in raster order of the events of the same frame, and comes only after the block's last event; sof / eol follow the output raster; AXI rule; output frames never overtake input frames | bounded (`abc bmc3`) |

N2-acc + N2-rq + N2-out together give the v2.3 N2 statement (output = maxpool(requant(acc + bias)), same
configurations, frame sizes, timing modes and depths). Results:

* **N2-rq**: configs a / b (ACCW 17, shift 4) **PASS** (2 min) and c (ACCW 17, shift 3) **PASS** (2 min), every
  acc and every M0; mutant `mut_round` (rounding constant dropped) FAILS. The real nano layers (shifts 15–20, M0
  restricted to the values of each layer's q-ROM) did **not** finish in 40 min (z3; `abc pdr` on L4 also
  stopped at frame 4 in 45 min) — not in the suite.
* **Head saturation.** Yosys 0.33 evaluated the old negated cast as +32768. A zero
  accumulator could therefore produce 0x8000 in the synthesized head. The shared
  production lane now uses the explicit sign extension of 16'h8000. `prove_l4` must
  pass, while `mut_min` deliberately restores the wrong sign and must fail. The
  separate clamp proof in `make test-requant` cuts at R4 and checks R5 for every
  input at both widths. [Current verification scope](../PUBLIC_STATUS.md).
* **N2-out**: a22e PASS (19 s), a32e PASS (10 min), b42e PASS (8 min), a22f (free valid/ready, depth 160):
  see reports/formal.md. Witnesses `reach_out_*` (first whole output frame) at clock 119 / 119 / 176 / 169.
* **N2-acc**: **a22e PASS** (depth 125, 75 min; witness `reach_acc_a22e`: last accumulator event of the tagged
  frame at clock 113). a32e / b42e did not finish in 90 min (frames 77 / 125 of 230 / 200; whole-frame witnesses
  at ~176 / ~169 clocks, so not a whole frame), a22f was not run (out of CPU budget). A variant that compares only
  one symbolic (anyconst) accumulator event (`FV_SYM`, task `sacc_b42e`) was not faster (frame 130 in 90 min, against 125 for the full check) —
  not in the suite.
* Mutants: the ten v2.3 `sd_nano_conv` mutants all FAIL against the part that observes them (seven on N2-acc,
  three on N2-out); `mut_no_bottom_pad` now takes 10 min (v2.3: 75 min).

So **`nano_conv bmc_a22e` (cfg a, 2×2, eager) is closed** (N2-acc a22e + N2-out a22e + N2-rq a): the whole v2.3
statement holds up to depth 125, i.e. a whole frame (witness at clock 119). For a32e / b42e the output side and
requant are proven over the full depth, the accumulator side only to the frames above; a22f has the output side
bounded as reported.

### The other slow tasks (B320 free timing, P1 3×3, N1 free timing)

The tasks are unchanged; v2.5 only gives them a 3-h solver limit (sby tag `long`, outer limit 11,400 s in
`run_formal.sh`). The bmc depths reached (`abc bmc3 -v` frame lines, `engine_0/logfile.txt`) are reported as the
bound actually proven when a run ends at its limit: reports/formal.md.

### Files (v2.5)

| file | |
|---|---|
| `formal/fv_fifo.sv` (`FV_INV`), `formal/gen_fifo_kind.py` → `formal/fifo_kind.sby` | A1-inv |
| `formal/fv_requant.sv`, `formal/requant.sby` | N2-rq, finding F-1 |
| `formal/fv_nano_conv_split.sv`, `formal/nano_conv_split.sby` | N2-acc, N2-out |
| `formal/run_formal.sh` | new tasks, mutant `sd_conv_requant_round`, the wrong-sign mutant, `long` limits |
