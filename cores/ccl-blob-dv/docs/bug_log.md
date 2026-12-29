# Bug log

Every entry is a real defect found during development, with the **first** method that caught it.
RTL bugs, testbench/checker bugs and spec gaps are all listed: a DV log that only shows RTL bugs hides how the
verification environment itself was debugged.

| ID | Kind | Title | First caught by |
|---|---|---|---|
| BUG-1 | RTL | run ymin/ymax wrong for runs ending at EOL | core unit regression vs golden model |
| BUG-2 | Checker | `a_scan_live` bound too small (2N) for scans that emit records | SVA itself (false fire on core unit run) |
| BUG-3 | Checker | `a_one_in_flight` counted markers leaving the FIFO instead of markers pushed | Verilator random run with TREADY back-pressure (`--bp`) |
| BUG-4 | Checker | `a_marker_le_start` compared downstream markers with core `frame_done`, which is 2 cycles later | Verilator volume run (`scripts/volume.py --quick`) |
| BUG-5 | Timing | 38 MHz first P&R: RAM-output -> logic -> RAM paths | nextpnr-ecp5 critical-path report |
| BUG-6 | Spec/TB | Expected framing marker for stray beats between frames (they are dropped, the next frame is valid) | volume script self-check |
| BUG-7 | Spec | "Merge-chain depth >= 4 unreachable" assumption was wrong (depth 4 and 5 constructed) | pyuvm coverage hill-climb on the model |
| BUG-8 | Dead logic | union followed by flush/scan branch in S_UN4 unreachable (union is impossible at EOL) | Verilator line coverage (2 unhit branches + unhit cover `c_eof_union`) |
| BUG-23 | Checker | rle_sva `a_pr_order` row tracker not reset on an abort (v2.1 RLE) | SVA itself (random malformed frames) |
| BUG-24 | TB | v2 harness read-back did not cover KERB_DRHO / KERB_DRHO_MIN (v2.1 item 2) | v2_regress register read-back |
| BUG-25 | Script / RTL reset values | kerb tuning rule applied to rounded metrics: reset values 75 / 250 / 50 broke the rule's own 0.992 floor (v2.1 item 2) | independent review (v2.1) |

## BUG-1: blob ymin/ymax wrong for runs ending at EOL
- **Caught by:** `tb/core/run_core.py` (cca_core alone vs golden model). First run: 213/300 frames mismatched while
  STALL_CYCLES matched on all 300 — so the control flow was right and only a data field was wrong.
- **Minimal repro:** 4x4 frame, single foreground pixel at (3,2) (last pixel of row 2): RTL reported ymin=ymax=3,
  model and OpenCV 2.
- **Root cause:** the run flush micro-op executes after the EOL accept cycle, where `y` has already been incremented;
  the flushed feature word used the live `y` register.
- **Fix:** latch `run_y` at run start; the feature word uses `run_y`.

## BUG-2: `a_scan_live` false failure
- **Caught by:** the assertion fired on the first SVA-enabled core run (no output mismatch).
- **Root cause:** the scan bound was 2*MAX_LABELS cycles, but each emitted blob adds 5 record beats; worst case is
  N + 5N + marker.
- **Fix:** bound = 6*MAX_LABELS + 16 cycles of non-back-pressured scanning.

## BUG-3: `a_one_in_flight` false failure under back-pressure
- **Caught by:** harness `--random 300 --seed 5 --bp 0.5` on the `ASSERT=1` build.
- **Root cause:** spec §2.1 lets the next SOF in as soon as the core has *pushed* the marker into the record FIFO;
  the checker counted markers *accepted downstream*, which can lag by a FIFO's worth.
- **Fix:** count `frame_done` (n_done) for the one-in-flight rule; downstream markers only bound from above.

## BUG-4: `a_marker_le_start` off-by-latency
- **Caught by:** first volume run with SVA: every chunk stopped on this assertion.
- **Root cause:** the marker can leave the FIFO 2 cycles before the registered `frame_done` pulse.
- **Fix:** `n_mark <= n_start && n_done <= n_start`.

## BUG-5: 38 MHz after first place & route (gate is 75 MHz)
- **Caught by:** nextpnr-ecp5 critical-path report.
- **Root cause:** ECP5 DP16KD clock-to-out is ~5.8 ns without the output register; several paths went RAM -> compare
  -> RAM address/data (FT merge, find chase, scanner decision, LB prefetch) plus a combinational handshake chain
  guard -> morph -> core.
- **Fix:** register slices between stages; registered RAM data before decisions; speculative find chase; registered
  FIFO flags. Each fix changed a micro-op cost, and spec §3.3 + the golden model were updated in the same change
  (STALL_CYCLES still equal on every frame). Result 82-83 MHz (see docs/design-decisions.md §4).

## BUG-6: stray-beat expectation
- **Caught by:** `scripts/volume.py` reported 5/20 malformed frames failing.
- **Root cause:** test expectation: stray non-SOF beats *between* frames are dropped by frame_guard and set
  STATUS.framing; no frame was accepted, so no framing marker exists and the following frame is valid.
- **Fix:** the volume script checks STATUS.framing and a correct frame for INJ_STRAY.

## BUG-7: chain depth >= 4 is reachable
- **Caught by:** the pyuvm coverage model (bins {0,1,2,3,>=4}); a hill-climbing search on the model found frames with
  find depth 4 (6x12) and 5 (7x14). The 300-image gate (max 3) and the plan's prototype (max 3) under-sampled.
- **Fix:** bins kept, constructions added to the sequence library; the DUT matches blobs and STALL_CYCLES on them.

## BUG-8: unreachable union->flush/scan branch
- **Caught by:** Verilator line coverage (cca_core S_UN4 `if (p_flush)`, `if (p_scan)` never taken) and the unhit
  cover `c_eof_union`.
- **Root cause:** C is outside the frame on an EOL pixel, so a union can never coincide with a run flush at EOL or
  with the frame end.
- **Fix:** removed the dead register `p_flush` and the branches; the cover became an assertion (`a_no_union_eol`).

## BUG-9: `make ppa` depended on the developer's shell (found by the clean-room run)
- **Caught by:** the clean-room `make all` (zip unpacked into an empty directory). It exited 0, but the log showed
  `awk: cannot open build/ppa/stat_xilinx.txt`. `reports/ppa.json` was not rewritten, so the closure table quietly
  used the copy shipped in the zip.
- **Root cause:** the `ppa` target ran `scripts/ppa.sh` without activating `.venv`, so `yowasp-yosys` was "command not
  found" (rc 127). Its stderr went to /dev/null and its exit code was ignored. In the dev tree it only worked because
  the venv was active in the shell.
- **Fix:** `ppa` activates the venv; the Xilinx step keeps stderr, retries once and exits 1 if no stat file exists;
  `yowasp-yosys` is pinned; `make all` writes `build/run_start.stamp` and `summarize.py --fresh-since` fails a row
  "Every report regenerated in this run" if any report is older than the stamp. Re-checked in the clean-room tree:
  23/23 PASS, stale: none.

## Label-recycling variant + iCE40 demo (stretch, docs/spec_rc.md)

## BUG-10: harness_rc compared ALLOCS on overflowed frames (checker bug)
- **Caught by:** `build/vl_rc_u4/harness --random` (deliberately undersized build, LABEL_CAP=2 < bound 3):
  156 errors "ALLOCS reg 2 != allocations 4".
- **Root cause:** the reference allocation count (`count_new_labels`) assumes every allocation succeeds; on an
  overflowed frame the refused allocations are (correctly) not counted by the RTL.
- **Fix:** ALLOCS is compared only for frames without the overflow flag (overflow is unreachable in builds sized to
  the bound; in undersized builds the flag itself is the contract).

## BUG-11: pre-abort record check applied to overflowed frames (checker bug)
- **Caught by:** the same undersized random run: "pre-abort record is not a blob of the frame" on a 6x8 frame that
  first overflowed and was then aborted (mid-frame SOF).
- **Root cause:** after a refused allocation the pixel is treated as background (flagged), so records streamed
  before the abort can legitimately be partial blobs; the inclusion check must not apply.
- **Fix:** the inclusion check runs only when the marker has no overflow flag.

## BUG-12: formal harness counted virtual-row pixels as accepted input (checker bug)
- **Caught by:** `abc bmc3` on `formal/rc/rc_bmc_frame.sby` within 13 steps; decoded with `yosys sim` (assertion
  `acc_pix == f_acc` of the R5 group) on a 1x1 frame.
- **Root cause:** the core's internal accept `acc` is also true for the pixels of the internal virtual row (end of
  frame flush), while `i_ready` is low; the harness assertion assumed `acc` == input handshake.
- **Fix:** `acc_pix == (f_acc && !f_vrow)`. Also found while setting up formal: replaying abc witnesses through
  smtbmc needs yices (absent) and the z3 replay did not finish a 14-step trace in 30 min, so counterexamples and
  cover witnesses are decoded with `yosys sim` instead (`formal/rc/collect_rc.py`).

## BUG-13: iCE40 timing miss in the VGA pattern generator (timing)
- **Caught by:** first nextpnr-ice40 run of `ice40_vga_top`: 23.75 MHz, FAIL at the 25.125 MHz pixel clock.
- **Root cause:** the hollow-diamond test |x-cx|+|y-cy| (two subtract/abs + add + two compares) and the luminance
  priority mux sat in one cycle behind the counters, plus the unregistered pattern-select buttons.
- **Fix:** one more pipeline stage in `vga_pattern` (shape tests registered, then the compare/luminance stage) and a
  frame-synchronous pattern-select register; all outputs moved together. After the fix: 28.9-29.4 MHz on 5 seeds (29.1-30.0 MHz in the final build).

## BUG-14: power-up reset never asserted on the iCE40 top (found in review before the first build)
- **Caught by:** review of `ice40_vga_top` against iCE40 flip-flop power-up behaviour (all FFs start at 0).
- **Root cause:** the first reset synchroniser shifted `!(pll_lock && btn_n)` into a register that powers up at 0,
  so `rst` would only ever be asserted by the button, never at configuration.
- **Fix:** shift in "ready" and assert reset while the register is not all ones (reset held for 3 clean cycles).

## BUG-15: verification-flow and documentation defects of the rc / iCE40 evidence (found by independent review)
No RTL bug; every item is a checker, flow or claim that said more than it measured.
- **Flow abort:** `scripts/code_coverage_rc.py` exited 1 on toggle < 90 % (87.42 %), so `make all` / `make rc` stopped
  at `rc_codecov` and never ran rc_formal, rc_mutation, ice40, figures or summary. **Fix:** the gate is line >= 98 %
  and every rc cover hit; toggle is reported against its 90 % target ("NOT MET" in the .md, JSON and summary row).
- **Formal depth too short:** `rc_bmc_w3` ("every frame <= 3x3") ran to depth 90, but the longest 3x3 frame
  (rows 101/101/101) takes 102 core cycles from reset and hands over its marker (end-of-frame check R4) at BMC step
  103 (measured over all 512 3x3 images with the 4/4/3 core TB; step = cycles + 1, confirmed by a fixed-image
  probe); 20/512 frames never reached R4. **Fix:** depth 110 -> PASS in 801 s. The docs now state the environment
  of the PASS tasks (valid input every cycle, no back-pressure, no aborts) and that LABEL_CAP = 3 makes "allocation
  never refused" tight only at W = 4, where the runs are UNKNOWN.
- **Silently uncompared frames:** `scripts/volume_rc.py` turned an unreadable / truncated result file into an empty
  result list, and frames with a marker count != 1 went only to the `fails` list, which was not part of the exit
  condition nor of the summary row; `scripts/ice40_sim.py` used `zip(fed, groups)`, dropping trailing frames without
  a marker. **Fix:** read errors, uncompared frames and markers without a frame are counted and fail the run;
  `stall_compared == frames - aborted malformed frames` (10,358 = 10,368 - 10) is asserted by the script and by
  the summary row; the iCE40 sim requires fed frames == marker groups and no beats after the last marker.
- **iCE40 FIFO peak misattributed:** `mon_fifo_peak` is latched at the pattern's frame end, two cycles after the
  status sample of that period, so status line p holds the peak of period p-1: the overflow of frame 1 in the blocks
  run was shown on frame 2, and the 510 start-up transient (free-list INIT for 512 cycles after reset) on frame 1.
  README quoted "FIFO peak 26" while the report said 510. **Fix:** period p reads line p+1; the start-up peak is
  reported separately; a 300-period moving-shapes run was added (301 frames, 0 drops, line stall max 70,
  steady-state FIFO peak 45, overlay 300/300).
- **Overclaims:** "any height / unbounded blobs" (the row counter is log2(MAX_W) bits: H <= MAX_W, at most 262,144
  blobs per 1024x1024 frame; new SVA `a_rc_height`); "machine-checked bound" (only max T+A+A is machine-checked,
  the RTL -> T+A+A link is a paper lemma); SVA "on every Verilator run" (not bound in the core unit TB or the iCE40
  sim); "core alone 26.4-26.9 MHz" (no producing script; P&R shows the critical path in the core closing at
  29.1-30.0 MHz); row-end pass "inside horizontal blanking" (up to 2 + 8*512 cycles at W = 1024);
  `live_bound_proof.py` said brute force W <= 8 but ran W <= 6 (now W <= 8: 5 and 6 at W = 7, 8, equal to the DP).

## v2.1 run-length 2 px/clk variant (docs/spec_rle.md)

## BUG-23: rle_sva `a_pr_order` not reset on an abort (checker bug)
- **Caught by:** the first random run with malformed frames on the SVA build (`harness_rle --random 2000 --malformed
  0.2`): `a_pr_order` fired on the first run of the frame after an aborted one; no output mismatch (the same run
  without SVA was exact).
- **Root cause:** the checker tracks the last run written in the current row and was reset only at a row end
  (S_EOR). An abort entry ends the frame without a row end, so the next frame's first run (x = 0) was compared with
  the aborted frame's last run.
- **Fix:** the row tracker is also reset while the core scans (frame end or abort). Every SVA run was repeated.

## BUG-24: v2 harness read-back did not cover the new kerb registers (testbench gap, v2.1 item 2)
- **Caught by:** `v2_regress.py` config group on the first item-2 run: "register read-back (got, want): 0x44 None,
  0x48 None". The harness (`tb/v2/harness_rimg.cpp`), the regression and the mutation runner read the register file
  only up to 0x40, so KERB_DRHO / KERB_DRHO_MIN were never read back (KERB_H at 0x40 was).
- **Fix:** read-back range extended to 0x48 in all three places; the RTL was correct.

## BUG-25: kerb reset values chosen with rounded metrics (tuning-script bug -> wrong RTL reset values, v2.1 item 2)
- **Caught by:** independent review of v2.1 (recomputing the selection from the counts in reports/v2/tune_kerb.json).
- **Root cause:** `scripts/v2_tune_kerb.py` checked the pre-registered rule (ground P >= 0.992, R >= 0.984, object
  recall >= the no-kerb value, all on dev seeds 1000..1019) against the report fields, which are rounded to 4
  decimals. The chosen setting KERB_H / KERB_DRHO / KERB_DRHO_MIN = 75 / 250 / 50 has dev ground precision
  356,588 / 359,470 = 0.991983 < 0.992; it qualified only because round(0.991983, 4) = 0.992. The documents said
  "the dev rule held on the dev seeds (P 0.992)", which was false at full precision. Those values went into the RTL
  reset values (rimg_regs, rimg_top), the model defaults and the spec.
- **Also found:** the two floors 0.992 / 0.984 are the v2.0 ground P / R on the TEST seeds 500..549. The parameters
  were evaluated on dev seeds only, but the thresholds carry test-set information; this is now stated wherever the
  tuning is described (not changed: any new threshold chosen now would be picked after seeing the results).
- **Fix:** the rule compares exact ratios (fractions of the integer counts); 39 of 73 settings qualify (was 40); the
  rerun sweep reproduces every row of the old one and picks 75 / 400 / 75 (dev P 0.992182, R 0.9961, cluster
  precision 0.7395). Reset values changed to 75 / 400 / 75 in rimg_regs.sv, rimg_top.sv, golden/rimg_model.py and
  docs/spec_v2.md. Test seeds (RTL == model): ground P 0.9909 (still below 0.992), R 0.9945, object recall 0.8904,
  cluster precision 0.6985 (was 0.7140 with the old values). Rerun: lint, regression, quality, demo, coverage, psi
  check, mutation, PPA (formal and core exhaustive cover cca_link_core only, unchanged).

## v2.0 LiDAR range-image front end (docs/spec_v2.md)

## BUG-16: dead old-run flush after a union in cca_link_core (dead logic)
- **Caught by:** v2 development (commit 79554c6). The register `p_fl1` (flush the previous run after a union) could
  never be 1 when it was used: a union needs a non-zero left label, i.e. a left link, so the current run continues
  and there is no old run to flush. Same pattern as BUG-8 in the v1 core.
- **Fix:** `p_fl1` removed; S_UN4 routes with a constant 0 for that flush (comment in the RTL). Model, SVA and the
  regression were rerun afterwards (0 mismatches).

## BUG-17: v2 sources cited a specification that did not exist (documentation defect)
- **Caught by:** review while resuming the interrupted v2 work: the RTL, model, golden and scripts cite
  `docs/spec_v2.md` sections 1-9, but the file had never been written.
- **Fix:** `docs/spec_v2.md` written from the RTL and the bit-exact model (stream formats, register map, ground and
  link rules, overflow behaviour, quality metric definitions); section numbers match the existing citations.

## BUG-18: three v2 stimulus gaps exposed by the mutation campaign (verification gap, no RTL bug)
- **Caught by:** the first full v2 mutation run (114 mutants): 7 survivors, of which 3 were not equivalent.
  - m25 (find-depth counter wraps instead of saturating): no test ever produced a find of >= 4 hops; the same
    branch (`f_dep == 3`) was the one unhit line of cca_link_core.
  - m102 (ground chain accepts d_rho == 0) and m107 (previous ground rho not updated): both differ from the RTL only
    on a ground-chain tie (same rho AND same z as the previous ground pixel), which no scene or boundary frame had.
- **Fix:** stress frame `deep_find4` (16 x 48 fully linked mask found by a model-level hill-climb search; it needs a
  4-hop find) and config frame `ground_tie_h0` (H_SENSOR = 0, ranges 1, 2, 2 on rings 0..2 of every third column),
  added to the regression and to the mutation suite. All three mutants are now killed; line coverage of the v2 RTL
  went from 99.61 % to 100 %. The other four survivors are argued equivalent in `mutation/equivalent_v2.md`.

## BUG-19: v2 formal free environment violated the AXI4-Stream source rule (checker bug)
- **Caught by:** the first run of `lk_bmc_free` / `lk_bmc_pix`: K4 (`d_valid` and data held under back-pressure)
  failed at step 3.
- **Root cause:** the harness drove `i_valid` freely every cycle. The core's per-pixel debug beat passes the input
  through (`d_valid = dbg_en && i_valid && !need_find`), so a source that withdraws a presented pixel makes the
  debug beat disappear. In rimg_top the source is rimg_fe, whose pipeline holds valid and data while the core is not
  ready, so the simulation SVA `a_lk_dbg_stable` never fired.
- **Fix:** assumption in `formal/v2/lk_formal.sv` (non-VALID_ONE builds): after `i_valid && !i_ready` the pixel stays
  valid and unchanged. The core's contract (docs/spec_v2.md) is an AXI4-Stream input; all v2 formal tasks were
  rerun with the new harness (the collector rejects results whose copied harness differs).

## BUG-20: v2 missed the 75 MHz ECP5 gate (timing)
- **Caught by:** the first `scripts/v2_ppa.sh` run: 62.7-67.6 MHz on the 5 seeds, every gate run failed.
- **Critical paths:** (1) the ground-chain recurrence in rimg_fe S5: z - z_g, absolute value, a 29-bit compare
  against rho*T - rho_g*T and the ground-state register update in one cycle; (2) the core's accept decision
  (`y != 0`, line-buffer label, cache compare -> need_find -> i_ready) reaching the front end's global clock enable
  combinationally; (3) inside the core, the union compare behind the link masking and the `y == COLS-1` compare
  behind the accept.
- **Fix:** (1) exact rewrite |z - z_g|*1024 <= rho*T - rho_g*T <=> P <= P_g && Q >= Q_g with P = z*1024 - rho*T,
  Q = z*1024 + rho*T; P, Q, the seed test and the z cap are computed in a new pipeline stage (SQ), so the loop is
  three parallel compares; (2) an `axis_skid` register slice between rimg_fe and cca_link_core; (3) union compare
  and lo/hi taken directly from the registers D and c_root (equal to the masked labels whenever a union happens),
  registered row flags `y_nz` / `y_last`, and the last column's wrap bit written while the pixel is presented
  (the source holds it until the accept). Behaviour is unchanged: bit-exact model untouched, regression, core
  exhaustive, formal and mutation rerun on the new RTL.

## BUG-21: rimg_fe did not reset the SQ-stage valid bit (RTL bug, introduced by the BUG-20 timing fix)
- **Caught by:** an independent adversarial review (reproducer `build/review_v2/rst_test.py`): a synchronous reset
  while pixels are in flight, followed by normal frames. The frame after the reset came out with 200 object-stream
  beats instead of 184, and every later frame was misaligned.
- **Root cause:** BUG-20 added the SQ stage (valid bit `vq`) between S4 and S5, but the reset branch of
  `rtl/v2/rimg_fe.sv` still cleared only v1..v8. A reset with a pixel in S4 left `vq = 1`, so one stale pixel
  entered the core after the reset; the core counts pixels, so every pixel of every later frame was shifted by one.
  No test applied reset anywhere except at time 0 (the harness had no mid-stream reset), so regression, exhaustive,
  formal (core only) and mutation could not see it.
- **Fix:** `vq <= 1'b0` in the reset branch. The other registers of rimg_fe, cca_link_core, rimg_top, rimg_regs and
  axis_skid were reviewed: every control register is reset; the unreset ones are data registers qualified by a
  reset valid bit, and the RAMs / line buffers that keep stale contents are only read at positions written earlier
  in the same frame (LB / lbuf from column 1 on, L0 / r0buf / wb in the wrap pass after column 0 / the last column
  was written, MT / FT entries at or below n_alloc, written at allocation).
- **New checks:** the harness takes `--rst KIND:A:B:R` triggers (reset during the pixels, a given number of cycles
  after a frame's last input beat, after N object or debug beats of a frame); regression group `reset` (16 frames,
  7 resets: during pixels early and late, with pixels in the front-end pipeline, during the wrap pass, during the
  parent-table dump, during the object records and during the footer, all under random back-pressure, one with the
  next frame's AXI4-Lite writes in flight). The phase each reset hit is checked from the abandoned frame's partial
  output; every frame after a reset is compared with the model and the BFS. On the pre-fix RTL the group fails
  (SVA `a_fe_ll_edge` fires; without SVA, 3 frames mismatch: object stream 232 vs 216 beats etc.); on the fixed
  RTL every frame is exact (the 8 frames after a reset and the one before the first). Mutants m131 (vq not reset)
  and m132 (v5 not reset) are killed by it (top_model, top_golden and SVA columns), m85 (core ring counter not reset)
  by the top columns. Group `midcfg` (register writes while the previous frame is in flight, partial WSTRB, W1C)
  was added at the same time.
  The SVA shadow MT (tb/sva/rimg_core_sva.sv) now mirrors every MT write, also in a reset cycle (the RAM has no
  reset either).

## BUG-22: after BUG-21 the ECP5 75 MHz gate failed on one seed (timing)
- **Caught by:** the PPA rerun required after BUG-21: seeds 1-5 gave 77.53 / 80.08 / **72.64** / 80.38 / 75.91 MHz;
  seed 3 failed the 75 MHz gate (the 5 seeds had given 79.76-82.08 MHz before; the one-line reset change perturbed
  synthesis / placement, the logic on the failing path was unchanged).
- **Critical path:** in cca_link_core, line-buffer label `lb_q` -> `raw_u` -> link masking -> the label mux `lf` ->
  `lf == 0` -> clock enable of the 32-bit `dropped` counter (and `run_act`, `p_fl2`, the flush routing, which also
  used `lf != 0`).
- **Fix (behaviour unchanged):** for an obstacle, `lf == 0` exactly when the pixel needs a new label and none is left
  (union / left / up always give a non-zero label, `nxt` cannot wrap when `!full`), so `drop = need_alloc && full`
  and `lf_nz = i_obst && !drop` replace every `lf == 0` / `lf != 0` test. The next-worst path was then the flush
  merge (`fl_two` -> operand mux -> 32-bit adders -> FT write data); the flush operand is now registered in S_FL2
  (`fl_b`), a cycle in which `run`, `fb` and `fl_two` cannot change. Same cycle counts, bit-exact model untouched.
  Scratch P&R of the two steps: 76.31-79.64 MHz (first step only), 81.65-85.34 MHz (both); cost +465 LUT4,
  +238 FF. Everything was rerun on the final RTL (regression, core exhaustive, quality, demo, coverage, all formal
  tasks, mutation with m86 / m87 for the new logic and updated patterns for m50 / m53 / m54 / m56 / m58, PPA).
