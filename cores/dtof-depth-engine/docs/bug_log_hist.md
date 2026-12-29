# Bug log: hist_unit and its verification

Defects found while developing `rtl/hist_unit.sv`, `tb/cocotb/hist/` and `formal/hist_*`. Each
entry names the check that caught it. No functional RTL bug was found: the RTL passed the first
cocotb run once the testbench itself worked (entries 2 to 4). The mutation checks at the end are
the evidence that the tests and the proof would have caught the classic RMW-forwarding bugs.

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| 1 | rtl/hist_unit.sv, scan FIFO | The 3-entry scan FIFO was written as a flat vector with a variable part-select, `fq[wp*FW +: FW]`. Yosys built real multipliers and barrel shifters from `wp*FW`. ECP5 used 2 MULT18X18D, 1673 LUT4 and 249 L6MUX21. iCE40 used 782 LUT4. | `synth_ecp5` / `synth_ice40` `stat` (the synthesis check this block must report). | Three explicit slot registers and a 3:1 head mux. Now ECP5 has 492 LUT4 and 0 MULT; iCE40 has 475 LUT4. |
| 2 | tb/cocotb/hist/hist_harness.py | After the main loop, the drain phase wrote `in_valid` while still in the `ReadOnly` phase. A second `go()` in the same test also wrote `rst` in `ReadOnly`. | First cocotb run: all 18 tests raised `RuntimeError: Attempting settings a value during the ReadOnly phase`. | Each phase now starts with `await RisingEdge` before writing, and sampling stays in `ReadOnly`. |
| 3 | tb/cocotb/hist/run_hist.py | The per-config `test_filter` used `^test_x`. cocotb matches against the full name `test_hist.test_x`, so three of the four parameter sets ran **zero tests** while the summary still said "18 passed, 0 failed". | Reading `sim.log` ("No tests left after filtering"). | Regex `\.test_x(/|$)`. The runner now marks a config with no passing test as a failure, so this cannot pass silently again. |
| 4 | tb/cocotb/hist/test_hist.py | The 65k-saturation test used `cfg=0xABC` on a `CFG_W=8` build. | `ValueError` from cocotb on the write. | `cfg=0xAB`. |
| 5 | formal flow (z3 4.8.12) | With SBY's default smt2 encoding (uninterpreted-function transition relation), z3 stalled on even the trivial step-0 query of this model. It ran for more than 8 minutes. A single trivial assertion was enough to trigger it. | Bisection of the formal harness, then of the smt2 file. z3 hangs on `(check-sat)` as soon as the transition `define-fun` is present. | `smtbmc --unroll z3`, which needs seconds. The engine is still `smtbmc z3`, with SBY's `--unroll` option. |
| 6 | formal/hist_unit_fv.svh | The first harness used clocked immediate assertions. Yosys 0.33 checks those through an extra flop, so each assertion constrains *last* cycle's state. The invariant set was therefore not a state invariant. k-induction needed k=6, and PDR could not use the invariants. | k-induction depth sweep (k=1 and 2 failed, k=6 passed). | All checks are combinational immediate assertions on the current state. The set is now **1-inductive** (SBY `kind` passes at depth 2). |
| 7 | formal/hist_unit_fv.svh | Four strengthening invariants were missing. The induction CTIs showed: FIFO pointers `rp`/`wp` = 3 (an unused encoding), queued L values outside 4..LOG2B_P, the shadow `f_cur` non-zero during the init sweep, and `pc_acc` non-zero while `pend`. | smtbmc k-induction counterexamples (VCD inspected per CTI). | The invariants were added. They are proven along with the properties. |
| 8 | formal, abc pdr | abc pdr never closed, neither on the bare property nor on the 1-inductive strengthened set. Several variants were tried: one combined output (pdr proves outputs separately), a state-only property (no inputs in the bad-state function), a plain register instead of `$anyconst`, and CNT_W=2. Each one blew up after the post-reset sweep, around frames 17–34 within 600–900 s. On the same AIG, abc `ind -F 2` succeeds, and the pre-ABC netlist is 1-inductive under smtbmc. | SBY `prove` task timing out (reported as UNKNOWN). | Not fixed. The unbounded proof is carried by `smtbmc z3` k-induction, and the pdr result is reported as UNKNOWN with the frame count reached. Root cause unknown. |
| 9 | formal/run_hist_formal.py | The first `make formal_hist` failed every task in 0 s with `ModuleNotFoundError: click`. The Makefile puts `.venv/bin` first on PATH, and `sby` is a `#!/usr/bin/env python3` script that needs the system Python. | `make formal_hist` exiting non-zero (5 ERROR). | The runner strips the venv from PATH for the SBY subprocess. On a timeout it also kills the whole process tree, because a timed-out pdr had left an orphan `yosys-abc` running. |
| 10 | formal harness / rtl/hist_unit.sv interface contract | The formal setting (LOG2B_P=4) forced L = LOG2B_P, so partial scans (L < LOG2B_P), L changes between pixels and the clearing of bins outside the scan range were never checked. A new harness mode (FV_LFREE, LOG2B_P=5, `in_l` free, L in {4,5}) found that hist_unit relies on two input contracts: L must be constant within a pixel, and an accepted photon's bin must be < 1<<L. A photon in a bin >= 1<<L is never scanned and never cleared: it stays in the bank and turns up in a later pixel with a larger L. With the bin contract removed (`-DFV_NO_BINC`) abc bmc3 gives a counterexample at step 54 (the bank-content invariant for the tracked bin fails: a non-zero stale count in the bank that becomes active). Not reachable from dtof_top, which bins as `tdc >> (10-L)` (bin < 1<<L by construction) and changes L only on a SOF first beat. | Review finding (partial scans not covered) → new `*_l5` tasks. | No RTL change. The two contracts are explicit assumptions of the `*_l5` tasks (formal/hist_unit_fv.svh header). New invariants: the tracked bin's shadow count is 0 in every pixel whose L puts it outside the scan range. `kind_l5` (k-induction) proves P1–P4 for free L; `bmc_l5` (abc bmc3, depth 120) and `cover_l5` back it up. The deep cover (an upper-bin count in an L=5 scan after a partial scan) was reached at step 70 in a one-off run (`cover_l5_deep`, 19.6 min under load), so it is not in the default list. |
| 11 | tb/cocotb/hist/mutants.sh | A run that printed no `hist_unit cocotb:` summary line (compile failure, runner crash) fell into the default branch of the `case` and was counted as **killed**. A broken sed or build would have reported a clean mutation score. | Independent review. | An empty or unrecognised summary line is reported as `ERROR` and fails the script. |
| 12 | formal/run_hist_formal.py | The pass rule accepted a pdr TIMEOUT and needed only one of `kind` / `prove` to PASS; `kind_pc` and `cover` were not required. The pdr task, which never converges (entry 8), burned 600 s per run. | Independent review. | Required tasks: kind, kind_pc, bmc, cover and the three `*_l5` tasks; every task that runs must PASS. pdr is off by default and recorded under `not_run` in formal.json. Each block of formal.json carries `generated_unix` and `required_ok`. |

## Mutation checks

**cocotb** (`make mutants_hist` → `tb/cocotb/hist/mutants.sh`, configuration LOG2B_P=6, CNT_W=4):
8/8 mutants killed.

| Mutant | Effect | Failing tests |
|---|---|---|
| no_h1_forward | W1 forwarding disabled | 11/11 |
| no_h2_forward | W2 forwarding disabled | 9/10 |
| oldest_wins | W2 has priority over W1 | 9/10 |
| no_bank_in_compare | bank id dropped from forwarding compare (H4) | 4/10 |
| no_h5_drain | scan starts while S1/S2 still hold photons of the bank | 6/10 |
| no_h7_swap_wait | swap without waiting for scan+clear | 9/10 |
| no_clear | bank 0 never cleared | 11/11 |
| no_saturation | counter wraps | 11/11 |

**formal** (the same RTL mutants, plus no_clear): every mutant breaks the k-induction proof. SBY
`kind` returns UNKNOWN, because induction fails at step 1. BMC (`smtbmc --unroll z3`, depth 30)
finds a real counterexample from reset for 6 of the 7 mutants:

| Mutant | BMC counterexample step |
|---|---|
| no_drain | 19 |
| no_h7 | 19 |
| no_h1 | 20 |
| no_bank_cmp | 20 |
| no_h2 | 21 |
| no_clear | 22 |
| no_sat | none at depth 30 |

`no_sat` needs 15 hits on one bin after the 16-cycle init sweep, which is out of reach of a depth-30
BMC. It is still killed by the induction check and by cocotb.
