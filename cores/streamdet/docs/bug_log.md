# Consolidated bug log

> Historical design notes. Earlier resource, clock and throughput measurements used a faulty signed clamp. They are invalid for this build. See [current verification](../PUBLIC_STATUS.md).

Every real defect found while building streamdet, merged from the four per-area logs. Those logs stay the detailed record:

* [bug_log_ml.md](bug_log_ml.md)
* [bug_log_conv.md](bug_log_conv.md)
* [bug_log_periph.md](bug_log_periph.md)
* [bug_log_system.md](bug_log_system.md), including #7–#14 from the independent review


The ID column points to the source entry (ML-n, CONV-n, PER-n, SYS-n). "Kind" is one of:

* **RTL**: a design bug.
* **RTL-perf / RTL-timing**: the function is correct, but throughput or Fmax is wrong.
* **model**: the analytic sizing model was wrong.
* **TB**: a testbench defect. These are listed because each one could have hidden or faked results.
* **tool / ML**: a flow or Python issue.

The point of this log is the "caught by" column. Before the review, every bug in this log had been caught by an automated check. The independent adversarial review (round 1) then found eight more defects (SYS-7…14) that none of the checks had seen. The most important one, SYS-7, was a **common-mode error** shared by the RTL and the golden model.

## Design (RTL) and model bugs

| ID | kind | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|---|
| PER-1 | RTL | `sd_peak` | every detection would have reported **class 0** | the middle-row side info `{cls,w,h}` is 24 bit, but `mid1/mid2` were 30 bit and `m_cls` was read from the zero-extension bits `[29:26]` | Verilator `-Wall` (WIDTHEXPAND), before the first simulation | `mid1/mid2` made 24 bit, `m_cls <= mid1[23:20]` |
| PER-2 | RTL-perf | `sd_fifo` | a DEPTH = 2 FIFO accepted only every 2nd clock: **half throughput**, which would have throttled the 100 %-utilised layers | registered RAM read without a bypass (write→read latency 2) plus count-based `s_ready` | the `full_rate_cycles` throughput check written for `test_sd_fifo` | bypass register into the output stage (`byp`), output = mux(`rq`, `bq`); now guarded for DEPTH 2/3/5/16 |
| PER-3 | model | `gen_rtl.fifo_depths` | at F=16 the measured L2 line-buffer peak (26) equalled the analytic bound with **zero margin** | the model assumed post-pool bursts at 2·T. L1 (fold 8 < T 16) computes the last row of each frame at its fold rate, so bursts arrive at 2·fold | `test_top_smoke` instrumentation (max `dcnt`) + handshake trace of the F=16 32×32 run | worst case 2·fold in `boundary_model`; depth L1→L2 at F=16 becomes 3 |
| PER-4 | model / doc | `docs/fifo_sizing.md §5` | the doc claimed ≤ 2 frames in flight; 3 were measured (F=4, 16×16) | fixed engine latency plus the peak flush ≈ one tiny frame | `test_top_smoke` (max `u_fi.level`) | formula changed to `1 + ceil(latency/frame_time)`; depth 8 was unaffected |
| CONV-4 | RTL-area | `sd_conv_core` | L4@F4 used 21.8k LUT4, 6.3k PFUMX, 2.7k L6MUX21 and 3 DSPs | `win[sg*GW +: GW]` with GW not a power of two (288) became a generic barrel shifter plus a `$mul` | per-module `synth_conv.sh` resource numbers | explicit NSG:1 AND-OR mux: 9.4k LUT4, 2 DSPs |
| CONV-5 | RTL-area | `sd_conv_mul4x8` | 65 LUT4 + 6 CCU2C + 12 PFUMX per int4×uint8 product | the four-term sum `(b0?x)+(b1?2x)+(b2?4x)−(b3?8x)` mapped to a `$macc` | per-module `synth_ecp5` stat | `lo + hi + b3`, two's-complement +1 as the carry-in: 40 LUT4 + 6 CCU2C; exhaustive 4096-pair check of both forms |
| SYS-1 | RTL-timing | `sd_peak` | first full P&R: **Fmax 14.7 MHz (F=16) / 19.1 MHz (F=4)** against a 50 MHz target | the 10-way argmax was a single-cycle loop: 9 serial 16-bit compare → mux stages (~60 ns) | nextpnr without `--timing-allow-fail` (exit 1), critical-path report | tournament argmax pipelined over the existing sequencer states (no extra cycles per cell); the tie → smallest-class rule is preserved by construction |
| SYS-2 | RTL-timing | `sd_in_stage` | F=4 at **43.9 MHz**; path CSR `img_w` → `W−1` → `col == W−1` → `err_now` → enables of the 32-bit counters (19.4 ns of routing) | geometry limits derived combinationally from CSR outputs inside the s_axis decode; counters enabled directly by the decode | P&R critical-path report | `wm1/hm1` registered locally (config is static while a frame is open); counter events registered first (`inc_*`, one clock of lag that is invisible over AXI-Lite) |
| SYS-3 | RTL-timing | `sd_peak` | F=16 near-critical: CSR `thresh` → 9 compares → `is_det` → enables of the output registers | the detection decision was computed and consumed in the same cycle | P&R critical-path report | THRESH registered locally; new state `S_EVP` registers `is_det` (+1 clock per cell, and the head delivers one cell per ≥ 256 clocks) |
| SYS-7 | RTL + contract + golden (**common mode**) | `sd_peak`/`sd_det_fmt`, `golden.det_beat`, contract §4.1/§4.4 | a 16×1016 frame: 18 of 37 detections carry the wrong `cell_y` (row 65 reported as row 1), **yet the bit-exact system test passes** | the contract allowed H ≤ 1023 (Hg ≤ 127) but `cell_y` is 6 bits; the RTL truncates and the golden masked with `& 0x3F` the same way; no run had H > 128 | **independent review round 1** (finding 1) | contract **16 ≤ H ≤ 512**; the CSR refuses IMG_H > 512 (SLVERR); golden `det_beat`/`footer_beat` **assert** every field fits instead of masking; new runs `tall_periodic` (H up to 512, `cell_y` 63) and `csr_safety`; mutant M17 |
| SYS-9 | RTL (robustness) | `sd_axil_csr` | one IMG_W write in the middle of a frame wedges the core until reset (busy stuck, 1 footer for 6 frames); W = 136 > MAX_W accepted (the line-buffer address wraps) | every layer derives its counters from `cfg_w/cfg_h`; "change only when idle" was a software obligation only | independent review round 1 (finding 3) | IMG_W/IMG_H writes refused with **SLVERR** (value kept) while `busy` (frame open, beat in the input slice, or FRAME_CNT ≠ FOOTER_CNT) or when illegal; cocotb `csr_size_protection`, system run `csr_safety`, mutants M16/M17 |
| SYS-10 | RTL (readback) | `sd_axil_csr` | IMG_W/IMG_H read back 16 bits but only [10:0] are used: reading 2064 said nothing about the 16 in use | register width ≠ used width, no range check | independent review round 1 (finding 9) | fixed by SYS-9: only legal values can be stored |
| SYS-11 | RTL (interface) | `sd_in_stage` | `s_axis_tready` depended combinationally on TUSER/TVALID: legal AXI, but a combinational path across the IP boundary | TREADY was decoded from the live input beat | independent review round 1 (finding 8) | 2-entry input register slice; `s_axis_tready = !sk_valid` (flip-flop); full rate, +1 clock latency; cocotb `in_stage_tready_registered` (50,192 probes), mutant M18 |

## Testbench defects (each could have faked a result)

| ID | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|
| PER-5 | `test_sd_maxpool2` | 392 bogus mismatches (0 output beats for every size but the first) | several sizes per test restarted the clock and left old coroutines running | the test itself ("beats_out = 0" is impossible) | `clock()` once per test, `reset()` per size, tasks cancelled |
| PER-6 | cocotb AXI-Lite master | could have issued a write twice | handshake sampled only on every other edge while VALID stayed high | code review before the first run | one-edge loop: drive after `RisingEdge`, sample in `ReadOnly` |
| PER-7 | `tb/sva/tb_sva_periph.sv` | a mutant that drops `m_valid` without `m_ready` was **not** detected | the random bench never back-pressured `sd_peak` | mutation test | bursty back-pressure phases; the mutant now fires `a_hold` |
| PER-8 | `tb_common` (cocotb 2.x) | exceptions | 1-bit signals return `Logic` (no `to_unsigned`); writes after `ReadOnly` | first runs | `u()/s()` helpers, no `ReadOnly` before returning |
| SYS-4 | `tb_top.cpp` | one extra random m_axis beat at cycle 0, every later beat shifted | outputs sampled during reset; with `--x-initial unique` the output valid register is random until the first reset edge | the harness itself (impossible beat at cycle 0) | no sampling while `rst_n = 0` |
| SYS-5 | `tb_top.cpp` | false deadlock timeout right after a long TREADY=0 burst | `last_progress` was not advanced while the harness itself held TREADY low | review while adding burst mode | watchdog suspended during harness-generated bursts |
| SYS-6 | `tb_top.cpp` | a beat-dropping mutant was reported as "deadlock" | missing beats make the harness wait forever, and the message did not say so | mutation run | the watchdog message reports m_axis / head / input progress; the final count check reports the loss |
| SYS-12 | `run_regress.py` vector cache | **latent false pass**: a change to `golden.py`, the stimulus data or THRESH would have been checked against stale expectations | the cache was keyed on the mtimes of only two inputs | independent review round 1 (finding 5) | cache key = SHA-256 over `make_vectors.py`, all of `python/streamdet/*.py`, the model npz + json, the stimulus files and the generator arguments |
| SYS-14 | `test_sd_in_stage.py` (new test) | the first version of `in_stage_tready_registered` reported 36 "combinational" TREADY changes on the new RTL | probes taken 1 ns apart after the falling edge crossed the next rising edge | the test itself (impossible for a flip-flop output) | probes in 100–200 ps steps inside the low phase: 0 changes |

## Tool / simulator / ML issues

| ID | symptom | root cause | caught by | fix |
|---|---|---|---|---|
| CONV-1 | Icarus at about 18 cycles/s on L2@F4 (looked hung) | one flat adder-tree vector driven by many assigns: O(N²) re-evaluation | cocotb `full` run, confirmed with a plain-Verilog TB | one generate-scope signal per tree node (now ~12k cycles/s) |
| CONV-2 | Verilator `UNOPTFLAT` (false combinational loop) | same flat vector | `verilator --lint-only -Wall` | same restructuring |
| CONV-3 | Yosys 0.33 "Can't decode value" for string parameters | `hierarchy -chparam` with strings | yosys check script | `chparam -set` before `hierarchy` |
| CONV-6 | nextpnr cannot place a single conv engine | more IO ports than package pins | `PNR=1 synth_conv.sh` | P&R wrapper with LFSR inputs and an XOR-reduced output |
| CONV-7 | lint `UNUSEDSIGNAL` | reserved q-ROM bits [15:6]; one extra DSP product bit | lint | one justified waiver; product narrowed to the exact 12 bits |
| ML-1 | `SyntaxError` | `global OUT_DIR` declared after its use as an argparse default | first import | `global` at the top of `main` |
| ML-2 | `onnx.checker` rejected graphs | output `value_info` without a shape | first `onnx_check` run | symbolic dims |
| ML-3 | validation passes would have shifted calibrated activation scales | the EMA observer was active in eval mode | code review before the first full training run | observe only when `training and not calibrated` |
| ML-4 | float32 fake-quant vs integer: only 88 % of int16 head values bit-identical | float32 accumulation and `s_in·s_w/s_out` vs `M0/2^s` | `evaluate.py` agreement section | evaluation-only float64 mode with the exported multipliers: 100 % bit-identical; both numbers are reported |
| ML-5 | dtype error in the float64 evaluation | inputs cast to float32 | crash | cast to the model's parameter dtype |
| ML-6 | training epochs 42 s → 350 s | not a bug: shared vCPUs with RTL simulations | per-epoch timing | documented |
| SYS-8 | a model with all-zero head weights (F1 = 0.0000) printed FAIL but `evaluate` exited 0, so `make all` passed | the gate result was only written to the report | independent review round 1 (finding 2) | `evaluate` exits 1 when integer F1 < 0.90 and the Makefile propagates it |

## Verification gaps found by the review (not defects, now measured)

| ID | gap | caught by | resolution |
|---|---|---|---|
| SYS-13 | latency gated at 128×128 only; at W = 16, F = 4 it is 39.94 lines | independent review round 1 (finding 4) | gate kept at 128×128 (the requirement); new runs `lat16`/`lat24` for both F report the small-width latency: W = 16, F = 4 max **39.95 lines, margin 3 clocks** (+1 clock from the SYS-11 slice), stated in `reports/latency.md` |
| review #6 | coverage holes: non-power-of-two widths, tall frames, fuzzed errors, frame_id wrap at system level, reset mid-frame, THRESH equal to a real score | independent review round 1 | promoted into the regression for both F (`oddw_*`, `tall_periodic`, `fuzz_s1..s3`, `wrap_*`, `reset_mid`, `thresh_eq`, `sva_fuzz`, `lat16/24`): 30 → **58 runs**, 0 mismatches (`reports/regression.md`) |
| review #7 | weak independent checks: only 4 system mutants; ONNX covered conv/pool but not requant | independent review round 1 | **18 mutants**, one per contract rule, all killed (`reports/mutation.md`); requant/ReLU/saturation in ONNX integer ops and the whole network as one ONNX graph, 0 mismatches (`reports/onnx_crosscheck.md` section R) |

## Independent review round 2 (found after the round-1 fixes)

| ID | symptom | root cause | caught by | fix |
|---|---|---|---|---|
| R2-N1 | a mutant with `busy = in_busy` (no FRAME_CNT ≠ FOOTER_CNT term) still passed every shipped test, although a size write 40 clocks after the last beat then corrupts the draining frame | no test wrote a CSR register inside the drain window | independent review round 2 | new `csr_safety` drain-window writes (1/10/40/200 clk after the last beat) + `csr_race` (−4..+4 clk around SOF), mutants M19–M21 |
| R2-N2 | with TVALID held through reset, 7 of 8 reset clocks completed an AXI-Stream handshake whose beat was dropped (same for AXI-Lite AW/W/AR) | the round-1 input slice made TREADY a flop that was 1 in reset | independent review round 2 | all READYs gated by `rst_n && rst_done`; harness `reset_hold` + mutants M23–M26 |
| R2-N3 | `mutate.sh` reported a mutant KILLED when the vectors were missing (exit code 2) | any non-zero exit counted as a kill | independent review round 2 | a kill needs a harness report with a failure reason; unmutated sanity run first; missing/stale vectors abort |
| R2-N4 | THRESH written between the last pixel of frame N and the next SOF still changed frame N's bottom grid rows | THRESH unprotected; the peak unit lags the input by ~30 lines | independent review round 2 | THRESH follows the busy/SLVERR rule; mutant M22 |
| R2-N6/N7 | `periph/run_all.sh` failed from a clean checkout; `run_periph.py` passed with an empty test selection | missing `mkdir -p build`; no zero-test check | independent review round 2 | fixed both |
| R2-N8 | `make dist` would have zipped 541 MB of untracked review scratch | zip of the working directory | independent review round 2 | `make dist` = `git archive HEAD` (refuses uncommitted tracked changes) |
| R2-N9 | committed README/demo report disagreed with HEAD's reports | no reproducibility check; wall-clock times inside tracked reports | independent review round 2 | wall-clock moved to untracked `build/`; `make check-clean` at the end of `make all` |

## Mutation tests (deliberate bugs, all reverted): proof that the checks bite

| level | mutant | result |
|---|---|---|
| system M1–M26 | one mutant per contract rule: NMS tie rules (later / earlier neighbour), requant rounding, formatter ignoring a full FIFO, line-buffer write-ahead (performance only), input stage (missing EOL, fill off by one, fill value, junk counting, mid-frame SOF dropped), argmax tie direction, `>` vs `>=` THRESH, 9-bit frame_id, det_count not cleared, DROPPED stuck at 0, CSR busy ignored, no H upper bound, input-slice overrun | **18 / 18 killed** (`reports/mutation.md`). Examples: M1 1030 m_axis mismatches; M2 8192 head-cell mismatches; M4 still bit-exact but killed by the zero-stall gate (9.0 M stall clocks); M16 killed on BRESP OKAY vs SLVERR |
| conv | requant without `+1` / wrong `px_sof` / fetch room check ignoring the same-clock pop | 265 mismatches / 72 mismatches / bubbles at fold 2 (2-of-3 rate) |
| periph | `sd_in_stage` counting junk while dropping / `sd_peak` left neighbour `<=` / `sd_peak` drops `m_valid` without `m_ready` | ERR counter mismatch / 1669, 239, 2299 beat mismatches / SVA `a_hold` |

## Lessons from debugging

1. **Simulation cannot see timing.** SYS-1…3 were functionally perfect. Only running P&R without `--timing-allow-fail` exposed them (14.7 → 60 MHz).
2. **Performance needs its own gate.** PER-2 and M4 give bit-exact data at the wrong speed. The zero-stall and full-rate checks are what catch them.
3. **An analytic model has to be checked against measurement.** PER-3 was found because the generator writes the expected maxima to `params.json` and the tests compare against them.
4. **Test the testbench.** PER-5/7, SYS-4/5/6 and SYS-12/14 would each have produced false passes or false failures. Mutation runs and the review are how they were found.
5. **A golden model shares your assumptions.** SYS-7 was bit-exact and wrong: the RTL and the golden model truncated `cell_y` the same way. The defences are an external oracle, assertions on the spec's own field ranges (the golden now asserts instead of masking), and an independent reviewer who reads the spec adversarially.

## Stretch: overlay

Defects found while adding the annotated video output (`--overlay`, [overlay.md](overlay.md)).

| ID | kind | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|---|
| OVL-1 | RTL | `sd_overlay` busy | first Verilator system run of `F4_ovl`: the three CSR writes right after reset (IMG_W, IMG_H, THRESH) answered **SLVERR**, THRESH stayed 0, 107 of 124 det beats mismatched, then the watchdog fired | `ovl_busy` included the row-bank clear that runs for MAX_W clocks after reset (state `P_INIT`), and the CSR refuses size/THRESH writes while busy | full-system harness (BRESP check + det beat compare) on the first run | `P_INIT` no longer counts as busy (it uses no frame state; frames arriving meanwhile simply wait) |
| OVL-2 | TB | `tb/cocotb/overlay` producer | the first bench version passed with 0 mismatches but reported `max prog 0` in most cases: `prog_rows` was never exercised | the producer handed over all records of a frame long before the pixels arrived, so every row was drawn via the end-of-frame record | the bench's own statistic (max `prog_rows` per case) | records are now paced by the pixel stream (grid row r after input row 8r+8+lag, random lag), progress raised with random delays; mutants O1/O2 prove the progress rule is exercised |
| OVL-3 | TB | `tb/cocotb/overlay` | second case of every test crashed ("setting a value during the ReadOnly phase") | `run_case` returned while still in ReadOnly and the next case drove inputs | cocotb error | step to the next RisingEdge before leaving `run_case` |
| OVL-4 | demo | `make_overlay_demo.py` | GIF box colours wrong (the pink class-9 box rendered light grey) although the RTL frames were exact | adaptive 64-colour GIF palette built from 4 sample frames | looking at the GIF | fixed GIF palette = the 10 class colours + caption colours + 241 grey levels (box colours exact) |
| OVL-5 | TB | `tb/cocotb/overlay` producer | config hmax8 (6,000-px delay line) hung in the 128×64 test (no output for > 10 min, Icarus) | the paced producer reported progress only for rows *before the next detection*: rows after the last detection of a frame completed only with the end-of-frame record, which waits for the whole frame's pixels (8,192 > 6,000 px of delay line) — a producer the real `sd_ovl_progress` would never be (it reports every row). Also scheduled progress updates were not applied while the producer waited for pixels. The RTL waited correctly (exactly the deadlock §4 of overlay.md sizes against) | the hung run | producer reports rows up to the end of the frame once their pixels are in; due updates applied every clock |
| OVL-6 | TB | `tb/verilator/tb_top.cpp` IDLE | mutant O1 (progress ignored) made the system harness run forever instead of failing | the IDLE command polls `STATUS.busy` until 0 without a limit, and the deadlock watchdog only runs while expected output is missing; with all beats out but `busy` stuck at 1 nothing ever fired (latent for the plain top too) | mutation run (hung sim) | busy poll bounded by the watchdog interval → failure "STATUS.busy still 1" |
| OVL-7 | TB (weak bench) | `tb/cocotb/overlay`, `mutate_ovl.py` | first mutation run: 3 of 12 mutants survived — O2 (progress rule off by one grid row), O6 (right clip `<` → `<=`), P1 (progress applied while a record still sits in the peak register) | O2: the producer handed the next row's records over right after the progress, the off-by-one window was never open; O6: the mutant run used a test subset without W = MAX_W, and no box ended exactly at the border; P1: the system mutant runs never had the det FIFO full at an end-of-row | `tb/verilator/mutate_ovl.py` | "slow peak" holds (up to 3,000 clocks) between a row's progress and the next row's records; "exact" detections whose outline lies exactly on / one pixel beyond each border; mutant unit runs use all tests; system mutants run `bp_s4` (m_axis_det held low in long bursts) — all 12 killed |

## Stretch 5: 320x240 + shapes

Defects found while generating and verifying the MAX_W = 320 top ([shapes.md](shapes.md)).

| ID | kind | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|---|
| S5-1 | RTL | `sd_peak` row memory | first Verilator run of `rtl/generated/F4_320` (8 frames 320x240, THRESH = -32768): every head cell bit-exact, but only 411 of 705 m_axis beats emitted (407 mismatches), then the deadlock watchdog | the 2-row cell memory had depth `2*MAX_WG` but is addressed `{row parity, col}` with a `clog2(MAX_WG)`-bit column: for a power-of-two MAX_WG (16 in every earlier top) both are identical, for MAX_WG = 40 the odd row lands at 64..103, outside the 80-entry array (latent since the first version; also seen while reading the RTL for MAX_W assumptions before the run) | full-system harness on the first 320-wide run | depth = `2 << clog2(MAX_WG)` (128 x 40 bit at MAX_WG = 40); identical memory for every power-of-two MAX_WG, so all earlier tops, proofs and reports are unchanged |

## Stretch 6: PCB defect inspection

Defects found while building the 2-channel PCB inspection top ([pcb.md](pcb.md)). No RTL defect was found: the
2-channel L1 (`sd_conv3x3` CIN = 2, SIMD = 2, PE = 2) and the 16-bit `sd_in_stage` were bit-exact on their first
system run (random 2-channel model, then the trained one); the parameterised `sd_in_stage` is formally equivalent
to the old module at PXW = 8 (yosys `equiv_induct`).

| ID | kind | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|---|
| S6-1 | data | `pcb.py` mousebite injection | first model: mousebite centre recall **0.06** (F1 0.12) on the test set, every other class 0.60–0.99 | bites of radius 0.7–1.4 px on traces ≥ 2.4 px, after blur σ ≤ 0.9, noise and the ±1.5 px misregistration, are often below what the int4 net (and a human) can separate from edge residue — the class was effectively unlearnable | per-class table of the first `eval_pcb` run (**test set**; the change was made after seeing it, which is disclosed in reports/pcb.md) | bite radius 0.9–1.6 px, traces ≥ 2.6 px; data regenerated, both models retrained (mousebite recall 0.30; still the weakest class). **Superseded in v2.1 (S6-4): re-decided on val, reverted** |
| S6-2 | tool | `train.py` under CPU contention | the first PCB training ran at 190–263 s per epoch (≈ 80 min for 20 epochs) while a 1-channel run with 2 threads on the same machine took 35 s | torch with 4 intra-op threads on 4 vCPUs that were shared with a concurrent clean-room `make all` (2 nextpnr + Verilator jobs): thread over-subscription | per-epoch timing in the training log | runs restarted with `--threads 2` (20–30 s per epoch); `make train-pcb` passes `--threads 2` |
| S6-3 | metric (latent) | `metrics.map50` | for a model with fewer than 10 classes the VOC mAP@0.5 would be under-reported (classes without GT counted as AP 0: ×7/10 for the PCB model), while the COCO part of `map_iou` already skipped them (`nanmean`) | `aps.append(... else 0.0)` + `np.mean` | code reading while writing `eval_pcb.py` (the PCB numbers never used the wrong mean: `ncls = 7` is passed explicitly) | classes without GT are NaN and left out of the mean; identical results for every earlier model (all 10 classes have GT) |
| S6-4 | protocol | PCB model selection (`pcb.py`, schedule, data split) | v2.0's PCB test numbers were not an unbiased estimate: the S6-1 generator change and the longer schedule were decided after reading per-class **test** results, and the test set was then regenerated with the changed generator | v2.0 only had a 400-pair val set used for THRESH; the diagnostic `eval_pcb` run read the test set and nothing stopped that | v2.1 research-integrity audit (disclosed in reports/pcb.md since v2.0) | re-split with per-pair seeds in disjoint ranges (train 1,000,000+i, val 2,000,000+i (1,000 pairs), test 3,000,000+i, hw 4,000,000+i; duplicate check) ; rules pre-registered; generator variant, epochs/checkpoint (`select_pcb`, `train.py --save-exact-ckpts`) and THRESH chosen on val only; `eval_pcb` refuses the test set without `--final` and logs every run in `build/pcb/test_eval_once.json`. Outcome: the enlargement failed the val rule (original small bites: val mousebite F1 0.378 with the 30-epoch schedule, S6-1's recall 0.06 was an under-training effect) and was reverted; val chose 45 epochs; single test run: centre F1 0.843 (v2.0: 0.817, different test set), test-only baseline 0.779; RTL regression 21/21, 0 mismatches |

## v2.2 part A: sub-cell offset head + packet v2

| id | kind | where | symptom | root cause | caught by | fix |
|---|---|---|---|---|---|---|
| V22-1 | testbench (could have faked / hidden a result) | `tb/verilator/run_ovl_regress.py` vector cache | first overlay regression after the v2.2 change: 22 of 36 runs failed with deadlock-watchdog / CSR DET_CNT mismatches, and the harness reported e.g. 51,200 head cells received vs **43,885** expected (= 614,400 / 14: an expectation file of 12-channel cells read as 14-channel cells) | `make_vec` reused `build/ovl_vec/<test>` whenever `exp_vid.bin` existed — no dependency check at all, so a new model, golden change or packet format kept the v2.1 expectations (the main regression has had a source/model cache key since review round 1, the overlay runner never got one). In the other direction the same bug could have let a broken RTL pass against stale-but-matching vectors after an RTL-only change of the expectation | the overlay regression itself (it failed loudly instead of passing) | cache key = hash of make_vectors.py, python/streamdet/*.py, model npz+json, stimulus data and the arguments, stored in `cache_key.txt`; `mutate_ovl.py` refuses missing or stale vectors with the same key |
| V22-2 | testbench (false failure) | `tb_top.cpp` IDLE busy poll | overlay run `F4 bp_s3_vid_stalled` (m_axis_vid TREADY held low in random 20k–200k-clock bursts): "STATUS.busy still 1 300000 clocks after all expected output" with 5,599 of 163,840 video beats still to come; 0 video / detection mismatches up to there; F=16 passed | the stuck-busy check (added for overlay mutant O1, OVL-6) counted 300,000 clocks from the start of the poll, although video beats were still being accepted and the harness itself was stalling TREADY; v2.2's delay line holds 4 more rows (9,600 px) at the end of the stream, which pushed this seed over the bound | the overlay regression | the bound now counts clocks without progress (`max(poll0, last_progress)`; video beats and harness-imposed bursts are progress); a genuinely stuck busy (O1) still has no progress and is still caught (overlay mutation re-run) |
