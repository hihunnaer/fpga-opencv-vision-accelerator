# Bug log

## RTL (Variant A)

Honest summary: no functional RTL bug survived to simulation. The first Verilator run of the
one-shot suite, Net-M and Net-W was bit-exact and PERF_LAYER matched `compiler/cycle_model.py`
everywhere. The entries below are the defects that were found, and which check caught each
one. To show the checks can fail, two deliberate mutations were run (entries M1, M2).

| # | where | what | caught by |
|---|-------|------|-----------|
| 1 | rtl/ppu.sv stage 2 | partial product `xl*Mh` (u17 x u14, up to 2^31-1) was declared `signed [30:0]`, so bit 30 would have been read as a sign bit and corrupted `mid` for large x/M | self-review while writing the PPU, before the first compile (the PPU cocotb test would also have caught it: category 6 drives M = 2^31-1) |
| 2 | rtl/sequencer.sv | `res_start` driven both from the `always_comb` block and by a continuous assign (a multi-driver left over from refactoring) | self-review before the first lint |
| 3 | rtl/sequencer.sv | descriptor Cout taken as a 12-bit slice into an 8-bit register (`[55:44]`); harmless for Cout <= 255 but sloppy | `verilator --lint-only -Wall` (WIDTHTRUNC) |
| 4 | rtl/ppu.sv | sign-extension widths of `mid3` / `mid3 << 17` relied on context-determined extension (correct, but implicit) | `verilator -Wall` (WIDTHEXPAND); made explicit |
| 5 | rtl/pnr_wrapper.sv | output fold vector width mismatch (148 vs 144 bits) | `verilator -Wall` (WIDTHTRUNC) |
| 6 | tb/verilator/npu_sim.cpp | `--dump-pe` sampled only inside the stream loop, so clocks spent in AXI polling were missing from the dump (holes at rel. cycles 16-17) | continuity check of the dump file |
| 7 | tb/verilator/npu_sim.cpp | register self-test expected PERF_LAYER to survive SOFT_RESET (spec: SOFT_RESET resets counters) | the self-test itself; expectation fixed, value now checked before and after the reset |
| 8 | tb/cocotb | cocotb 2.x returns `Logic` (no `.to_unsigned()`) for 1-bit handles | first cocotb run (AttributeError) |
| 9 | tb/gen_oneshot.py (integrator side, NOT fixed by me) | 6 of 240 generated FC tests (test_0043, 0047, 0055, 0127, 0147, 0171) need 4160..9216 WSRAM words, above the 4096-word WSRAM: the generator bounds H*W*Cin <= 2047 but not NT*KT*8 <= 4096. Loading them wraps MEM_ADDR and overwrites weights | one-shot suite (6 data failures, all FC with WSRAM > 4096 words); the harness now reports such tests as `invalid_skipped` instead of failing them |

Sensitivity checks (mutations, reverted afterwards):

| # | mutation | result |
|---|----------|--------|
| M1 | PPU RDPOT round-up compare `rem > thr` -> `rem >= thr` | cocotb PPU test: 77 mismatches in 16k vectors (all exact .5 ties) |
| M2 | sequencer KT_MIN 8 -> 7 (swap before the 8th shadow row is written) | one-shot suite: 41 data / 62 perf failures; Net-M: 100/100 logit mismatches, perf mismatch |

## Python side (data, compiler, reports)

| # | where | what | caught by |
|---|-------|------|-----------|
| P1 | scripts/prepare_data.py | the npm `mnist@1.1.0` digit files store one flat list of 784*n floats, not a list of 784-vectors; the loader assumed 2-D | `assert v.shape[1] == 784` (IndexError on first run) |
| P2 | compiler/emit.py `pack_desc` | descriptor fields arriving as NumPy int32 overflowed when shifted to bit 32+ (`Cin << 32`), which would silently corrupt descriptors under other dtype rules | OverflowError on the first compile; all fields are now cast to Python int |
| P3 | tb/gen_oneshot.py | random FC tests bounded H*W*Cin but not the weight image NT*KT*8 <= 4096 words; 6/240 tests overflowed WSRAM (see RTL #9) | Verilator one-shot suite (6 data failures); generator now rejects them, harness flags `invalid_skipped`, summary gate requires 0 skipped |
| P4 | scripts/figures.py waterfall | the last K-tile's issue cycles are counted by both PERF_MAC_ACTIVE and PERF_PPU, so the stacked bar exceeded the layer total | visual check of docs/img/waterfall.png (stack above the RTL tick) |
| P5 | scripts/xilinx_estimate.py | yowasp-yosys 0.71 prints a hierarchical `stat` with a different layout than 0.33; the parser returned 0 LUT / 0 DSP | the produced table showed zeros; now `-flatten` + new regex |

## RTL (Variant B)

Systolic array `rtl/mac_array_b.sv`, selected with `ARRAY_VARIANT=1` / `-DNPU_ARRAY_VARIANT=1` /
`make -f mk/rtl.mk ... VARIANT=B`. No functional bug reached the system-level simulation: the first
Verilator runs of the one-shot suites and of Net-M/Net-W for B had 0 data and 0 perf mismatches.
These defects were found on the way, with the check that caught each:

| # | where | what | caught by |
|---|-------|------|-----------|
| B1 | rtl/mac_array_b.sv (input skew / output de-skew chains) | the stage-0 / stage-k cases were a procedural `if (k == 0) ... else ...` inside the generate loop, so the dead `else` arm still had a select at stage index -1 (`sk[255:248]` of a 224-bit vector, `dsk[1023:1004]` of a 560-bit vector). It had no effect on function, but it was an out-of-range select. Changed to a generate-`if` so that the arm is not elaborated | `verilator --lint-only -Wall` (SELRANGE), first `make lint VARIANT=B` |
| B2 | mk/rtl.mk | the new build dir `build/verilator_b/obj` did not exist, so `verilator --Mdir` failed with "Cannot write ...Syms.cpp" (the A dir existed from earlier runs, so this had never shown up). Added `mkdir -p` to the sim and coverage build rules | first `make sim-build VARIANT=B` |
| B3 | mk/rtl.mk / Variant A QoR | the first version read both `mac_array_a.sv` and `mac_array_b.sv` for every variant. Yosys removes the unused module, but reading it still perturbed ABC: Variant A npu_top came out at 8,886 LUT4 instead of 8,495 (FF/CCU2C/MULT unchanged). Now only the selected array file is read. All tools accept a missing module in an unselected generate branch (checked with Verilator lint, Icarus and Yosys). Variant A's source list is now identical to the original | A/B synthesis comparison against the stored A report |

Sensitivity check (mutation, reverted afterwards):

| # | mutation | result |
|---|----------|--------|
| MB1 | swap not following the wavefront: every PE takes its swap from tap 0 (`pe_sw = w_swap`) instead of tap r+c | cocotb `array_b`: `test_random_and_swap_order` FAIL; `gemm_b`: FAIL (2 of 3 unit tests failed) |

## Review round 1 fixes

These fixes answer `build/review/review_1.md`, findings #1 (harness part), #2, #6, #7 and #8 (spec only),
plus the busy-read mutant. Mutants are in `build/fix/mutate.sh`, with results in `build/fix/mutate.log`.
The script mutates a copy of `rtl/` under `build/fix/mut/` and runs the REGTEST that every
`npu_sim` invocation runs. All 9 mutants are now caught. Before this round, 3 of the 3 interface
mutants survived.

| # | where | what | caught by |
|---|-------|------|-----------|
| R1 | rtl/img_loader.sv | **SOF inside a frame was ignored.** A frame short by one row was completed by the first row of the next frame (SOF pixel included), the spliced image was classified with no error, and the rest of the next frame was dropped. Now an SOF in a frame sets error code 1 and restarts the frame at that pixel (spec §6) | review #2 (scenario analysis). Now covered by REGTEST `framing[SOF-mid-frame]`, `framing[short-frame-then-SOF]` and `framing[SOF-after-row0]`. Mutants `resync_no_error`, `resync_no_restart` and `original_img_loader` are caught |
| R2 | rtl/img_loader.sv (first version of the R1 fix) | on resync, `y` was only updated on a row end. An SOF pixel that arrived with `y > 0` left the old row index in `y`, so the restarted frame finished early. The final rows were never written, and the pool ran on stale bank-A data | the new REGTEST `framing[short-frame-then-SOF]` (3 wrong pooled words). `framing[SOF-mid-frame]` passed only because bank A still held the same frame from the previous case, so bank A is now poisoned before each case. Mutant `resync_y_not_cleared` is caught |
| R3 | tb/verilator/npu_sim.cpp | no test drove pixels before SOF, a missing TLAST, a mid-frame SOF or a short frame. Mutants `sof_ignored` and `tlast_missing_undetected` passed the whole suite | review mutation table. Now checked by REGTEST `framing[drop-before-SOF / missing-TLAST / early-TLAST]`, which checks the error flag/code and the pooled frame content |
| R4 | tb/verilator/npu_sim.cpp | busy-window error tested only for a write and a read together, against one shared flag. Mutant `busy_rd_err_dropped` (no error 2 on a busy READ) survived. The RTL behaviour was correct | review mutation table. Now separate checks: busy write gives error 2 and MEM_ADDR held; busy read gives error 2, RDATA0 = 0 and MEM_ADDR held. `busy_rd_err_dropped` and `busy_wr_err_dropped` are caught |
| R5 | tb/verilator/npu_sim.cpp | `cycles: null` or a missing `cycles` in meta.json skipped the perf comparison, so a broken cycle model passed vacuously | review #1 (`mut/nullperf`). It is now a perf FAIL in the program flow and the one-shot flow (`perf_model_missing`). The program flow also requires `perf_compared == perf_checks * num_layers`. Checked with `build/fix/neg/{nullperf,misscyc,prog_nullcyc}`: RESULT FAIL |
| R6 | tb/verilator/npu_sim.cpp | an empty `--oneshot-tests` directory gave RESULT PASS. Missing readback files were skipped silently. A missing or short `images.bin` / `expected.bin` led to out-of-bounds reads | review #6. Now: 0 tests = FAIL, a missing readback file = FAIL (`readback_missing`), and a missing or short program file = exit 2 with a message. Checked with `build/fix/neg/{empty,prog_rbmiss,prog_shortexp,prog_noimg}` |
| R7 | tb/verilator/npu_sim.cpp | one-shot dst bank not poisoned, so a missing write could match stale data. The "next image is held" comment was wrong | review #6. The dst words are now poisoned with 0xA5 before each test, and the comment is corrected |

Other harness additions:
- `--burst-stall N` holds `m_axis_res` TREADY low for 1..N cycles while the next image is offered
  back to back. An image beat accepted while `ce = 0` counts as `stall_violations` and fails the
  run.
- `rtl_variant` is now in the result JSON (`--variant TAG`, or the compile-time `NPU_SIM_VARIANT`).
- REGTEST now loads a frame after SOFT_RESET in mid-frame, to show that the loader restarted
  cleanly.

The SOFT_RESET packet-drop behaviour (review #8) is documented in spec §7. The RTL is unchanged.

## Timing closure

Goal: every nextpnr seed passes 50 MHz with margin (seed 3 used to place at ~41 MHz and not
converge in router1). Changes: issue register (stage I) between the sequencer and the RAMs, a
pool read-data register, the PPU RDPOT mask/threshold precomputed one stage earlier, and a
registered core reset. Cycle model: D_ISSUE 2 -> 3, WRITE_LAT 16 / 28 -> 17 / 29, POOL_LAT 2 -> 4.
No functional bug reached simulation: the first Verilator runs after each change were bit-exact
with 0 perf mismatches. These were found on the way:

| # | where | what | caught by |
|---|-------|------|-----------|
| T1 | mk/rtl.mk | `build/oneshot_big[_b]/test_0000/meta.json` had no prerequisites, so after a cycle-model change the 9 big one-shot tests kept the old expected PERF_LAYER cycles (stale meta) and would have failed as perf mismatches (or, worse, a stale run would have kept passing on stale RTL). The rule now depends on `compiler/cycle_model.py` | review of the regeneration path before the first re-run (dirs deleted by hand for that run) |
| T2 | rtl/npu_top.sv (registered reset, first draft) | registering `rst \|\| soft_reset` moves the FSM reset one cycle after the CTRL write. In that cycle the old state is still live: the result unit could emit one more beat (even TLAST) of a packet that spec §7 says is dropped, the loader could accept (and then discard) an image beat, and S_DONE could set the sticky DONE. Masked with `crst`: TVALID/TLAST, the loader's `active` and DONE/ERROR set | design review of the spec §6/§7 SOFT_RESET rules. (Correction, review round 2: no REGTEST exercised these masks at the time, and BUSY / the memory window were not masked; see V1, V2 below) |
| T3 | rtl/npu_top.sv (per-bank ASRAM raddr) | two identical `src_raddr` registers (bank A / bank B) would be merged by yosys `opt_merge` into one, which removes the per-bank split. They now load under different enables (`src_bank` / `!src_bank`) | synthesis netlist review |
| T4 | tb/verilator/npu_sim.cpp | the REGTEST hard-codes the 2x2 pool layer as `F 4 + 4 reads + 2 = 10` cycles; it is now `+ POOL_LAT 4 = 12`. (The program and one-shot checks read the model from meta.json, only this self-test had a literal) | REGTEST failure expected on the first run; updated together with the model |

Critical paths seen on the way (seed 1, 50 MHz, routed):
* before: 14.8 ns, `u_seq.cg` -> im2col adder -> ASRAM raddr mux -> BRAM (67.8 MHz).
* after stage I: 15.4 ns, ASRAM DOB (5.8 ns clock-to-out) -> bank mux -> 8-bit pool compare -> `pmax` (64.9 MHz).
  Fixed with the pool read-data register (POOL_LAT +1 more).
* after the pool register: 13.9 ns, PPU stage 6 `rs5` -> `(1 << rs) - 1` -> `+ (h < 0)` -> compare -> `inc6` (72.1 MHz).
  Fixed by registering the mask, `mask >> 1` and `(mask >> 1) + 1` from `rs4` (no latency change).

## Review round 2 fixes

Source: `build/review/review_2.md` (M1, M2, m1). Mutant copies and logs: `build/fix2/`
(`build.sh NAME RTLDIR` builds `build/fix2/NAME/npu_sim`, Variant B; `NAME/regtest.log`).

| # | where | what | caught by |
|---|-------|------|-----------|
| V1 | rtl/axil_regs.sv | **(review M1) a host access right after SOFT_RESET saw the stale core.** `crst` is registered, so in the cycle after the `soft_reset` pulse the sequencer still held its old state and BUSY = 1. A MEM_WDATA0 write issued as the next AXI transaction after the CTRL write's B response was dropped with error 2, a MEM_RDATA0 read returned 0, STATUS read BUSY = 1. Fix: AWREADY/WREADY/ARREADY are held low in the `soft_reset` cycle and the following (`crst`) cycle (`rst_quiet = soft_reset \|\| sr_hold`). AXI-legal (formal `axil.sby` bmc + prove PASS, harness unchanged); costs 1-2 AXI cycles after a SOFT_RESET only, no core cycle | new REGTEST `soft-reset (a)`: `CTRL=1; CTRL=2; WDATA0` then STATUS / MEM_ADDR / readback, `CTRL=1; CTRL=2; RDATA0/1`, STATUS right after reset, and a STATUS read overlapping the B cycle. Shipped RTL: 7 failures. Reviewer `rv_tb` T4 now prints `err=0`, `0x5a5a1234 landed` (`build/fix2/rv/rv_tb.log`) |
| V2 | tb/verilator/npu_sim.cpp | **(review M2) the `crst` masking was untested**: removing all masks passed the whole suite. T2 above claimed a packet-drop REGTEST that did not exist | new REGTEST `soft-reset (b)`: SOFT_RESET with an image beat held on TVALID (idle and mid-frame loader), no beat accepted after the B cycle, then a clean frame; `soft-reset (c)`: a 1-pixel FC -> RESULT program (10 classes, 11-beat packet), SOFT_RESET (CTRL=3) after 3, 8 and 9 beats with TREADY = 1: no TVALID/TLAST after the B cycle, exactly 2 beats in the AW/B cycles, DONE = 0, IMG_COUNT = 0, then the next image's packet is complete and bit-exact (expected logits computed in the harness from spec §1) |
| V3 | rtl/axil_regs.sv, docs/spec.md §7 | **(review m1) `CTRL = SOFT_RESET \| ONESHOT` was undefined** (spec said ONESHOT takes the value of the write; the RTL lost it because `crst` reset the FSM one cycle after it started). Now defined: SOFT_RESET takes precedence and ONESHOT in the same write is ignored; the RTL gates the pulse (`oneshot <= wdata[3] && !wdata[1]`). Spec §7 also states the post-reset contract (from the cycle after the reset's BVALID: AXI sees the reset state, no result TVALID/TLAST, no image beat, no DONE/ERROR from the old inference) | REGTEST `soft-reset (d)`: `CTRL=0xA` gives BUSY 0, DONE 0, PERF_LAYER0 0; control `CTRL=0x8` gives DONE 1 and an 11-beat packet |

Mutants (Variant B, REGTEST only; each also changes nothing else):

| mutant | change | REGTEST |
|--------|--------|---------|
| shipped | review-2 RTL (no AXI hold) | FAIL, 7 (soft-reset (a)) |
| m_hold | `rst_quiet = 0` | FAIL, 7 |
| m_holdcrst | hold only in the `soft_reset` cycle | FAIL, 7 |
| m_holdsr | hold only in the `crst` cycle | FAIL, 1 (STATUS read overlapping B) |
| m_tvalid | no `!crst` on TVALID | FAIL, 2 ((c) cut 3, cut 8) |
| m_tlast | no `!crst` on TLAST | FAIL, 1 ((c) cut 8) |
| m_ldact | no `!crst` on the loader `active` | FAIL, 2 ((b) idle, mid-frame) |
| m_done | no `!crst` on DONE set | FAIL, 1 ((c) cut 9) |
| m_allmask | all four masks removed (review `rtl_m1`) | FAIL, 6 |
| m_err | no `!crst` on ERROR set | PASS: equivalent mutant. `ld_err` needs an accepted beat, which needs `active`, which is already masked. Kept as a guard |
| m_oneshot | ONESHOT not gated by SOFT_RESET | PASS: equivalent at the ports. The pulse moves the FSM to S_F0A in the `crst` cycle, which resets it; with V1 no AXI access can see that cycle. The gate makes the precedence explicit instead of relying on that |

## Stretch: tap packing

conv1 (Cin = 1) packed into 2 words per output pixel by the image loader (descriptor 0 bit 10,
`rtl/img_loader.sv`, `rtl/sequencer.sv` `is_pk`, `compiler/emit.py` `can_pack_taps` /
`pack_taps_image` / packed `weight_tiles`, `compiler/tiled_exec.py`, `compiler/cycle_model.py`).
Measured on Variant B (PERF_LAYER == model on every checked inference):

| | before | after |
|---|---|---|
| Net-M conv1 | 7,097 | **1,609** (model 1,609) |
| Net-M total | 16,367 | **10,879** |
| Net-W total | 13,527 | **8,039** |

Issues found while bringing it up:

| # | where | what |
|---|---|---|
| T1 | tb/verilator/npu_sim.cpp | the new packed REGTEST first ran right after `framing_tests` and left a packed descriptor 0 in DESC; the later `after-SOFT_RESET` framing cases (which reuse the 4x4 MAXPOOL program) then failed (8 failures). The packed tests now run last. Not an RTL bug |
| T2 | rtl/img_loader.sv | design rule: TREADY is not raised in the final write cycle of the frame's last pixel (`can_take = !emit \|\| (efin && !plast)`), so the next frame's SOF can never be accepted in the DONE cycle |

New tests: 40 packed one-shot layers in `build/oneshot*` (H, W 1..16, VALID/SAME, Cout 1..32, perf
checked), and REGTEST `PACKED_TAP_TESTS` (73 streamed frames through a packed identity conv that
exposes every tap word: 11 edge shapes incl. 1x1, 1x16, 16x1, VALID 3x3 and W = 64; 40 random frames
H, W 1..16 with 0-70% TVALID gaps; per pad mode drop-before-SOF, SOF mid-frame at 7 positions, missing
TLAST, early TLAST, short frame then SOF). Net-M / Net-W: 0 mismatches vs int_ref and vs TFLite REF.

Area / timing (Variant B): synth_ecp5 LUT4 7,772 → 8,280 (+508), FF 14,492 → 14,610 (+118),
TRELLIS_DPR16X4 32 → 48 (the two 64 x 8 b line buffers). nextpnr 50 MHz gate still PASS on seeds
1/2/3 at 71.4 / 59.7 / 71.0 MHz (v1.1: 66.9 / 73.1 / 71.5); seed 2's critical path is now in the loader
(`ey` -> output-select compares). Line coverage 99.04% (618/624, `img_loader.sv` 74/74).
Not re-run: `make xilinx`, `make docs` (figures, `reports/cycles_per_layer.csv` still show v1.1).

## Integration after tap packing

| # | where | what | caught by |
|---|-------|------|-----------|
| I1 | scripts/figures.py `utilization()` | the packed conv1 descriptor carries Cin = 9 (taps), and the useful-MAC count multiplied it by 3x3 again, reporting 138% overall MAC utilization | sanity check of reports/utilization.md after the v1.2 clean-room run (> 100% is impossible); now uses the `packed` flag from meta.json: conv1 54.8%, Net-M 73.4% |

## Stretch: COLS sweep

Branch `cols-sweep`: COLS = 4 / 8 / 16 output-channel lanes (array, PPU, ACC, WSRAM word, PSRAM
entries per N-tile, result path) with ROWS = 8. Results: `reports/cols_sweep.md`.

| # | where | what | caught by |
|---|-------|------|-----------|
| C1 | synthesis, COLS = 16 | the all-DSP netlist needs 193 MULT18X18D (128 array + 64 PPU + 1); the LFE5U-85F has 156, so it cannot be placed | `stat` of the first COLS = 16 `synth_ecp5` run. Fix: `mac_array_b` parameter `DSP_COLS = 8`, columns ≥ 8 multiply with a LUT shift-add tree (129 DSP, LUT4 12,516 → 23,081; all-DSP stat kept in `reports/cols_sweep/synth_pnr_wrapper_c16_alldsp.log`). COLS ≤ 8 elaborates the original `*` |
| C2 | regression order | the first COLS = 16 regression (all green) ran a simulator built before C1, i.e. not the RTL that was placed | timestamp check of `build/verilator_b_c16/npu_sim` vs `rtl/mac_array_b.sv`; the full COLS = 16 regression was re-run on the LUT-multiplier RTL (green, `build/regress_c16.log`) |
| C3 | coverage, COLS = 8 | the LUT-multiplier function is not elaborated into logic for COLS = 8 but Verilator still counted its 8 lines: coverage 99.04% → 97.82% | `make coverage` after the change. Fix: `verilator coverage_off` around the function (it is exercised by the COLS = 16 regression); coverage 99.05% (628/634) |

Design choices that avoided bugs rather than fixing them:
* **COLS = 4 half-word writes.** One PPU vector is 4 lanes = half an HWC8 word. A read-modify-write
  would collide with the activation read port; the ASRAM bank is instead built from 8 byte-lane
  `sdp_ram`s with per-lane write enables (still simple-dual-port, rule 6). Zero cycle cost.
* **COLS = 16 word pairs.** Even/odd-word sub-banks take both words in one cycle; the second word is
  suppressed when channel group 2nt+1 does not exist (Cout = 8 at COLS 16 would otherwise
  overwrite the next pixel). Zero cycle cost.
* **COLS = 16 PSRAM.** 16 entries must load in the 8-cycle prologue: two 64 x 68 banks (even/odd
  entry), one pair per cycle, so P_PRO stays 8.
* The harness's soft-reset and packed-tap directed suites hand-build COLS = 8 weight images; for
  COLS ≠ 8 they are skipped (printed in REGTEST). Everything else (REGTEST register / busy / framing
  tests, 280 one-shot + 9 big tests, both programs) runs for every COLS.

COLS = 8 after the change: behaviour and cycles identical (Net-M 10,879, Net-W 8,039; A 10,771 /
7,979); synth_ecp5 of `npu_top` LUT4 8,280 → 8,366 (+1.0%, ABC perturbation from the restructured
memory / mux code), FF 14,610, MULT18X18D 97 and DP16KD 49 unchanged.

P&R of COLS = 8 inside the sweep (`scripts/cols_pnr.sh`, same flow as `scripts/pnr.sh`, new RTL):
70.3 / 53.2 / 68.1 MHz on seeds 1/2/3 (pnr_wrapper LUT4 8,153 vs 8,201 before), all ≥ 50 MHz. The
delivered `reports/pnr/` (71.4 / 59.7 / 71.0 MHz, v1.2 RTL) was not regenerated with `make pnr` on
this branch.

## v1.3 integration

| # | where | what | caught by |
|---|-------|------|-----------|
| I2 | formal/res_formal.sv | the COLS parameterisation renamed `result_unit`'s `lw_word` port to `lw_pos[1:0]`; the formal harness still used the old port, so `res.sby` no longer elaborated | the v1.3 clean-room `make all` (`formal` step FAIL, summary gate `formal_sby` FAIL); harness updated, proof PASS again, TLAST-early mutant still FAIL |

## v1.4 depthwise + add

The build agent was stopped before it wrote its bug-log entries, so the development-time bugs of v1.4 are
**not recorded**. They can be partly reconstructed from the branch history (`git log v14-dw-add`; e.g.
d0f441a "untrack .venv/tools symlinks", 09823d3 "harness src2 + poison order").

What the integration found:
* The first full integration run (compile, unit, sim, regress-a, lint, synth, coverage, golden, formal, P&R, summary) passed with no fixes needed.
* The measured rounding facts are recorded in design-decisions §7c:
  * DW single rounding gives 127 wrong intermediate elements.
  * ADD single rounding gives 1 wrong output over 65,536 pairs.

## v2.0 ViT

Bugs found while building v2.0 (branch `v20-vit`), in the order they appeared:

* **V1 (golden): FC rounding assumed double.** With the same rounding for every op class, 128 / 107,620
  random FC outputs differed from REF. The op-local measurement (`golden/vit_rounding.py`) showed
  FULLY_CONNECTED uses single rounding in TF 2.22, as v1.x had already found for the CNN FC. Every other ViT
  op class uses double rounding. Fixed via `VIT_ROUND`; the gate re-measures it on every `make golden`.
* **V2 (compiler): softmax segment order.** The first layout check required the softmax rows to appear in
  storage order. The Q·Kᵀ output is TFLite [head, i, j] stored as [i][head·16+j], so the check refused a
  legal layout. Softmax segments are independent, so the check now only requires that each segment is
  contiguous and word-aligned and that the segments tile the storage tensor.
* **V3 (compiler, design): WCOPY templates in the shared scratch region.** The first emitter put each
  WCOPY's {B0, M, rs} template next to the column entries in the PSRAM scratch region shared by all
  BATCH_MATMULs, so each later WCOPY would have overwritten the previous template. Caught in review before
  the first run. Templates now live in static PSRAM entries (`p_tmpl` field).
* **V4 (RTL timing): combinational SRDHM in the softmax reciprocal.** The first VPU had one SRDHM per
  cycle in `smax_recip` (32x32 multiply, 64-bit rounding with two negations, update and saturation in one
  cycle) and a 64x64-declared multiply in the softmax output pass. The first P&R placement estimate was
  **18.6 MHz**. Fixed in two steps:
  * a 4-stage SRDHM (partial products, sum, rounding toward zero without negations, update); the
    reciprocal latency grows 9 → 30 cycles (plus one cycle for the registered exp rounding);
  * a split, registered output-pass multiply, an EXP read register, adder/max trees instead of 8-step
    chains, and a registered WCOPY bias product.

  P&R seed 1 after each step: 20.5 MHz (routed, original) → 48.1 MHz (3-stage SRDHM) → 50.1 MHz (4-stage)
  → 51.0 MHz (registered exp rounding, split RDPOT). The last critical path was the ADD/BIN input-stage RDPOT
  mask, which v1.4 had as well; it is now precomputed from the static layer shifts.
  The cycle model moved with the RTL: SMAX_RECIP_WAIT 10 → 31, SMAX_LAT 8 → 11. The 320 random one-shot
  tests and the ViT program re-checked PERF == model after each step.
* **V6 (test generator): v2 one-shot cycles hard-coded to Variant B.** `tb/gen_vit_oneshot.py` called the
  cycle model with variant "B". The Variant A regression (`make regress-a`) generated its one-shot set
  with B latencies (WRITE_LAT 29 instead of 17). The first official `make all` run reported `regress-a FAIL`.
  The data was correct; only the cycle checks failed. Fixed: the generator follows `NPU_VARIANT`, and
  `regress-a` regenerates the A set. The regress-a step was then re-run on its own (results in STATUS).
* **V7 (compiler, found by the v2.0 adversarial review): broadcast operands the hardware reads differently
  were accepted.**
  - Mode 1 (one value per row) was chosen whenever the operand was `[..., 1]` with as many elements as
    rows. Mode 2 was chosen whenever it had as many elements as channels.
  - Two graphs fooled these checks:
    - a token MEAN reshaped to `[1,16,1]`, whose values are packed 8 per word instead of one per word;
    - a `[1,1,4,1]` constant broadcast along a different axis.
  - Both compiled and gave 211 / 256 and 44 / 64 wrong outputs in the executor; the RTL would match the
    executor. Net-ViT was not affected: its descriptors and weights are byte-identical after the fix.
  - Fixed: the operand's broadcast index map must equal the hardware's read address for every output element,
    otherwise CompileError (`compiler/vit_compile.py`, design-decisions §7d).
  - Regression: `tb/vit_compile_review.py`, run in `make compile`.
* **V8 (compiler / executor, same review): SOFTMAX segments of 72..120 were wrong in the tiled executor.**
  - The 6-bit `seg_len` field was written as 0 for L ≥ 64.
  - The executor read 0 as 64 and normalized only the first 64 elements (L = 80: 178 / 320 wrong).
  - The RTL uses `seg_words` and ignores `seg_len`, so the result was a false build failure, not wrong
    hardware. But the RTL had only been tested up to 32 elements per segment.
  - Fixed: the executor also uses `seg_words * 8`; `seg_len` is informational. The compiler checks that
    8 ≤ L ≤ 120 and L is a multiple of 8.
  - The random v2 one-shots now draw softmax L and matmul K, N over the whole range (multiples of 8 up to
    120). On both arrays: 320 tests, 0 data / 0 cycle failures.
  - Regression: `tb/vit_compile_review.py` covers L = 56, 64, 72, 80 and 120.
* **V5 (tooling): yosys exited during ABC on the first pnr_wrapper synthesis.** The identical command
  passed when re-run with full logging (1.0 GB peak). The failure was not reproducible and the cause is
  unknown.

## v2.1 MobileNetV2 + DRAM / DMA

* **M1 (process): the first v2.1 session was interrupted while it waited on an approval prompt for a shell
  command.** Phase 1 (model, int_ref SAME / stride-2, rounding measurement, compiler draft) had been
  committed. The RTL (DMA engine, sequencer, harness DRAM model) was in the working tree, not committed.
  The work was resumed from those files; nothing was rewritten.
  - The resumed check found the compiler, the lazy / eager tiled executors and the RTL already agreeing on
    data: 3 images, 192 tensor hashes and 128 read-back tensors, 0 mismatches.
* **M2 (tooling): a cycle "mismatch" that was a configuration mismatch.** The first RTL run passed
  `--dram-lat 8` for a program compiled for latency 20. 93 of 598 layers differed, all of them waiting on
  DMA, and the model was always the higher number.
  - Each 256-beat burst is 12 cycles shorter at L = 8. For the 864-word stem input band that is
    4 x 12 = 48 cycles, exactly the first difference (layer 5: 884 measured vs 932 modelled).
  - With the matching latency, all 598 layers are equal.
  - The program's DRAM configuration is in `meta.json` (`dram_lat`, `dram_ival`). The make targets pass
    exactly those values.
* **M3 (verification gap closed): G1 compared the RTL only with int_ref.** The harness compared the RTL
  logits with `expected.bin` (int_ref), and int_ref was compared with REF separately.
  - `compiler/build_mbv2.py` now also runs the TFLite BUILTIN_REF interpreter on the same input tensors
    (`ref.bin`), and the harness writes the RTL logits (`rtl_out.bin`).
  - `scripts/summary.py` compares the two directly, as it does for every earlier program. This applies to
    the delivered network and both random variants.
* **M4 (compiler, found by the v2.1 adversarial review): a 3x3 CONV whose weights need several WSRAM chunks
  was miscompiled, not refused.**
  - Chunking was computed for every MAC layer, but only the 1x1 path emits per-chunk Cout / dst_off /
    dst_stride8. A 3x3 CONV 64→64 compiled, and its second chunk read weights past the end of WSRAM.
  - The tiled executor (`IndexError`) would have caught it in `build_mbv2`, but the contract says refuse.
  - The shipped models never trigger it: the stem is 3→16 / 3→24, and every other 3x3 layer is depthwise.
  - Fixed: chunked CONV3 and FC are refused with CompileError.
  - Regression: `tb/mbv2_compile_review.py` (in `make compile`). It also checks, on the tiled executor, the
    shapes the review exercised on RTL: odd sizes with stride-2 SAME (pads 1 / 1), VALID, multi-band
    layers, Cin not a multiple of 8, and a chunked 1x1.
* **M5 (cycle model, same review): DRAM latency 0 was accepted, but the model was wrong for it.**
  - The harness DRAM answers one cycle after a handshake at the earliest, so on RTL L = 0 behaves like
    L = 1. The model mispredicted 9 of 44 layers.
  - Fixed: `program_timing` refuses L < 1 or P < 1, and the docs say L ≥ 1.
  - Related to M2: the harness now exits with an error when its DRAM configuration differs from the one
    the program was timed for, instead of reporting cycle mismatches.
* **M6 (gates, same review): RTL results were not tied to the program they checked.**
  - Recompiling a program after a simulation left the old `rtl_out.bin` / result JSON in place.
    `make all` is safe because `clean-results` deletes them first, but `make compile; make summary` was not.
  - Fixed: the v2.1 gates accept an RTL result only if it is newer than the program's `meta.json`.
* **M7 (gate, found by the v2.1 clean room): `variant_a_regression` counted result lines globally.**
  - The gate required "number of `PROG ` lines == number of `class_mm=0 logit_mm=0` substrings".
  - The new Variant A MobileNetV2 line (`MBV2 ... class_mm=0 logit_mm=0 ...`) added one more substring, so
    the gate failed although every run was correct.
  - Fixed: every PROG / MBV2 line must contain `class_mm=0 logit_mm=0`, and the MBV2 line must also show
    0 tensor-hash, read-back and PERF mismatches.
  - The clean room's summary was re-run on its own results: 60 / 60.
* **Known, not fixed (same review, R2): SOFT_RESET during a DMA burst.** SOFT_RESET resets the DMA engine
  mid-burst, which violates AXI4 and leaves the slave waiting. For v2.1 programs it must only be issued
  while idle (spec §3b). An RTL fix (drain the burst first) would need another P&R round.

## v2.2 MobileNetV3-Small

* **N1 (model): keras' MobileNetV3 trained to 95% but validated at chance (24%).**
  - Its BatchNorm momentum is 0.999. In 1,500 steps the moving statistics stayed near their initial values,
    so inference-mode BN was wrong. That model would also have quantized to a near-degenerate int8 graph.
  - Fixed: momentum 0.9 before training. Result: validation 95.3% after 6 epochs; final float 98.9% and
    int8 REF 98.9%.
  - Gate G1 (`golden/mbv3_health.py`) now measures degeneracy: 100 / 100 distinct logit vectors, at least 88
    distinct int8 values in every operator output.
* **N2 (golden, found by the random-quantization test): MUL multiplier computed in float64.**
  - `kernels/mul.cc` evaluates `input1_scale * input2_scale / output_scale` in float32 and only then widens to
    double; `compiler/tflite_graph.py` used float64.
  - In 1 of 4.8 M elements the float64 multiplier (1631954210) and TFLite's float32 one (1631954176) round
    differently: 77 vs 76 for (−46)·(−35) at shift −4.
  - The real models (Net-ViT, MobileNetV3) were unaffected: same programs, 0 mismatches. A different model
    could have hit it.
  - Fixed: float32 like mul.cc. `golden/mbv3_ops.py`: 1,000 cases per op, 0 mismatches.
* **N3 (design): HARD_SWISH zero points broke padded depthwise layers.**
  - The array fed out-of-bounds taps with a = 0, i.e. q = −128. That is TFLite's padding value only when the
    input zero point is −128, which holds for every ReLU / ReLU6 input in v1.x–v2.1.
  - HARD_SWISH outputs have zero point −122 (hard-swish goes down to −0.375), and the v2.1 compiler correctly
    refused those layers.
  - Fixed in RTL: a descriptor byte `pad_val` (= zp_in + 128) replaces the zero word. The bias fold now always
    uses the real zero point.
* **N4 (capacity): late 5x5 depthwise weights did not fit.**
  - A 432-channel 5x5 depthwise layer needs 54 N-tiles × 25 diagonal tiles × 8 words = 10,800 words, more
    than the whole WSRAM (8,192).
  - Fixed: channel chunks. A new `src_stride8` keeps the input pixel stride while Cin is the chunk's, and the
    depthwise tap steps now use the pixel stride instead of CGi.
* **N5 (capacity): 19 HARD_SWISH + 9 scalar-MUL tables exceeded 16 LUT slots.**
  - Fixed: 32 slots. MEM_ADDR is now 14 bits, and the EXP tables moved from 4096 to 8192 in the table window.
* **N6 (RTL): MEAN counted at most 255 rows.** The first squeeze-and-excite MEAN is 24 × 24 = 576 pixels.
  Fixed: MEAN with `mean_axis` = 1 walks H × W (oy, ox).
* **N7 (review round 1 of v2.2, read-only; no bit-exactness, hazard or cycle-model defect found).**
  - The review built two extra Keras models covering shapes MobileNetV3 does not have, and ran them on RTL
    with fixed and random DRAM latency. 0 mismatches and cycles == model for all of them:
    - 3x3 CONV with pad byte 60;
    - 5x5 depthwise, stride 2, on an odd size (13 → 7, pads 2/2);
    - 5x5 depthwise, VALID;
    - multi-band 5x5 with pad 2 only in the first / last band;
    - a 172-channel depthwise chunked 160 + 12;
    - an SE MUL with the vector as the first input;
    - a shared LUT slot.
  - Findings, all fixed:
    - Scalar-constant ADD was documented as a table layer, but the ADD branch caught it first and refused
      it; it is now a table layer.
    - RTL / summary comments still described the 4096 table map.
    - `meta.json` labelled non-conv layers k = 3.
    - The non-degeneracy and op-test gates did not check that their reports are newer than the model.
  - The compiled MobileNetV3 descriptors are byte-identical after the fixes.
