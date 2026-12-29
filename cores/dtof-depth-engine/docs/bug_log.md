# Bug log (merged)

This file merges `docs/bug_log_top.md` (dtof_top, peak_unit, frac_div, axil_regs, dtof_fifo,
pnr_wrapper and the top-level testbenches) and `docs/bug_log_hist.md` (hist_unit, its cocotb suite
and its formal harness). Those two files stay in place and remain the primary records; this file
renumbers their entries into one sequence (B01–B18, plus B19–B25 from an independent review) and adds a short section of process lessons.
Nothing here is new evidence: every number is taken from the two source logs or from `reports/`.

Summary of what the log shows:

* No functional RTL bug reached a first simulation. The three RTL width/sign defects (B01–B03) were
  found by code review before the first run; the top-level mutation run confirms that the regression
  would have caught the observable ones.
* hist_unit passed its first cocotb run once the testbench itself worked (B11–B13).
* Most entries are testbench, flow or tool-interaction defects. Several of them (B09, B12, B18) were
  dangerous because they could have produced a green result that meant nothing; the fixes make those
  cases fail loudly.

## Top level: dtof_top, peak_unit, frac_div, axil_regs, dtof_fifo, pnr_wrapper

Source: `docs/bug_log_top.md` (entry n there = B0n here).

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B01 | rtl/peak_unit.sv, background term | `sumh = h0 + 2*(h1+h2+h3)` written as `{({1'b0,h1}+{1'b0,h2}+{1'b0,h3}), 1'b0}`. Inside a concatenation the sum is *self-determined* (9 bits), so h1+h2+h3 > 511 wraps (taps 255,255,255 → 765). | Code review before the first run. Mutant `sumh_9bit` shows the directed `extreme_regs` case (taps 0xFFFFFFFF) catches it with 12 depth mismatches. | Operands widened to 10 bits before the concatenation. |
| B02 | rtl/peak_unit.sv, scaler | `36'(e_kf * $signed({1'b0,mm}))`: the size cast does not reliably widen the operands of `*` in every tool, so the product could be computed at 19 bits. | Code review. Lint flagged the related widths. | Plain assignment to a 36-bit signed LHS (context-determined width, signed operands). |
| B03 | rtl/peak_unit.sv, `+OFF` | `21'(g_p[35:16])`: a part-select is unsigned, so this zero-extends a negative S. | Code review. Mutant `shift_logical` later showed this path is **unobservable**: P = (k·256+frac)·MM is never negative, because k = 0 forces ym1 = 0 and so frac ≥ 0. | Explicit sign extension `{g_p[35], g_p[35:16]}`, kept for robustness. |
| B04 | rtl/axil_regs.sv / dtof_top.sv (timing) | On iCE40 UP5K the critical path was input beat → `max(H,1)` decode → `cur_h - 1` → frame-row compare → `frow_q`, at 28.2 MHz: a pass of the 24 MHz target with little margin. | nextpnr-ice40 critical-path report on `pnr_wrapper`. | W_eff-1, H_eff-1 and clamp(LOG2B) are decoded once, when the AXI write is performed, and held in the staging and active copies. The critical path is now external input → bin shift → RAM address. Current measured UP5K Fmax: 29.44 MHz (`reports/ppa_up5k.md`). |
| B05 | tb/verilator/harness.cpp | The harness register model lacked the reset values of TAPS/T_DET/MM/OFF/CS, so read-back of the staging registers reported false violations on cases that never write them (e.g. `max_w4095`). | The harness's own end-of-run AXI-Lite read-back check (it failed the run). | Reset values added to the model. |
| B06 | tb/verilator/harness.cpp | `#ifdef VM_TRACE` pulled the VCD code into the non-trace build, because Verilator defines VM_TRACE=0. Result: a link error. | Build. | `#if VM_TRACE` / `#if VM_COVERAGE`. |
| B07 | tb/cocotb/top/test_top.py | The sink converted `m_axis_depth_tdata` while TVALID=0. The output FIFO slot is still X then, so the conversion raised `ValueError`. 1-bit handles return `Logic`, which has no `.to_unsigned()`. | Exceptions in the cocotb runs. | Sample TDATA only when TVALID=1; helper `u()` handles 1-bit values. |
| B08 | tb/cocotb/top/test_top.py (spec reading) | The test expected ERR_FLAGS = 0b100 after a fifth pixel without SOF in a 2x2 frame. The spec's bit1 rule ("a pixel completed with pixels_in_frame already == W_eff·H_eff") also fires for that pixel, so the correct value is 0b110. The RTL was right. | cocotb `test_error_flags` assertion. | Test expectation corrected; RTL unchanged. |
| B09 | flow | The first full `make verilator` reported 404 harness failures (`cannot open *.evt`). A concurrent `make data` (`scripts/gen_cases.py` does `rm -rf build/data`) was regenerating the data set during the run. | The regression failing loudly instead of skipping missing cases. | Re-run once the data set was stable. The regression keeps failing on missing files by design. |

## hist_unit and its verification

Source: `docs/bug_log_hist.md` (entry n there = B(n+9) here).

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B10 | rtl/hist_unit.sv, scan FIFO | The 3-entry scan FIFO was a flat vector with a variable part-select, `fq[wp*FW +: FW]`. Yosys built real multipliers and barrel shifters from `wp*FW`: ECP5 used 2 MULT18X18D, 1673 LUT4 and 249 L6MUX21; iCE40 used 782 LUT4. | `synth_ecp5` / `synth_ice40` `stat` (the synthesis check this block must report). | Three explicit slot registers and a 3:1 head mux. Now ECP5 492 LUT4 and 0 MULT, iCE40 475 LUT4 (`reports/hist_synth.md`). |
| B11 | tb/cocotb/hist/hist_harness.py | After the main loop, the drain phase wrote `in_valid` while still in the `ReadOnly` phase. A second `go()` in the same test also wrote `rst` in `ReadOnly`. | First cocotb run: all 18 tests raised `RuntimeError: Attempting settings a value during the ReadOnly phase`. | Each phase starts with `await RisingEdge` before writing; sampling stays in `ReadOnly`. |
| B12 | tb/cocotb/hist/run_hist.py | The per-config `test_filter` used `^test_x`. cocotb matches against the full name `test_hist.test_x`, so three of the four parameter sets ran **zero tests** while the summary still said "18 passed, 0 failed". | Reading `sim.log` ("No tests left after filtering"). | Regex `\.test_x(/|$)`. The runner now marks a config with no passing test as a failure. |
| B13 | tb/cocotb/hist/test_hist.py | The 65k-saturation test used `cfg=0xABC` on a `CFG_W=8` build. | `ValueError` from cocotb on the write. | `cfg=0xAB`. |
| B14 | formal flow (z3 4.8.12) | With SBY's default smt2 encoding (uninterpreted-function transition relation), z3 stalled on even the trivial step-0 query of this model for more than 8 minutes. A single trivial assertion was enough to trigger it. | Bisection of the formal harness, then of the smt2 file: z3 hangs on `(check-sat)` as soon as the transition `define-fun` is present. | `smtbmc --unroll z3`, which needs seconds. The engine is still `smtbmc z3`, with SBY's `--unroll` option. |
| B15 | formal/hist_unit_fv.svh | The first harness used clocked immediate assertions. Yosys 0.33 checks those through an extra flop, so each assertion constrains *last* cycle's state; the invariant set was therefore not a state invariant. k-induction needed k=6, and PDR could not use the invariants. | k-induction depth sweep (k=1 and 2 failed, k=6 passed). | All checks are combinational immediate assertions on the current state. The set is now **1-inductive** (SBY `kind` passes at depth 2). |
| B16 | formal/hist_unit_fv.svh | Four strengthening invariants were missing. The induction CTIs showed FIFO pointers `rp`/`wp` = 3 (an unused encoding), queued L values outside 4..LOG2B_P, the shadow `f_cur` non-zero during the init sweep, and `pc_acc` non-zero while `pend`. | smtbmc k-induction counterexamples (VCD inspected per CTI). | Invariants added and proven along with the properties. |
| B17 | formal, abc pdr | abc pdr never closed, on the bare property or on the 1-inductive strengthened set. Variants tried: one combined output, a state-only property, a plain register instead of `$anyconst`, CNT_W=2. Each blew up after the post-reset sweep, around frames 17–34 within 600–900 s. On the same AIG abc `ind -F 2` succeeds, and the pre-ABC netlist is 1-inductive under smtbmc. | SBY `prove` task timing out. | **Not fixed.** The unbounded proof is carried by `smtbmc z3` k-induction; the pdr task is reported as not concluded (status `TIMEOUT` in `reports/json/formal.json`, 34 frames reached at 573 s of a 600 s limit). Root cause unknown. |
| B18 | formal/run_hist_formal.py | The first `make formal_hist` failed every task in 0 s with `ModuleNotFoundError: click`. The Makefile puts `.venv/bin` first on PATH, and `sby` is a `#!/usr/bin/env python3` script that needs the system Python. | `make formal_hist` exiting non-zero (5 ERROR). | The runner strips the venv from PATH for the SBY subprocess. On a timeout it also kills the whole process tree, because a timed-out pdr had left an orphan `yosys-abc` running. |

## Independent review: verification holes

Source: `docs/bug_log_top.md` entries 10–16 (= B19–B25 here). None is an RTL defect: each is a
hole in the checks that would have let a class of RTL bug through. The mutants named below are in
`tb/verilator/mutate.py`.

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B19 | tb (directed stimulus) / rtl/axil_regs.sv `cur_*` mux | No test had a one-beat SOF pixel (SOF beat == TLAST beat, empty or single photon) at a register change. Spec §2 requires that beat to use the new (staging) values, but mutants replacing each `cur_X = sel_stg ? stg/dec_X : act_X` with `act_X` survived for W, H, TAPS, T_DET, MM, OFF, CS and DBG_PIXEL. | Independent review | Directed case `sof_onebeat`: frame 0 at W=4×H=2 (multi-beat pixels), then a 1×1 frame whose only pixel is one beat with a photon while W, H, LOG2B, TAPS, T_DET=0, MM=3000, OFF=500, CS=0 and DBG_PIXEL all change, then a frame whose SOF pixel is an empty one-beat pixel, then a one-beat SOF pixel inside a 2×2 frame. Mutants `cur_{w,h,l,taps,tdet,mm,off,cs,dbg}_act` added to `tb/verilator/mutate.py`; all nine are killed (`cur_h_act` only through the ERR_FLAGS read-back). The same case also kills `taps_from_F`, which had been documented as equivalent (see the mutation section). |
| B20 | tb/cocotb/hist/hist_harness.py, tb/verilator/harness.cpp (throughput metric) | The throughput figure was vacuous. In the hist harness accepted/(valid − blocked) is 1.0 by construction. The Verilator harness counted `stall_nonfirst` (TVALID && !TREADY on a non-first beat of a pixel) but did not treat it as a failure. | Independent review | Verilator harness: a stall on a non-first beat is a violation, and so is TREADY=0 on any cycle inside a pixel. `reports/json/bitexact.json` gains `stall_nonfirst_total` and `ready_low_midpixel_total` over all runs. The hist harness asserts in_ready=1 on every cycle inside a pixel, so only first-beat swap waits and the init sweep may block. `throughput_unblocked` now excludes only first-beat waits, so a mid-pixel stall pulls it below 1.0. `hist_cocotb.json` gains `stall_mid_pixel_total`, `blocked_first_total` and per-test utilisation. New mutant `ready_midpixel` (in_ready dropped for one cycle mid-pixel, outputs unchanged) is killed by the new check alone (0 mismatches). A hist_unit copy with that stall injected fails the b6_c16 suite on the new assertion. |
| B21 | golden/dtof_ref.py, spec §2 (unaligned AXI-Lite addresses) | The RTL and the harness ignore addr[1:0] (0x09 writes W), but the golden looked up the exact address, so an unaligned write was a no-op there. The spec said nothing, and no test used an unaligned address. | Independent review | Decision: word addressing, with addr[1:0] ignored, is correct. The spec §2 sentence now says so. The golden decodes `(addr & 0xFF) & ~3`, matching the 8-bit `s_axil_awaddr`. The harness register model masks the same way. Directed case `unaligned_addr` writes every config register at a misaligned address, plus addresses above bit 7. Mutant `addr_unaligned` is killed. |
| B22 | tb (directed stimulus) / rtl/peak_unit.sv detect compare | The T_DET compare above bit 26 was untested: mutant `(b_diff[26:0] > b_tdet[26:0])` survived, because no T_DET had bits ≥ 27 set together with small low bits. | Independent review | Directed case `tdet_high`: one pixel with diff > 2^26 (5 saturated bins, all taps 255) and T_DET = diff−1 (valid) and diff (not valid). Small pixels with T_DET = 0x8000_0005, 0x0800_0005, 0x0400_0005, 0xFFFF_FFFF and 5. Mutant `tdet_27bit` added and killed. |
| B23 | tb/verilator/harness.cpp (AXI-Lite byte strobes) | Partial write strobes on W, H, LOG2B and CNT_CLR were never exercised. The harness always drove WSTRB=0xF. | Independent review | On seeds ≥ 1 the harness splits about half of the logical writes into two bus writes with complementary random WSTRB. Disabled lanes carry ~value, or all ones for CNT_CLR, so an ignored strobe corrupts the register. The `.regs` format and the golden stay unchanged, because the net effect equals the logical write. It also inserts phantom CNT_CLR writes with lane 0 disabled and WDATA=0xFFFFFFFF, which must not clear. Mutants `wstrb_ignored_w` and `wstrb_ignored_clr` are killed. |
| B24 | tb/cocotb/top/run_top.py | hist_unit's SIM_ASSERT uses `$error`, which Icarus prints and then continues past. run_top.py read only results.xml, so a hist_unit assertion firing in the top-level cocotb run would have gone unreported. | Independent review | run_top.py scans sim.log for simulator-reported assertion errors (`ERROR/FATAL: <file>.sv:<line>:` and the RTL assertion messages). Any hit fails the run, and the count goes into `top_cocotb.json` as `sim_assert_errors`. Checked with an injected always-firing hist_unit assertion through the new `TOP_RTL_DIR` override: all 8 tests pass in results.xml, yet the run FAILs with 5512 errors. |
| B25 | tb/verilator/harness.cpp (end of run) | The drain after the last expected output was only 64 cycles, with random TREADY on seeds ≥ 1. Extra depth or debug-histogram beats emitted after that window would never have been seen. | Independent review | Once all expected outputs are in, both output TREADYs are held high for 2·(1<<LOG2B_P)+64 cycles. At the end of that window no output may still be valid, and any output TVALID during the following register read-back is a violation. |

## Second independent review: formal

B26–B28 are dtof_top stream-formal holes (new here; not in `docs/bug_log_top.md`). B29–B31 are
`docs/bug_log_hist.md` entries 10–12. None is an RTL defect.

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B26 | formal/dtof_streams.sby, run_streams_formal.py | The depth-stream framing properties (F1–F3, and S1 on m_axis_depth) were vacuous in the task the runner required. `bmc` (smtbmc z3, depth 42) ends before the first depth beat (step 58, then 77, 96); `bmc_abc` (depth 64) sees only pixel 0. | Independent review. | New task `prove_framing`: unbounded k-induction (k=24) of PROTO + FRAMING, with the FINV invariant group in formal/dtof_streams_fv.sv (reference model == RTL state, pixel bookkeeping through every stall-able hist_unit / peak_unit stage, output and debug FIFO words). It is required to PASS. Sanity mutants: swapping SOF/EOL in `o_word` fails the induction; `cur_wm1 = act_wm1` (the SOF beat ignores a new W) fails the base case at step 16. A bounded check to 3 depth beats (`bmc_deep`, abc bmc3, depth 100) was measured first: about 80 s per frame beyond frame 60 (70 frames in 957 s). It is kept as an optional task. |
| B27 | formal/dtof_streams.sby (cover), run_streams_formal.py | The cover depth (66) could never reach C2 (second depth beat, step 77). sby reported FAIL, and the runner re-labelled it PARTIAL and accepted it. | Independent review. | Every cover is now required and reached, with no allow-list; an unreached cover fails the run. One full run of the smtbmc cover task at depth 100 reached C2 at step 77, but took 1437 s, almost all of it in the UNSAT checks for steps 59–76. The default flow therefore splits it. `cover` (smtbmc, depth 64) reaches C1 and C3–C9 by step 58. `reach_c2` asserts the negated C2 and runs abc bmc3 to depth 100: the sby FAIL is the witness, found at step 77 in about 15 s, and an sby PASS (no witness) counts as an unreached cover. |
| B28 | formal/run_streams_formal.py | `prove` (k-induction, PROTO) was allowed to TIMEOUT/UNKNOWN, with bmc as the only required task. | Independent review. | `prove`, `prove_framing`, `cover` and `reach_c2` are required, and every task that runs must PASS. `prove_nounr`, `bmc_nounr` and `bmc_deep` are off by default and listed under `not_run` in formal.json. Both formal.json blocks carry `generated_unix` and `required_ok`. |
| B29 | hist_unit formal harness | Partial scans (L < LOG2B_P), L changes and stale-bin clearing were never checked (LOG2B_P=4 forces L=4). The new free-L harness shows hist_unit relies on two input contracts: L constant within a pixel, and bin < 1<<L. Without the second one, a count left above the scan range survives into a later pixel (counterexample at step 54). | Independent review → `*_l5` tasks. | No RTL change; dtof_top meets both contracts by construction. `kind_l5` proves P1–P4 for L in {4,5}. `bmc_l5` (depth 120) and `cover_l5` are required. See `docs/bug_log_hist.md` #10. |
| B30 | tb/cocotb/hist/mutants.sh | A run with no summary line (compile failure or crash) was counted as a kill. | Independent review. | It is now reported as ERROR and fails the script. |
| B31 | formal/run_hist_formal.py | The pass rule accepted pdr TIMEOUT, and kind_pc and cover were not required. | Independent review. | Strict required list; pdr is off by default and recorded as not run. |

## Coates stretch (coates_unit, CTRL/SHOTS, golden Coates)

B32–B35 were found while adding the optional Coates correction (spec §4.2a, docs/design-decisions.md §6); B36–B39 come from the independent review of it.

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B32 | rtl/dtof_top.sv, debug bit of the scan side band | With coates_unit between hist_unit and peak_unit, peak_unit's per-beat debug bit (`sc_cfg[103]`, copy of the scan to m_axis_hist) was still taken combinationally from hist_unit's side band. The tail of a pixel leaves coates_unit one event + 8 stages (now 10) later, after hist_unit may already have swapped to the next pixel, so debug-histogram beats were dropped or attributed to the wrong pixel (depth words were correct). | First Verilator run after integration: 7,094 m_axis_hist mismatches (directed, multiframe, pileup), 0 depth mismatches. | dtof_top holds the debug bit per pixel (taken at the first coates_unit output beat). Mutant `c_dbg_hold` re-introduces it. |
| B34 | scripts/directed_cases.py (Coates directed set) | Two verification holes: `lam` bit 19 (lam >= 8) was never set in a bin whose C stays below saturation. lam >= 8 needs D / (D - h) >= e^8 ~ 2981 (e.g. D = 65535, h = 65534: lam = ln 65535 ~ 11.1) or, for D - h = 0, LNQ(D) ~ ln(2D) >= 8, i.e. D >= 1490; the bit only matters for C if N * lam < 65536 (N < 8192 at lam = 8), and no directed or data bin had that combination, and CTRL was never changed on a one-beat SOF pixel whose result depends on it (a one-photon pixel gives C = 1 = Hc for every N >= 1). | Mutation run: `c_phi_3` (16x4 shift-add reduced to 16x3) and `c_ctrl_act` (CTRL staging mux removed) survived. | coates_corners: N = 2000 / 6000 with D - h = 0 at D = 2000 / 5000; coates_toggle: CTRL 0 -> 1 -> 0 with SHOTS = 0 on one-beat one-photon SOF pixels (C = 0 vs 1). Both mutants now killed (9 mismatches each). |
| B35 | rtl/coates_unit.sv (timing) | The first full P&R with the Coates unit failed the ECP5-85F gate: 57.86 MHz < 75 MHz (UP5K passed at 28.85 MHz). Critical path: unregistered DP16KD read data (5.6 ns clock-to-out) into the interpolation shift-add (two 4-row ripple chains), 17.3 ns. | `make all` → scripts/pnr.py (gate run rc=1). | ROM data registered in a new stage S3R, interpolation as four 2-row partial sums (S4) plus a 2-level adder tree (S4B), and the 16x4 `N * lam[19:16]` shift-add written as a 2-level tree (it became the next critical path at 84.6 MHz). Pipeline 8 → 10 stages; ECP5-85F back to ~95 MHz (critical path in hist_unit again), UP5K 28.2 MHz. |
| B36 | formal/ (Coates stretch) | Independent review: the stream formal proofs ran only at COATES_P = 0; at the default build (COATES_P = 1) only PROTO (`prove_coates`, closes at step 3) was checked, yet the docs read as if formal covered the unit. | Independent review. | New required tasks at COATES_P = 1: `prove_framing_c` (unbounded F1–F4, k = 24, with coates_unit event-chain invariants over formal-only shadow state `COATES_FV_AUX`), `bmc_c`, `bmc_abc_c` (depth 76, past the first depth beat at step 69), `cover_c` (C1 at step 69), `reach_c2_c` (C2 at step 88). Sanity: `s1_l <= acc && in_last` and a dbg bit re-taken on every beat both break the induction. |
| B37 | rtl/axil_regs.sv, docs | design-decisions claimed COATES_P = 0 "gives the old netlist", but CTRL/SHOTS staging/active registers stayed (ECP5 FF 2102 -> 2148, SHOTS still writable). | Independent review. | CTRL/SHOTS built only with COATES_P != 0 (0x30/0x34 unmapped otherwise); COATES_P = 0 now proven sequentially equivalent to the pre-Coates RTL (`formal/run_equiv_nocoates.py`, 5,024 $equiv cells, a COATES_P = 1 negative control fails with 163 unproven), and simulated (Verilator COATES_P = 0 build, harness expects PARAMS.bit16 / CTRL / SHOTS from the build parameter). |
| B38 | scripts/summary.py (S1) | S1 could pass vacuously: nothing proved that CTRL = 1 / SHOTS were applied or that the expected files were the Coates golden, and crlb (in the title) was not required. | Independent review. | The harness reads CTRL / SHOTS / PARAMS back over AXI-Lite at the end of every run; gen_coates_cases records per-case exp/hexp sha256 and SHOTS; run_regress records the manifest hash, read-backs and hash matches; S1 requires all of them for every run and the four sets incl. crlb. |
| B39 | tb (coates_unit) | No standalone test of coates_unit with input gaps inside a scan: the top-level hist_unit scan never drops in_valid between bins, so the `if (ev)` guard on ofirst_pend was unexercised. | Independent review. | tb/cocotb/coates: golden per-bin C, random in_valid gaps, out_ready back-pressure, garbage side band on non-first beats; 7 stall/event-logic mutants (en, slot_pend in in_ready, s6_v gating, the `if (ev)` guard, acc ignoring ready, slot_pend never cleared, side band on every beat) all killed. |
| B33 | scripts/golden_selftest.py (new Coates check) | The integer-vs-float Coates comparison compared the u16-saturated integer C with the unsaturated float estimate (difference 145,352 counts on a N = 65535, lambda_s = 8 bin). Test bug, not a model bug. | The check itself failed on its first run. | Float estimate clipped to 65535 before the comparison; max difference now about 1.3 counts. |

## Fourier stretch (fourier_unit, CTRL.bit1, golden Fourier decode)

B40–B47 were found while adding the optional compressive Fourier-domain mode (spec §4.F,
docs/design-decisions.md §7). None of them reached a committed regression result; B40 and B41 are RTL
defects caught by the first simulations. B48–B53 come from the independent review of stretch 2 (one golden
bug, no RTL bug).

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B40 | rtl/dtof_top.sv (first integration) | The Fourier first-beat gate was applied to `s_axis_evt_tready` only; `acc` and hist_unit's `in_valid` still used the ungated `TVALID && hu_in_ready`, so hist_unit could take a first beat that the top reported as not accepted. | SIM_ASSERT "first beat accepted while blocked" on the first Verilator run (all directed Fourier cases). | `hu_in_valid = TVALID && (!first_q \|\| f_first_ok)` feeds hist_unit and `acc`; constant-folded to the old netlist at FOURIER_P = 0 (equivalence F6). Formal sanity mutant `gatefree` breaks prove_fourier. |
| B41 | rtl/fourier_unit.sv | `mr_v` (valid bit of the decoder ROM-data register stage added for timing, B42) had no reset. After power-up a random `mr_v` can produce a spurious result pulse, `n_out` underflows and the decoder waits for `n_out == 0` forever (deadlock of every later Fourier pixel). Verilator (`--x-initial fast` = 0) passed. | Icarus X propagation in the fourier_unit cocotb test (timeout with `n_out = X`). | Reset added; mutant `mr_v_no_reset` in tb/cocotb/fourier/mutants.py is killed. |
| B42 | rtl/fourier_unit.sv (timing) | First P&R of the FOURIER_P = 1 build on ECP5-85F: 64.0 MHz (bin x 256 + frac and the 19 x 17 depth multiply in one cycle), then 66.1 (decoder ROM clock-to-out into the product), 79.3 (45-bit `ym1 - 2 y0 + yp1` into the divider set-up), 80.3 MHz (front-end ROM data into the 24-bit accumulators). | scripts/pnr.py trial runs. | Stages S_POS, MR (decoder ROM data register), S_PREP and C (front-end ROM data register): ~92-94 MHz. The default build is unaffected (FOURIER_P = 0). |
| B43 | golden / spec §4.F (design) | With the 11-bit table also in the decoder, the integer sub-bin fraction differed from the float compressive estimate by up to 0.34 bin (mean 0.074) on clean peaks: the rounding pattern of TRIG[k t] distorts the 3-point curvature of the broad band-limited peak (curvature over one bin ~0.2 % of R). | New golden self-test "integer vs float compressive" (bound 0.02 bin) failed. | Decoder table TRIG_D = round(32767 cos) (s16, `rtl/fourier_drom.sv`): max 0.011 bin; the per-pixel state keeps the 11-bit table and s24 coefficients. R became 32x larger, so T_DET (u32) could no longer express the host thresholds: detection / confidence now use Y = y0 >> 15. |
| B44 | formal/dtof_streams_fv.sv (Fourier group) | The first `prove_fourier` also passed with an RTL mutant that popped the result FIFO without a depth word (`res_ready` not tied to peak_unit's valid): the conservation invariant FC is internal to the unit and does not see the pairing. | Sanity mutants of the new proof (`popfree` passed). | Property FM: result-FIFO pop == depth-word handshake. The sanity mutants `popfree`, `decpush`, `ignh0`, `norechold` and `gatefree` all break the proof now. |
| B45 | tb/cocotb/fourier | The 16-pixel in-flight limit was never reached by the random back-pressure runs (Fourier decodes throttle the input first), so the limit was untested. | The test's own "limit reached" check (max in flight 7). | Extra run with the results blocked for 3000 cycles and mostly non-Fourier pixels; the test asserts max in flight == 16. Mutants `no_inflight_limit`, `inflight_dec_push` killed. |
| B46 | scripts/directed_cases.py (fourier_corners) | The case meant to drive D < 0 (peak at bin 0, negative fraction, OFF = -32768) had more photons at bin 1023, so the peak was there and nothing was clamped. | Review of the expected words. | Photon counts swapped (21 at bin 0, 20 at bin 1023). |
| B47 | formal/run_equiv_nofourier.py | The negative control (FOURIER_P = 1 against the v1.1 reference, must fail) took 18 min: the nine 1024-entry ROMs are mapped to logic. | First run (39 unproven cells, as expected). | Run only with EQUIV_NEGATIVE=1; otherwise formal.json reports it as not run (no recorded result is reused, B49). |
| B48 | golden/dtof_ref.py `fourier_decode` | The overflow rule (NPH > 8192 -> word 0) was applied after R and the fraction were computed, so the width asserts fired first for pixels far beyond the envelope (20,000 or 65,535 photons in one bin at L = 10: AssertionError), while the RTL correctly outputs 0. Directed and data cases stayed below that, so no regression saw it. | Independent review. | Overflowed pixels are excluded before R is evaluated (coefficients zeroed, word forced to 0). New directed `fourier_ovf` (16,384 / 20,000 / 65,535 photons in one bin and 20,000 spread, L = 10 and 4, each followed by a normal pixel) and cocotb overflow runs with the same counts. |
| B49 | formal/run_equiv_nofourier.py, summary F6, docs | Equivalence ran only at LOG2B_P = 4, COATES_P = 1, the report did not name the parameters, and a development-time negative-control result was written into every formal.json as a fixed string. | Independent review. | Second configuration COATES_P = 0 (5,304 cells); F6 lists the parameters of every configuration and requires both; the negative control is "not run" unless EQUIV_NEGATIVE=1; the LOG2B_P = 4-only limitation is stated in spec §1 and design-decisions §7. |
| B50 | formal (Fourier), docs | `bmc_f` ends before the first depth beat (depth 42), but design-decisions §7 said it "checks that combination" (both optional units), and no formal task reached a completed Fourier decode. | Independent review. | `bmc_abc_f` (abc bmc3, depth 72, past the first depth beat) added to the required set; cover C14 (result push); the witness search `reach_fpush_f` for a completed Fourier decode is defined but not run by default (frame 105 of ~190 after 33 min); the docs state what is unbounded and what is simulation only. |
| B51 | verification (Fourier decoder math) | The mutant sets covered hand-over / back-pressure only; the decoder arithmetic (search compare, neighbours, fraction sign / clamp, Y shift, T_DET compare, saturations, overflow threshold, coarse step, ROM contents) had no mutants. Of the new ones, `m_frac_clamp` (128 -> 127) survived because no case had an exact tie R(c) = R(c +- 1), and a 1-LSB decoder-ROM change survived. | Independent review; first run of tb/verilator/mutate_fourier.py. | Three L = 4 tie pixels found by a golden search added to `fourier_corners` (at MM = 65535 so a 1/256-bin change moves the depth); ROM mutant is a bit flip in an entry used by the coarse search. 11/11 killed (F9). |
| B52 | tb/cocotb/top/test_top_fourier.py (new) | First version lost a depth word: m_axis_depth TREADY stayed high while the driver performed AXI-Lite writes and did not sample the output. Testbench bug. | The test itself (23/24 words). | TREADY held low during register writes. |
| B53 | docs / reports | design-decisions §7 quoted stale UP5K numbers (70 RAM / 6,146 LUT4 instead of 72 / 6,261, LC count missing); ppa_fourier.md described only 1024 x 11 ROMs; spec §6 gave NPH as 0..8193 (it saturates at 16,383); the memory table omitted the photon counter and the 8,192-photon envelope; bitexact_fourier.md attributed all first-beat stalls to bank swaps; the 0.011-bin figure had no measurement conditions. | Independent review. | All corrected; the memory comparison is marked not like-for-like. |

## Stretch 3: 4 bins/clk scan and top-2 peaks (hist_unit4, peak_unit4, scan_gb14, CTRL.bit2)

B54–B60 were found while adding stretch 3 (spec §4.T / §5.T, docs/design-decisions.md §8). No RTL defect
reached a regression result; the first bit-exact run of the BPC_P = 4 / TOP2_P = 1 build on the directed
top-2 corners matched the golden on all three seeds.

| # | Where | Defect | Caught by | Fix |
|---|---|---|---|---|
| B54 | rtl/peak_unit4.sv (throughput) | With top-2 on at L = 4 (scan of 4 groups, 6 clk per pixel) the ~30 clk from scan start to the output FIFO hold 5 pixels = 10 words, but the FIFO had 8: the credit check throttled the front end to 7-8 clk per pixel. Not a data error. | The cocotb full-speed test's period check (overhead 2..6 clk instead of 2). | Output FIFO doubled to 16 words when TOP2_P = 1 (spec §5.T); overhead 2 clk on every pixel. |
| B55 | rtl/hist_unit4.sv | Multi-dimensional packed arrays (`logic [1:0][3:0][GW-1:0] ra`) for the 8 sub-bank ports: Verilator accepted them, Yosys 0.33 stops with a syntax error. | `make lint` (yosys read). | Per-lane signals inside the generate loop, read data in one flat vector. |
| B56 | formal/run_equiv_*.py (flow) | dtof_top now instantiates hist_unit / peak_unit inside generate blocks (g_hist1 / g_peak1), so the flattened net names gained a prefix and `equiv_make` no longer paired gold and gate state: the existing FOURIER_P = 0 equivalence proof reported unproven cells. Not an RTL difference. | Re-running the stretch-2 proof on the new RTL. | formal/equiv_gate.py writes the gate netlist as RTLIL and renames the two prefixes back (labels only); all three proofs (nocoates, nofourier, notop2) use it. Negative control: TOP2_P = 1 vs v1.2 fails (111 unproven). |
| B57 | tb/verilator/mutate_x4.py | Four first-draft mutants survived and were equivalent: `yprev3 <= yp_q[3]` (yp_q then holds the previous pixel's all-zero pad group), not zeroing the pad's centre pre-add (it reads zero groups anyway), conf2 not zeroed without a second peak (the not-found record is all zero, so conf2 = 0 anyway), latching the gearbox side band on every beat (peak_unit4 reads it only at a pixel's first beat). The fixed `p4_pad` (outer pre-add) then survived for a real reason: no directed pixel had counts at bin B-3 with the peak at B-1 and a tap h3 large enough to move the fraction. | Mutation run. | Mutants replaced by observable ones (documented in the script); `t2_corners` gained y[-1] / y[B] padding pixels with taps 0xC8643CFF. 20/20 killed. |
| B58 | tb/cocotb/peak4/test_peak4.py | sc_pc driven with the histogram sum, which exceeds the 20-bit port for saturated histograms. Testbench bug. | cocotb value-range error. | PC = min(sum, 2^20 - 1) as hist_unit produces it. |
| B59 | formal (top-2 covers) | smtbmc `cover` stalled at step 35 (over 10 min) proving that none of the remaining top-2 covers is reachable yet. | First cover_x4 run. | As for C2 (B17 / reach_c2): abc bmc3 witness searches on the negated covers, `reach_t2a_x4` (second word with TLAST, step 39) and `reach_t2b_x4` (next pixel's primary after a second word, step 41); cover_x4 keeps C1, C3-C9. |
| B61 | rtl/peak_unit4.sv (timing) | First ECP5-85F P&R of the new builds: 47.5 MHz (BPC_P = 4 + top-2), 72.9 MHz (BPC_P = 4), 45.0 MHz (top-2 at 1 bin/clk), against the 75 MHz the default build is gated at. Critical paths: the group stage compared 27-bit values in series (lane maximum tree, local-peak tests, then the prefix / suffix first-maximum chains of `better()`), then r1 -> 4:1 mux -> compare -> `right`, then the output-credit loop (used_q - subtract - compare - can_start - first_fire - add). Not a functional defect. | scripts/pnr.py (reports/ppa_top2.md). | A stage that registers the 6 lane compares y[j] > y[i] (i < j: every comparison the later logic needs is of this form) and the two edge tests, so the next stage is index logic and 4:1 muxes only; the suffix candidate for the lane of the previous group's maximum is selected one stage earlier; `better(left, right)` registered; credit flags (>= 1 / >= 2 free words) registered from the next credit value. One more clock of latency, no throughput change; 76-78 MHz (seed-dependent) with top-2, ~91 MHz without (reports/ppa_top2.md). Bit-exact runs, cocotb (RTL + netlist) and mutants repeated; two mutants re-targeted to the new code. |
| B62 | sim/params.yaml | The two-return parameters were first added to sim/params.yaml, whose hash freezes the quality gates: `make quality` stopped with "sim/params.yaml values changed since the gates were frozen". The guard worked as intended. | scripts/quality.py (first full make all of stretch 3). | params.yaml restored byte-for-byte; the two-return parameters live in sim/tworet.yaml. |
| B63 | formal (hist_unit4) | No formal proof covered hist_unit4's histogram (banked memory, 4-bin scan); the streams runner's abstraction note even said the hist_unit proof covered the counts. | Independent review of stretch 3. | formal/hist_unit4_fv.svh: the hist_unit properties P1-P4 and invariants restated for lanes / groups; kind4 (k-induction, unbounded, LOG2B_P = 4), bmc4, cover4 required (A4a / T13); five hazard mutants (H1 / H2 off, bank id dropped from H1 / H2, drain off) each refuted by a bmc4 counterexample (formal/hist4_mutants.py; kind4 alone gives UNKNOWN on them) and killed with data mismatches by the regression (mutate_x4, new directed case h4_hazards); note corrected. |
| B64 | build matrix | BPC_P = 1, TOP2_P = 1, COATES_P = 0 elaborated but was never simulated. | Independent review. | Harness obj_t2n, directed set (coates_p = 0 / top2_p = 1) + CTRL = 4 pileup, 3 seeds (T14). |
| B65 | formal/dtof_streams_fv.sv (top-2 framing) | The top-2 framing model classified second words by the DUT's own marker TDATA[30], so a DUT that mislabelled words could pass. | Independent review. | Classification from the wrapper's model only (CTRL.bit2 shadowed per frame, per-pixel flag queue, exactly two words per top-2 pixel); the marker is asserted equal to the model (T1). Still bounded (bmc_abc_x4 / bmc_abc_t2). Non-vacuity, run once: an RTL mutant that clears the second word's marker fails bmc_abc_x4 at step 37 on that assertion. |
| B66 | tb/verilator/mutate_x4.py | Kills were counted without saying how: several were aborts by a SIM_ASSERT $fatal, not data mismatches. | Independent review. | Each run classified (completed with wrong data, with / without checker violations; checker only; aborted); mutants not killed by data are rebuilt without assertions. Final run: 25/25 killed, 21 by data mismatches (13 of them in runs with no checker violation), 4 only by SIM_ASSERT aborts: h4_gmask, gb_ready and t2_credit reach the data once assertions are removed; gb_first stays an assertion-only kill (peak_unit4 does not use sc_first functionally). |
| B67 | docs / reports | The 4 bins/clk gain was described as "up to 4x" (measured 3.2x at L = 4, 3.98x at L = 10); pixel_rate.md did not say its rows assume short pixels; T6 allowed B/4 + 4; the single-peak baseline of quality_top2.md scored 100 % at separations 2-3 because the +-3-bin windows of both surfaces overlap; design-decisions §7 quoted pre-stretch-3 area numbers. | Independent review. | Wording and numbers corrected; T6 bound B/4 + 2; baseline uses a nearest-surface rule; the default build's ECP5 COMB count change (3,404 -> 3,444, proven equivalent) noted. |
| B60 | mk/lint.mk | Yosys parses every RTL file, so peak_unit4's unpacked arrays add the (allowed) "Replacing memory" warnings and a "Warnings: N unique messages" summary line to every synth log, which failed the warning check of the default and Fourier synth runs. | `make lint`. | The summary line is whitelisted like the warnings it counts. |

| F1 | tb/verilator/flash_harness.cpp (stretch 4) | After an AR handshake the harness scrambled ARADDR (legal: don't-care after the handshake) *before* the clock edge that samples the handshake, so axil_regs latched a random address: 4,918 / 1,201 / 4,847 read-back violations at P = 4 / 2 / 8 on seeds > 0, 0 data mismatches. | First full `make verilator_flash` run. | Scramble moved after the edge. The scramble stays (it is what kills the `rsel_live` mutant: read data selected by the live instead of the captured ARADDR). |
| F2 | formal/run_flash_formal.py (stretch 4) | Under `make`, PATH starts with the venv, whose python3 lacks `click`, so every sby task ended in ERROR in 0.1 s (also the mutant runs: "0/9 killed"). | First `make formal_flash`. | `sby_env()` as in run_streams_formal.py (venv dropped from PATH); timeouts kill the whole process group. ERROR is never counted as a kill or a pass. |
| F3 | formal/flash_fv.sv G4 (stretch 4) | k-induction of the read / write handshake equality across lanes failed: unreachable start states where the stub lanes' AW / W holding flags differ while BVALID masks them. | prove_glue4. | Aux invariant (asserted, not assumed): the holding flags of all lanes are equal (`connect -set` to the stub nets). |
| F4 | formal/flash.sby (stretch 4) | The data-path cutpoints were written `w:dut.g_lane[0]...`: in a Yosys select pattern `[0]` is a character class, so nothing matched and `cutpoint` silently cut nothing (the BMC ran on the full data path, ~40 s per frame at frame 60). | Slow bmc_lanes; checked with `select -list`. | Patterns use `?` for the brackets (`g_lane?0?`); `select -list` confirms the cut wires. |
| F5 | mk/flash.mk (stretch 4) | `$(VL_OUT)` is defined in top.mk, which is included after flash.mk (`mk/*.mk` sorted), so the harness pattern rule's target expanded to `/obj_flash%/harness`; a trailing comment on the replacement variable then put spaces into the path ("mixed implicit and normal rules"). | `make flash_data`. | Own variable `FLASH_VLO := $(BUILD)/verilator`, comment on its own line. |
| F6 | docs / rtl header (stretch 4) | "A slow lane never stalls the others" was false: the output join couples the lanes. A lane that never sends stops every other lane after ~10 pixels (8-word output FIFO + the pixel being scanned + the one filling). | Independent review of stretch 4 (one-off Verilator repro). | Header of rtl/dtof_flash_top.sv, README (EN / zh-TW) and Q24 state the coupling and the slack. |
| F7 | scripts/pnr_flash.py, docs (stretch 4) | The xc7z020 DSP limit was stated backwards ("<= 7 DSP48E1 per lane -> P <= 31, the DSPs bind first"): 7 is an upper bound per lane, so 31 is a lower bound on the DSP-limited P. Also: "rate scales linearly while Fmax holds" next to a table where Fmax falls, P = 4 / 8 missing 75 MHz not stated, the 85F count bound P <= 22 presented without saying it is count-only, 4.96x instead of 4.87x (unrounded, periods measured on the bulk set). | Independent review. | Wording fixed in the report generator and the docs; FL4 gated only on what make all builds (P = 1, 2, 4), P = 8 / 16 moved to the informational FL5 with the source log date. |
| F8 | formal (stretch 4) | Overclaims: bmc_lanes "~1-2 beats" (only beat 0 is reachable, so L3 is exercised only with TLAST = 0); G4 lane agreement holds by construction of the stub and its lane select restates the RTL; the reach_lanes FAIL was not checked to come from the witness assertion. | Independent review. | Wording in flash_fv.sv / the runner's honesty line; the runner requires every failed assertion of reach_lanes to be the witness line. TLAST = 1 within the bound needs 32 pixels per lane (W = 32 with no register writes): not reached, stated. |
| F9 | tb/verilator/mutate_flash.py (stretch 4) | No TLAST-lane mutant; the TUSER / TLAST lane permutations are equivalent for column-interleaved stimulus (all lanes' SOF and EOL pixels share a beat). P = 3 has no simulation (no scenario case has every frame width divisible by 3; `mk/flash.mk` builds P = 1, 2, 4, 8 only). | Independent review. | tlast_rev added, reported as stimulus-equivalent like user_rev; both are refuted by the formal G2 proof (prove_glue4). P = 3 gap stated (formal glue covers P = 3). |

## Mutation evidence

A bug log with no RTL bugs is only reassuring if the checks are shown to bite. Both blocks were
therefore mutated on purpose.

### Top level (`make verilator_mutation`, `tb/verilator/mutate.py`, `reports/json/mutation_top.json`)

34 one-line RTL mutants (20 original, 14 added for B19–B23), each run on the directed set with seeds
0, 1 and 2. All 32 non-equivalent mutants are killed:

- killed by golden byte-compare: argmax `>=` (ties), ym1 not zero at k=0, flush shifting data
  instead of zeros, clamp 127, sign fix-up, conf saturation, background shift, valid `>=`, sumh width,
  T_DET compare truncated to 27 bits (`tdet_27bit`), taps taken from F instead of the captured
  y_taps (`taps_from_F`), and the staging/active mux of TAPS, T_DET, MM, OFF, CS and DBG_PIXEL on a
  one-beat SOF pixel (`cur_*_act`);
- killed by checkers or read-back: hist-FIFO ready ignored (beats lost), output-FIFO credit removed
  (FIFO overflow assertion), FIFO reading the wrong slot, shadow load on any SOF beat, column not
  reset at SOF (framing monitor), short-frame flag, CNT_STALL definition, RVALID dropped without
  RREADY (AXI-Lite hold rule), W/H/LOG2B staging mux on a one-beat SOF pixel (framing, ERR_FLAGS
  read-back), byte strobes ignored on W or on CNT_CLR, addr[1:0] decoded, and in_ready dropped
  inside a pixel (`ready_midpixel`, caught only by the mid-pixel stall check).

Two mutants survive and are provably equivalent: `shift_logical` (P is never negative, see B03) and
`dbg_cur` (raster index ≥ 2^24 is unreachable). `taps_from_F` was previously listed as equivalent,
on the argument that F changes only after the last multiply of the previous pixel. The directed case
`sof_onebeat` disproves this: an L=4 pixel (16-bin scan) followed at once by a one-beat SOF pixel
with different taps changes F while the tail h3 products are still in flight, and the depth differs
by 1 LSB. The RTL's y_taps capture is therefore required, and the mutant now counts as killed.

Per-mutant counts in `reports/json/mutation_top.json` range from 3 mismatches (`cur_tdet_act`,
`taps_from_F`) to 34,066 mismatches plus 9,552 checker violations
(`fifo_rd_wp`). Six mutants produce zero depth mismatches. They are caught only by protocol checkers
or read-back: `rd_hold` 138, `short_flag` 60, `stall_cnt` 66, `cur_h_act` 3, `wstrb_ignored_clr` 87
and `ready_midpixel` 186 violations. Those checks exist for that reason.

### hist_unit, cocotb (`make mutants_hist` → `tb/cocotb/hist/mutants.sh`, LOG2B_P=6, CNT_W=4)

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

### hist_unit, formal (same RTL mutants, plus no_clear)

Every mutant breaks the k-induction proof (SBY `kind` returns UNKNOWN because induction fails at
step 1). BMC (`smtbmc --unroll z3`, depth 30) finds a real counterexample from reset for 6 of the 7:

| Mutant | BMC counterexample step |
|---|---|
| no_drain | 19 |
| no_h7 | 19 |
| no_h1 | 20 |
| no_bank_cmp | 20 |
| no_h2 | 21 |
| no_clear | 22 |
| no_sat | none at depth 30 |

`no_sat` needs 15 hits on one bin after the 16-cycle init sweep, out of reach of a depth-30 BMC. It
is still killed by the induction check and by cocotb.

### Coates stretch mutants (`tb/verilator/mutate.py`, `c_*`)

18 one-line mutants of coates_unit, the generated ROM, the per-pixel debug-bit hold in dtof_top and
the CTRL/SHOTS registers (D saturation, D[0] = N, rounding constant, C saturation, LNQ(0), the
interpolation rounding and rows, the 16x4 product, lprev on the first-tag event, N / enable taken
one pixel early, the slot-event last flag, one ROM word, one E[e] entry, the debug-bit hold, the
CTRL / SHOTS staging muxes and the CTRL byte strobe). All are killed by the directed set (two only
after B34). Full run: 52 mutants, 50 non-equivalent, all 50 killed (the 2 equivalent ones as above); per-mutant counts in `reports/json/mutation_top.json`.

### Fourier stretch mutants (`tb/cocotb/fourier/mutants.py`, part of `make cocotb`)

11 one-line mutants of fourier_unit's hand-over, back-pressure and batch logic, run against the
standalone cocotb test (golden words, beat gaps, result back-pressure, in-flight limit, overflow
boundary): first beat allowed with a pending record (`first_ok_no_pending`), allowed while H0 is busy
(`first_ok_ignores_h0`), no in-flight limit, in-flight count decremented at the push, no record hold,
direct move into a busy H0, held record's cfg not kept, accumulators not restarted at a first beat, cfg
taken on every beat, next batch issued before the previous results arrived, and the decoder pipeline
valid bit without reset (B41). All killed (`reports/json/mutation_fourier.json`). The formal sanity
mutants of B44 are listed there. The top-level `tb/verilator/mutate.py` list runs on the default build
(FOURIER_P = 0) and has no Fourier mutants. The Fourier decoder arithmetic has its own list,
`tb/verilator/mutate_fourier.py` (part of `make verilator_fourier`, `reports/json/mutation_fourier_top.json`):
11 mutants (search compare `>=`, ym1/yp1 swapped, fraction sign dropped, clamp 127, Y = y0 >> 14, T_DET
`>=`, conf saturation at 511, depth clamp at 2^17, overflow at `>= 8192`, coarse step 16, one decoder-ROM
bit) run against the FOURIER_P = 1 bit-exact regression on the fourier_* directed cases (seeds 0, 1); all
killed after B51.

## Process lessons

1. **A test runner must fail when it ran nothing (B12).** A cocotb `test_filter` anchored with `^`
   matched no test in three of four configurations, and the summary still reported all green.
   Every runner now treats "zero tests passed" as a failure. General rule: count what was executed,
   not only what failed.
2. **Shared build state and concurrent jobs (B09).** `make data` deletes and rebuilds `build/data`;
   running it while a regression reads that directory produced 404 failures. The regression was
   right to fail rather than skip missing files. Do not run data generation concurrently with any
   consumer of `build/data`.
3. **Clocked vs combinational immediate assertions in Yosys formal (B15).** Clocked immediate
   assertions in Yosys 0.33 are checked through an extra flop, so they constrain the previous
   cycle's state. Invariants meant to make a proof inductive must be combinational assertions on the
   current state; after the change the set is 1-inductive instead of needing k=6.
4. **Variable part-selects can infer arithmetic (B10).** `fq[wp*FW +: FW]` made Yosys build
   multipliers and barrel shifters (2 MULT18X18D and 1673 LUT4 on ECP5 for a 3-entry FIFO). Explicit
   registers with a small mux fixed it. Reading the synthesis `stat` of each block, not only the
   top-level P&R summary, is what exposed it.
5. **Self-determined widths in concatenations and casts (B01–B03).** Sums inside `{...}`, size casts
   around `*`, and part-selects (always unsigned) are the usual places where SystemVerilog width and
   sign rules differ from intent. Directed extreme-register cases (all taps 0xFF) are needed to make
   such a wrap observable.
6. **Solver encoding and tool environment matter (B14, B18).** A z3 stall was an encoding issue
   (`--unroll` fixed it), not a hard problem; a venv on PATH broke SBY's interpreter. Bisect the tool
   flow before assuming the design is hard to prove, and kill whole process trees on timeout.
7. **Report an unfinished proof as unfinished (B17).** The abc pdr task never closed; it is reported
   with its status and the frame count reached, and the claim rests on the k-induction proof instead.
8. **Mutants that survive can be informative (B03).** `shift_logical` surviving led to the argument
   that P is never negative; equivalent mutants are documented with the reason, not silently dropped.

## Stretch 5: CCL chain demo (added after the freeze; ids C1–C5)

| # | Where | Symptom | Found by | Fix |
|---|---|---|---|---|
| C1 | rtl/ccl_blob.sv (timing) | First P&R of the chain (64 x 64, 255 labels) closed at 63.7 / 67.5 MHz on ECP5-85F: the label-table EBR output (5.6 ns clock-to-out, unregistered mode) fed the `parent == label` compare and the next read address in the same cycle (find loop). | `scripts/pnr_ccl.py` critical-path report. | Compare removed from the address path (a 1-clk S_FB state issues the next read): 66-72 MHz, still EBR -> logic -> state. Then every table read made 2-cycle (`tq <= tab_q`, nothing but a FF on the EBR output): 80.8 / 83.2 MHz with 602 FF at that point. Costs 2 extra clk per parent hop. The final numbers (after C2's narrower counters and the C6 / C7 changes) are in reports/ppa_ccl.md: 1,276 COMB, 578 FF, 2 DP16KD, 80.4 / 74.7 MHz on ECP5-85F (seeds 1 / 2; seed 2 misses 75 MHz by 0.3 MHz), 83.6 MHz on 25F. |
| C2 | formal/ccl_blob_fv.sv, rtl/ccl_blob.sv | BMC of the first formal model slowed to > 20 s per step at depth 24 (16-bit n_box / n_comp counters, 16-bit min-area compare, unconstrained cfg_h); a 2-line frame with a merge and its packet needs ~45 clk. | `make ccl_formal`. | n_box / n_comp sized to the label width and cfg_min_area saturated to CW + 1 bits in the RTL (behaviour unchanged: identical trailer words, re-verified by the regression); cfg_h / cfg_min_area assumed <= 3 in the formal wrapper; parameters MAX_W 3, MAX_H 2, MAX_LABELS 2 / 1. Gate: BMC depth 32. With these reductions abc pdr also proves the properties unbounded at 2 labels (256 s on an idle machine; it timed out at 420 s under CPU load), so the pdr result is reported, not gated (pdr limit 900 s). |
| C3 | formal/run_ccl_formal.py | `sby` (shebang `env python3`) failed with "No module named click" because the venv python is first on PATH under make (same root cause as B18). | First formal run. | The runner picks the first interpreter that can `import click` (sys.executable, python3 on PATH, /usr/bin/python3). |
| C4 | rtl/ccl_blob.sv (dead logic, documented) | The S_PF2 gate `u_q <= (pw != 0) ? lb_q : 0` can never select 0 (S_PF2 is reached only after a line end, which sets pw >= 1), so a mutant removing it would be equivalent. | Mutant review. | Kept as a cheap guard and not used as a mutant; noted here. |
| C5 | mk/ccl.mk | `make build/ccl/obj/harness` said "No rule": the harness targets are absolute paths ($(BUILD)). | Build. | Invoke through the phony targets (ccl_regress etc.); no rule change. |
| C6 | rtl/ccl_blob.sv, golden/ccl_ref.py | The up-right neighbour of a line's **last** pixel was never used (`ur_ok = !px_last && ...`), even when the previous line was longer: line 0 `. X`, line 1 `X` gave 2 components instead of 1. The golden copied the RTL choice, so the `ur_past_eol` mutant's "kill" was circular. | Independent review (repro on a MAX_W 5 build). | Both fixed: UR is used iff the previous line had column x+1 (< MAX_W), also on the EOL pixel (docs/spec.md §9.3). New independent check: golden vs scipy on 600 uneven / too-wide frames, zero-padded and cropped to MAX_W, 0 mismatches. Directed ragged cases added. Mutant `ur_cut_at_eol` (the old behaviour) is now killed against a golden that does not share the RTL's choice. |
| C7 | rtl/ccl_blob.sv | `cfg_h > MAX_H` was silently clamped: rows >= MAX_H were dropped without a flag (repro: MAX_H 4, cfg_h 6, blob in rows 4-5 -> n_box 0, flags 0). | Independent review. | Trailer bit 59 **too_tall** = cfg_h > MAX_H at SOF (golden, RTL, spec §9.5); directed frames (cfg_h 65 / 70), formal property P5 (shadowed per frame) and cover, mutants `tall_flag_never` / `tall_ge`. |
| C8 | rtl/dtof_ccl_chain.sv, tb/ccl/harness.cpp | A frame shorter than cfg_h is only emitted at the next SOF (truncated), and the last one never. With cfg_h = 0 (= MAX_H) behind the engine every frame came out one frame late and truncated. The engine path was tested only with single-frame cases and cfg_h = H. | Independent review. | Documented as normative (spec §9.3, chain header: cfg_h must be the H of the frame entering the CCL). Harness: register writes of frame k issued inside the main loop before frame k's SOF, and cfg_h switched when frame k's SOF depth word reaches the CCL. The 4 multiframe cases (W/H change per frame, incl. 1-pixel lines) now run through `dtof_ccl_chain`. New check "on time": exactly one untruncated packet per frame (CC2). |
| C9 | tb/ccl (coverage) | Mutants on the min-area saturation (needs cfg_min_area >= 8192), on the column-counter saturation (lines >= 128) and on several flag / state resets survived the regression. The 15-bit count saturation was unreachable in the 64 x 64 build. | Independent review (mut2.py). | Directed frames for min_area 4096..65535 and lines of 127..260 pixels. A second build (MAX_W 256, MAX_H 160) with a `big_sat` stimulus (components up to 40,960 px). 11 mutants added to the shipped set (incl. `count_no_saturate` on the big build): 33/33 killed, all by data mismatch. |
| C10 | docs | rtl/ccl_blob.sv and golden/ccl_ref.py cited docs/spec.md §9, which did not exist. | Independent review. | docs/spec.md §9 written (threshold, framing, uneven lines, labelling, overflow / truncated / too_wide / too_tall, record formats). |
| C11 | docs, reports/ppa_ccl.md | C1 quoted intermediate PPA numbers. The throughput text ("foreground 7-11 clk", ">= ~10 Mpixel/s", "4 clk per label" emission) ignored parent-chain hops and was wrong for new labels (4 clk) and emission (3 clk / label). | Independent review. | Corrected: background or new label 4, join 7, union 11, +3 per hop, +2 per EOL, emission 3 / label + 2. The worst case is bounded only by the label count (no path compression). The longest pixel period measured over the regression is reported (bitexact_ccl.md, seed 0). |
| C12 | formal | The union was quoted at both 37 and 45 clk. The `prove_ovf` task was defined but never run. Cover locations were reported by span start only. No union was reachable within the bound. Separately, the first version of the new too_tall property **failed at step 9**: the trailer of frame k can still be in the output register when frame k+1's SOF is accepted, so a shadow taken at SOF is wrong for that trailer (a modelling error in the wrapper, not an RTL bug). | Independent review; `make ccl_formal`. | `prove_ovf` removed; cover `src` = full span. The `reach_union` task (abc bmc3 on an RTL assertion `st != S_UPD2` that is expected to fail) gives the depth of the first union as a witness: step 29 (beyond the 32-step BMC only for the packet that follows it). abc pdr proves P1-P7 unbounded at 2 labels (329 s, 5,639-clause invariant; reported, not gated). The too_tall shadow keeps the previous frame's value while that trailer is pending. |
| C13 | scripts/summary.py, mk/ccl.mk | CC1 did not check the run count (runs = stimuli x seeds) or the JSON verdict; CC2 did not check case counts; CC6 only checked that the PNG existed. `ccl_mutants` did not depend on the stimuli; `ccl_formal` did not depend on venv / SBY. | Independent review. | CC1 checks pass_, runs = runs_expected = stimuli x seeds per category, and too_tall / saturation / uneven cross-check present. CC2 checks >= 69 cases, runs = 2 x cases, >= 4 multiframe cases, on time. CC6 checks the figure JSON (>= 2 cases, each with boxes, PNG not older than the JSON). `ccl_mutants: ccl_regress`, `ccl_formal: venv $(SBY)`. |
