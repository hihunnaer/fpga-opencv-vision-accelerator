# G5 formal verification: findings

Scope: `formal/` (SymbiYosys, Yosys 0.33, engines `abc pdr` and `abc bmc3`), run by
`formal/run_formal.sh` / `make formal`. The results table is written to
`build/reports/formal_summary.md`. The proofs were last run on the RTL of commit `db206f3`. That
revision has the re-pipelined `haar_engine` (p1 pa pb pc p2 p3 q3 p4 pl p5 p6) and the
registered dispatch and squash path in `haar_wq`.

## Result

**No RTL bug found.** All three G5 properties are proved unbounded on the unmodified RTL.
Every sanity mutant fails as expected, and every cover point is reached.

| property | DUT / config | proof | engine |
|---|---|---|---|
| P1 engine ROM / stage index safety | `haar_engine`, NCOPY=2 and NCOPY=1, NSTUMPS=2913, TW=6 | unbounded (PDR inductive invariant) | abc pdr |
| P2 output AXI4-Stream + reset | `haar_wq`, NENG=2, QD=8 | unbounded | abc pdr |
| P3 queue conservation / order / kill safety | `haar_wq`, NENG=2, QD=8 | unbounded | abc pdr |

See `build/reports/formal_summary.md` for depths, invariant sizes and run times.

## How the harnesses reach internal signals

Yosys 0.33 parses `bind` but silently drops it, and it does not support hierarchical references.
Each `.sby` therefore runs `chparam` and `proc` on the RTL module, then `expose`s the internal
wires it needs (`st_iss`, `p*_st`, `kf`, `pp/rp/dp/rt`, `t_go`, …) as extra output ports. The
harness then instantiates the module and connects those ports by name. No file in `rtl/` is
changed.

`haar_wq` is read with `-D SYNTHESIS` because Yosys cannot parse the simulation-only
`$error(...)` block. Two of its three checks are covered formally here: "push into a full
queue" is the producer assumption, and "dispatch of a skipped entry" is assertion 3d. The third,
"dispatch before band rows are written", depends on `g_done`. The harness leaves `g_done` free,
so that is a producer/band contract this harness does not check.

## Property details and justification

### P1: `haar_engine` index safety (`engine_idx_harness.sv`)

Environment:
- `max_stages` is between 1 and 25 and stays constant while the engine is busy.
- `start`, `kill`, `band_stall`, `rom_gnt` and `b_data` are free.
- `rom_rvalid` is generated as the registered grant: `rom_rvalid == $past(rom_req && rom_gnt)`, reset to 0.
- `rom_rdata` is completely free.

Proved:
- `rom_req -> rom_addr < 2913`, and `kf <= 2913`.
- `issue -> st_iss < max_stages <= 25`.
- For each of the 11 pipeline stages, `X_v -> X_st < max_stages`. This covers `p6_st`, which indexes `haar_stage_thr`.
- `rep_done_v && !rep_pass -> rep_exit < 25`. This is what makes `exit_cnt[sr_exit]` in `haar_wq` safe.
- Supporting invariants: the prefetch FIFO never overflows (`fcnt <= 2`, `fcnt + inflight <= 2`), `ju < nunits`, and no valid pipeline stage exists unless the engine is busy.

Why the result holds for the real ROM: `rom_rdata` is unconstrained, so the proof covers every
ROM content. The stage counter is bounded by `stop_iss` (set when the last stump of stage
`max_stages-1` issues), not by where the `last` flags sit. So no ROM stand-in or reduced stage
table is needed, and NSTUMPS keeps its real value. For reference, the real ROM has 2913 words and
25 `last` flags; the first are at 8, 24 and 51, and the last is at 2912.

### P2: output stream (`wq_axis_harness.sv`)

Every input is free; the only assumption is reset in the first cycle.

Proved:
- Stalled beats are held stable: if `out_v && !out_ready` and `!rst`, then on the next cycle `out_v` is still high and `out_data`, `out_last` and `out_user` are unchanged.
- One cycle after `rst`: no `out_v`, an empty queue, no start, no kill, no `frame_done`, and all statistics are 0.
- `out_last == out_data[31]` (TLAST is set only on trailer records).
- Output FIFO occupancy is at most 16.

### P3: queue conservation (`wq_cons_harness.sv`)

The harness keeps a shadow model per slot (valid, dispatched, resolved, skip, done, pass). It
also models abstract engines: each holds a tag, and its reports always carry that tag. Reports
come only from busy engines, s0 arrives before or together with done, and a stage-0 reject ends
the window. The pending registered start is modelled too. The producer obeys
`push_v -> count < QD-1`.

Proved:
- `count <= QD-1`, and `count` equals pushes minus retires.
- Pointer order holds: `rt <= rp <= pp` and `rt <= dp <= pp`, modulo 2^(TW+1).
- The live slots are exactly `[rt, pp)`, so each entry retires exactly once.
- Each entry resolves once, in order, and only while it is live.
- No entry is dispatched twice. A skipped entry is never dispatched, and every dropped entry really is skipped.
- `eng_start` goes only to an idle engine, carries the previous cycle's dispatch tag, and is suppressed exactly when that entry is being resolved as skipped (squash).
- A kill goes only to the engine that holds the entry being resolved as skipped.
- A dispatched, unfinished entry that resolves as skipped is either killed or has its pending start squashed.
- A busy engine always holds a live, dispatched, unfinished, non-skipped entry, and no two engines hold the same entry.
- Retired entries are resolved and finished, and skipped entries are never emitted.

## Harness corrections made during bring-up (not RTL issues)

1. **Stale flags in dead slots.** My first harness asserted that slots outside `[dp, pp)` have
   no dispatch flag. That is false for retired (dead) slots, which keep their old flags until
   the next push. I restricted the assertion to live slots.
2. **Squash path.** After the integrator registered the dispatch (`st_v`), assertion 3g
   ("skip after dispatch implies a kill") failed at frame 5. The skipped entry's start was
   still pending, and the RTL correctly squashes it (`squash`) instead of killing an engine.
   The harness now models the pending start, checks the squash behaviour exactly, and covers
   it (`wq_cons_reach_9`). The RTL is correct.

## Observations for the integrator (outside the proved safety scope)

- **Unreachable term in `d_drop`.** In `haar_wq`,
  `d_drop = d_has && ((e_res[di] && e_skip[di]) || (rp == dp && res_now && skip_now))`.
  The first term can never fire, and assertion 3i proves this unbounded. An entry can be
  resolved as skipped only after its predecessor has been evaluated, which requires the
  predecessor to be dispatched, so `dp` has already reached the entry. Every skip of a not yet
  dispatched entry is therefore taken by the same-cycle term (covered by `wq_cons_reach_3`). The
  matching cover, `wq_cons_reach_2`, is expected to stay unreachable. This is harmless defensive
  logic, not a bug. It could be removed to save a little timing on the dispatch path, but keeping
  it costs nothing functionally.

- **Liveness is not proved.**
  - The engine completes a window only if the ROM holds at least `max_stages` `last` flags
    within NSTUMPS words. The real ROM does: 25 flags, the last at 2912. With a malformed ROM,
    the engine would stay busy forever, with `kf == NSTUMPS` and an empty FIFO.
  - In `haar_wq`, an entry with `adj=1` waits for `e_s0k` or `e_skip` of the previous slot. If
    the producer ever set `push_adj` on the first entry after reset, that entry would wait
    forever on slot QD-1, whose flags are cleared by reset. The same happens if `adj=1` links
    to an unrelated entry, for example the first window of a new frame or row. Safety is
    unaffected, but correctness of the adjacency flag is a producer contract that is not
    checked here.
- The resolve step reads slot `rp-1`. The read is safe only because at most QD-1 entries are
  in use: slot `rt-1` is never overwritten while `rt == rp`. Proved under the credit
  assumption `push_v -> count < QD-1`, which `haar_producer` must keep, including the
  `reserved` in-flight pushes of the rsqrt pipeline.

## Tooling notes

- `smtbmc` with the installed z3 4.8.12 does not finish loading these models. It hangs while
  defining the transition relation, before any `check-sat`, even with `-stbv`, `-stdt`,
  flattening or AIG mapping, and even at depth 2. For that reason:
  - cover points are checked as `reach_<k>` tasks, where `-D REACH=k` turns cover k into
    `assert(!cond)` and an `abc bmc3` counterexample is the witness;
  - sanity mutants also use `abc bmc3`;
  - `aigsmt none` is set, and `run_formal.sh` replays counterexamples with `yosys sim`, writing
    `build/formal/<task>/engine_0/trace.vcd`.
- sby resolves `[files]` relative to its working directory, so `run_formal.sh` runs it from
  `formal/` with `-d ../build/formal/<task>`.
