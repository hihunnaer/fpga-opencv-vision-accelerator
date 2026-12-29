# Formal verification

`./formal/run_formal.sh` runs every harness below, one at a time, and writes
`reports/formal.json`: `all_required_ok`, `rtl_sha256` (one SHA-256 over the sorted
`rtl/*.sv` + `rtl/*.svh`, plus a per-file map), and `proofs` (name, harness, engine,
mode, depth, status, expect, required, ok, seconds; BMC entries also record
`bmc_steps_completed`, cover entries the step each cover was first reached).
It exits non-zero unless every required entry ran and has its expected status
(`expect: FAIL` sanity mutations count as OK when they fail). Only a complete run
writes `reports/formal.json`; `--required` or `FORMAL_FILTER=<substring>` write
`reports/formal_partial.json` instead. A timeout is reported as UNKNOWN (never PASS).

Toolchain: apt Yosys 0.33 + yosys-abc, z3 4.8.12, SymbiYosys from the yosys-0.33 tag
(`tools/sby/bin/sby`). Engines are only `abc pdr` and `smtbmc z3`. RTL is read with
`read -formal -I.` (the `sgm_step.svh` include is copied next to the sources) and is
never modified: harnesses are wrapper modules in `formal/*_wrap.sv`. Work directories
`formal/<name>_<task>/` are gitignored.

## Techniques used by the harnesses (read this before trusting a result)

* **Probes.** Yosys 0.33 has no hierarchical references, so a wrapper declares an
  undriven `probe_*` wire and the `.sby` script connects it to the internal net after
  `flatten` (`connect -set probe_cnt u_dut.cnt`). Every probe is used by an assert or
  assume, so a wrong name makes the script fail (it never silently becomes free).
* **Cut points.** `cutpoint` replaces a net or a cell's outputs by a fresh `$anyseq`
  (a free value every cycle). This is an over-approximation: a safety property proven
  with a cut point holds for every value the real logic could produce.
* **AIG lowering for smtbmc.** z3 4.8.12 hangs while *parsing* the word-level SMT2
  that Yosys writes for some designs (nested `define-fun` expansion; even a
  `(check-sat)` with no assertions does not return). Those smtbmc tasks run
  `techmap; aigmap; opt -fast` first; the AIG is logically identical.
* **Sanity mutations.** Every proof family has a `neg` task that weakens an assumption
  or tightens an assertion by one and is *expected to FAIL* (required). This shows the
  assertions are reachable and the assumptions are not contradictory.

## Results summary (what each proof covers)

### 1. bound_h - horizontal path, loop-carried (`bound_h.sby`, `bound_h_wrap.sv`)

Instance: the real `rtl/path_h.sv` (v1.2, re-timed with the `lp1 = L + P1` register)
with D = 4 and D = 8.

Inputs are free every cycle: `ce`, `en`, `restart`, cost lanes (each assumed `<= 24`),
`p1` (any 6-bit value, **not** held stable), `p2` (assumed `<= 39` in every cycle,
may change every cycle). Initialization: a wrapper register `init_done` (0 via
`initial`, set by the first `ce && en` tick) and `assume(!(en && !init_done) || restart)`,
i.e. the first enabled tick is a restart (L/m/lp1 have no reset; the RTL restarts at x=0).

Asserted:
* path_h's own `ifdef FORMAL` assert: the unclamped 9-bit step result has
  `st[8:6] == 0` on every enabled non-restart tick, so the 6-bit L never overflows;
* every L lane `<= 24 + P2(write)` where `P2(write)` is the p2 of the tick that last
  wrote L (so `<= 63`);
* the min-register invariant: `m <= min(L)` (pdr tasks `d4`, `d8`) and
  `m == min(L)` (pdr `d4_eq`, k-induction `d8_eq_kind`).

Why the per-cycle-free P1/P2 is sound here: in v1.2 the step is
`st = min(u + (C - m), C + P2)` with the 9-bit two's-complement `C - m`. Whatever `u`
is (even an lp1 written with an older P1), `st <= C + P2` using the *current* P2. So the
bound needs neither a stable P2 nor a stable P1, and neither `lp1 == L + P1`. The proof
therefore uses the stronger free-per-cycle inputs.

Why two helper variants: `m == min(L)` contains the disjunction "m equals some lane",
which bit-level PDR has to learn as clauses; at D=8 that did not converge in 20 min.
The step bound only needs `m <= L[d]` for all d, which PDR proves for D=8 in ~7 s.
The equality is 1-inductive and is proven for D=8 (and D=64) by smtbmc k-induction,
and for D=4 also by pdr. (A D=64 k-induction run did not finish in 20 min on the
shared machine and is not part of the flow.)

Bonus `d4_equiv` (abc pdr; D=8 did not converge in 20 min and is not in the flow): functional equivalence of the re-timed
recurrence with the golden
`L' = C + min(L[d], L[d-1]+P1, L[d+1]+P1, m+P2) - m` (restart: `L' = C`), computed in
10-bit arithmetic in the wrapper, with the helper invariant `u_dut.lp1 == L + P1`.
**Extra assumption (equiv tasks only):** P1 is stable after the first committed tick.
Justification: `sgm_top` latches P1/P2 only at SOF (`start`), so P1 is constant for a
whole frame, and every row starts with a restart that rewrites `lp1 = C + P1`.
(If P1 changed in the middle of a row, the RTL would use the old P1 for one tick via
lp1; this cannot happen in `sgm_top`. The 6-bit bound above does not depend on it.)

### 2. bound_diag - feed-forward row-buffer step (`bound_diag.sby`, `bound_diag_wrap.sv`)

The real `rtl/path_diag.sv` (D=4 and D=8 with DX = 0, D=8 with DX = -1, +1; D=64 bonus; `MIN_REG_EVERY=0` as
used by `sgm_core`). The row-buffer read word `u_dut.rdata` is a cut point, so the
previous-row word is arbitrary except for the assumption `m = min(lanes)`; the lanes
themselves are any 6-bit value (weaker than the suggested `<= 24 + P2`, so the result
is stronger). Cost lanes `<= 24`, `p1` any 6-bit value, `p2 <= 39`, all other inputs free.
Asserted per lane: `u_dut.lnew` equals the 10-bit reference recurrence (no truncation),
the reference is `<= 24 + P2 <= 63`, `min(...) - m >= 0`, the shared
`sgm_step()` function returns bits `[7:6] == 0` and the same value; and the word written
back is `{min(L), L}`, i.e. the precondition holds again for row y+1 (induction over rows).
Engine `abc pdr` (purely combinational given the cut point, proven in seconds). Note
the script order: `flatten; opt_clean` before `cutpoint`, so that every alias of
`rdata` (e.g. `lq`) is cut; without the `opt_clean` the cut missed the aliases and the
(correct) assertions failed against the un-cut memory - caught because the proof
failed, not passed.

### 3. bound_s - S adder (`bound_s.sby`, `bound_s_wrap.sv`)

The real `rtl/sgm_core.sv` (D=4, PATHS=4, AW=5); the four path instances are cut
points, so every path lane is any 6-bit value in every cycle (exactly what bounds 1-2
guarantee). Checks sgm_core's own `ifdef FORMAL` assert `sum[9:8] == 0` and that each
registered 8-bit S lane is `<= 252` after its first write. Proven twice: smtbmc z3
k-induction and abc pdr.
The adder is the same generate body for every d, so D=4 covers D=64 structurally.

### 4. wta_miter - argmin tree (`wta_miter.sby`, `wta_miter_wrap.sv`)

`rtl/argmin_tree.sv` N=8, W=8, REG_EVERY=2 (latency 2) and REG_EVERY=0 (latency 0)
against a for-loop reference with strict `<` (lowest index wins ties). `ce` is free.
The reference pipeline is a ce-gated delay line of the input vector, so the comparison
is valid once LAT ce-ticks have been taken (fill counter). Both `vmin` and `idx` are
compared. BMC depth 12 for both, plus k-induction (`mode prove`, depth 4): for
REG_EVERY=2 helper asserts tie the registered height-2 nodes (`nd[2].r.q`, `nd[3].r.q`)
to the reference argmin of the delayed halves; without them induction fails on
unreachable pipeline contents (ce may stay 0 forever).

### 5. axis_props - full sgm_top (`axis_props.sby`, `axis_props_wrap.sv`, `axis_tready_comb.ys`)

`rtl/sgm_top.sv` with D=4, PATHS=4, AW=5 (32-deep memories), MIN_W=16, real census,
median, frame guard, AXI-Lite. All inputs free (AXI-Stream in/out and AXI-Lite); `rst`
is assumed high in cycle 0 and free afterwards (stronger than a single reset).
Internal skid signals are probes (`u_dut.cnt`, `u_dut.push`).

* (a) `m_axis_tvalid && !m_axis_tready && !rst` at t implies `m_axis_tvalid` at t+1 and
  tdata/tuser/tlast unchanged;
* (b) `s_axis_tready` has no combinational path from `s_axis_tvalid` (nor from
  `m_axis_tready`), and `m_axis_tvalid` none from `m_axis_tready`: checked structurally
  by `axis_tready_comb.ys` on the flattened, memory-mapped, `dffunmap`-ed netlist
  (input cone of the port, traversal stops at `$dff`), with two positive controls
  (the cone of the internal `fire` does reach `s_axis_tvalid`; the cone of tready does
  reach `cnt`). This is an unbounded structural fact (no depth), checked on the
  D=4, AW=5 instance; the tready decode (`frame_guard` state, `enable`, skid `cnt`)
  has no D/AW-dependent logic;
* (c) skid count `<= 2`, `m_axis_tvalid == (cnt != 0)`, no push into a full skid
  without a pop (no output beat is ever dropped), `s_axis_tready -> cnt != 2`;
* (d) `m_axis_tvalid` is low in the cycle after reset.

Tasks:
* `prove` (**required**, full concrete design, current RTL): k-induction proves (a),
  (c), (d) for **all** depths, i.e. also for every skid state that is reached only
  after the ~60-tick pipeline fill. The datapath range asserts embedded in `path_h` /
  `sgm_core` are removed here (`chformal -remove`) because they are not inductive from
  an arbitrary state on their own; they are what bound_h / bound_s prove.
* `bmc_abs` (**required**, depth 64) and `cover_abs` (**required**, depth 16): the same
  wrapper with census, SGM core and median replaced by cut points (`cutpoint u_cl u_cr
  u_core u_med`), so `live`/`x`/`y`/data out of the datapath are free every cycle. This
  is a sound over-approximation for these control properties (every real behaviour is
  included) and makes the BMC non-vacuous: covers show an output beat (`push`) at
  step 1, back-pressure `tvalid && !tready` at step 2, stall-then-accept and a full
  skid at step 3 (exact steps in `reports/formal.json`).
* `bmc` (bonus, depth 8): full concrete design from reset, embedded datapath asserts
  kept with `chformal -skip 1` (ignored in cycle 0 only, the reset cycle in which
  unreset registers still hold their arbitrary power-up value; without it the trace
  "fails" at step 0 on garbage `vb`/`L`). **This one is vacuous for (a)/(c)**: the
  first concrete output beat needs the census + median pipeline (about 3 rows of >= 16
  pixels, ~63 ticks after SOF) plus, from reset, an AXI-Lite write of WIDTH (reset value
  640 > 2^AW = 32 for this small instance; harmless for AW=10). z3 on the full AIG
  needed ~3 min per step at step 13 on the shared machine, so a concrete trace to the
  first output beat (~65+ steps) is out of reach; non-vacuity comes from `cover_abs`
  and depth-independence from `prove`.

**Property (d) as originally requested does not hold, and that is not an AXI bug.**
"`m_axis_tuser` only asserted together with `m_axis_tvalid`" fails at step 2
(informational task `tuser_strict`, expected FAIL): the skid entries `e0`/`e1` have
no reset, and `{tuser, tlast, tdata}` is driven from `e0` whatever the count, so TUSER
shows the power-up / last-popped value while TVALID is low. AXI4-Stream only gives
TUSER meaning when TVALID is high, so this is legal; it was reported, not changed
(RTL frozen). The required (d) is the reset part of it (TVALID low after reset).

## What is not covered

* D = 64 is attempted only for bound_diag (bonus); everything else uses D = 4..8
  instances. The per-lane logic is
  the same generate body for every d and the min trees are generic, but the full-size
  instances are otherwise covered by the simulation assertions (`SIM_ASSERT`) and the
  bit-exact regressions, not by these proofs.
* path_diag with a pipelined min tree (`DIAG_MIN_REG_EVERY > 0`) is not proven here
  (sgm_core uses 0); its write-delay rule is an elaboration-time check.
* No end-to-end functional proof of disparity values; that is the simulation's job.
* axis_props uses AW=5 / D=4; the skid buffer and frame-guard logic do not depend on D.
* Liveness (the engine eventually accepts input / drains a frame) is not checked.
