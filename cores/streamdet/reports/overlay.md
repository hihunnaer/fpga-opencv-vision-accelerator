# Overlay (stretch 1) — results

> Archived verification record. See [current checks](../PUBLIC_STATUS.md) for tests completed after the signed-clamp correction.

Design and arguments: [docs/overlay.md](../docs/overlay.md). Drawing rule: [contract §4.6](../docs/contract.md).
Top: `rtl/generated/F4_ovl` (and `F16_ovl`), HMAX_HALF = 32, delay line 9,088 px, record ring 256.

## Summary

| item | result |
|---|---|
| default build unchanged | `gen_rtl.py` without `--overlay` regenerates `rtl/generated/F4`, `F16` byte-identical (`git diff` empty) |
| unit (cocotb, `make test-ovl-unit`) | 5 configs × 3 tests = 15 tests, 35 cases, 476,800 pixels, 1,035 boxes, **0 mismatches**, 0 AXI stability errors |
| system (Verilator, `make test-ovl`) | F=4 and F=16: **36/36 runs pass**, 4,304 frames, 14,842,880 video pixels compared, **0 video mismatches, 0 detection mismatches**, 0 AXI stability errors on either output |
| zero input stall (1 px / F, both TREADY = 1) | 12 runs (6 per F: 32 real 128×128 frames, 48 frames every-local-maximum, size sweep incl. 16×16 / 128×64 / 64×128 / 16×128, odd widths, 512-row frames, 16×256): **0 stalled input clocks**, IN_STALL_CNT = 0; max delay-line level 8,643 / 9,088 |
| `m_axis_det` | bit-exact in every system run (every det/footer beat and every head cell compared) |
| mutants (`tb/verilator/mutate_ovl.py`) | **12/12 mutant runs killed** (8 sd_overlay mutants at unit level, O1 also at system level, 3 sd_ovl_progress mutants at system level; P1/P2 are caught by the RTL's own progress-contract `$error`); 3 survivors of the first run led to bench fixes (bug log OVL-7) |
| lint / yosys | `syn/static_checks_ovl.sh`: verilator `-Wall` clean (sd_overlay, sd_ovl_progress, F4_ovl and F16_ovl tops + syn wrapper), yosys `hierarchy -check; proc; check -assert` clean; the default `syn/static_checks.sh` stays clean |
| demo | `docs/img/demo_overlay.gif`: 64 frames of `video64`, 1,048,576 RTL `m_axis_vid` pixels == `golden.overlay_frame` (0 mismatches), 196 boxes, input stall 0, max delay-line level 8,639 / 9,088 |

## Unit bench (cocotb + Icarus, `tb/cocotb/overlay/run_ovl.py`)

| config | parameters | what it stresses |
|---|---|---|
| hmax32 | DL 9000, ring 256, HMAX 32, seed 1 | generated default; records paced by the pixel stream, random progress delays |
| hmax32_s2 / _s3 | DL 9088 (generated), seeds 2 / 3 | same, other random streams |
| hmax8 | DL 6000, ring 64, HMAX 8 | clamp active on most boxes, small ring |
| dl300 | DL 300, unpaced records | `s_px` back-pressure from a full delay line |

Each config: 16×16 (8 frames × 3 timing variants: random, all-ones, end-of-frame-only progress + slow TREADY),
128×64 (4 frames with TREADY stall bursts + 2 frames full rate), 64×128 (2) + 24×40 (5, end-of-frame-only,
stall bursts). Detections incl. the four corner cells, outlines exactly on / one pixel beyond every border, zero and 1023 sizes, overlapping clusters, empty frames; "slow peak" holds between a row's progress and the next row's records.

## System regression (Verilator, `tb/verilator/run_ovl_regress.py`)

Full table: [overlay_regression.md](overlay_regression.md) (`overlay_regression.json`).

| run | F | frames | video px (mism.) | det beats (mism.) | input stall clk | max delay-line / ring |
|---|---|---|---|---|---|---|
| stream32_periodic | 4 | 32 | 524,288 (0) | 124 (0) | 0 | 8,630 / 5 |
| lowthr_periodic | 4 | 48 | 786,432 (0) | 1044 (0) | 0 | 8,643 / 19 |
| real200_always | 4 | 200 | 3,276,800 (0) | 721 (0) | 9,829,485 | 8,767 / 5 |
| lowthr_rand | 4 | 48 | 786,432 (0) | 1044 (0) | 2,358,381 | 8,772 / 19 |
| bp_s1_both_random | 4 | 88 | 163,840 (0) | 363 (0) | 108,341 | 8,772 / 20 |
| bp_s2_both_burst | 4 | 88 | 163,840 (0) | 364 (0) | 1,489,840 | 9,088 / 72 |
| bp_s3_vid_stalled | 4 | 88 | 163,840 (0) | 357 (0) | 3,267,498 | 9,088 / 70 |
| bp_s4_det_stalled | 4 | 88 | 163,840 (0) | 358 (0) | 1,379,477 | 9,088 / 17 |
| sizes_periodic | 4 | 90 | 271,360 (0) | 214 (0) | 0 | 8,630 / 7 |
| sizes_rand | 4 | 90 | 271,360 (0) | 214 (0) | 693,689 | 8,759 / 7 |
| errors_rand | 4 | 51 | 300,288 (0) | 408 (0) | 821,445 | 8,769 / 19 |
| oddw_periodic | 4 | 24 | 77,056 (0) | 28 (0) | 0 | 8,100 / 3 |
| tall_periodic | 4 | 4 | 96,384 (0) | 164 (0) | 0 | 8,618 / 16 |
| lat16_periodic | 4 | 3 | 12,288 (0) | 37 (0) | 0 | 1,222 / 5 |
| fuzz_s1 | 4 | 147 | 60,800 (0) | 326 (0) | 197,741 | 1,729 / 3 |
| wrap_always | 4 | 1030 | 263,680 (0) | 2060 (0) | 791,515 | 791 / 2 |
| csr_safety | 4 | 25 | 30,720 (0) | 88 (0) | 77,313 | 1,932 / 7 |
| csr_race | 4 | 8 | 8,192 (0) | 19 (0) | 0 | 1,024 / 3 |
| stream32_periodic | 16 | 32 | 524,288 (0) | 124 (0) | 0 | 8,569 / 5 |
| lowthr_periodic | 16 | 48 | 786,432 (0) | 1044 (0) | 0 | 8,572 / 19 |
| real200_always | 16 | 200 | 3,276,800 (0) | 721 (0) | 49,141,758 | 8,925 / 5 |
| lowthr_rand | 16 | 48 | 786,432 (0) | 1044 (0) | 11,786,238 | 8,926 / 19 |
| bp_s1_both_random | 16 | 88 | 163,840 (0) | 363 (0) | 2,059,278 | 8,926 / 20 |
| bp_s2_both_burst | 16 | 88 | 163,840 (0) | 364 (0) | 2,687,116 | 9,088 / 21 |
| bp_s3_vid_stalled | 16 | 88 | 163,840 (0) | 357 (0) | 5,861,867 | 9,088 / 70 |
| bp_s4_det_stalled | 16 | 88 | 163,840 (0) | 358 (0) | 2,724,457 | 9,088 / 17 |
| sizes_periodic | 16 | 90 | 271,360 (0) | 214 (0) | 0 | 8,569 / 7 |
| sizes_rand | 16 | 90 | 271,360 (0) | 214 (0) | 3,908,497 | 8,924 / 7 |
| errors_rand | 16 | 51 | 300,288 (0) | 408 (0) | 4,410,036 | 8,926 / 19 |
| oddw_periodic | 16 | 24 | 77,056 (0) | 28 (0) | 0 | 8,040 / 3 |
| tall_periodic | 16 | 4 | 96,384 (0) | 164 (0) | 0 | 8,566 / 16 |
| lat16_periodic | 16 | 3 | 12,288 (0) | 37 (0) | 0 | 1,173 / 5 |
| fuzz_s1 | 16 | 147 | 60,800 (0) | 326 (0) | 915,916 | 1,770 / 3 |
| wrap_always | 16 | 1030 | 263,680 (0) | 2060 (0) | 3,953,804 | 810 / 2 |
| csr_safety | 16 | 25 | 30,720 (0) | 88 (0) | 422,596 | 1,970 / 7 |
| csr_race | 16 | 8 | 8,192 (0) | 19 (0) | 0 | 1,024 / 3 |

Input stalls in the non-periodic runs are expected: the input is offered faster than 1 px / F (`--in always`) or an output is held low; the zero-stall runs (`*_periodic`) offer exactly 1 px / F.

## Resources and timing

Use `make syn-ovl` to build the corrected overlay.

## Mutation (`tb/verilator/mutate_ovl.py`)

Full table: [overlay_mutation.md](overlay_mutation.md).

| id | level | mutation | bench result | verdict |
|---|---|---|---|---|
| M0 | unit | unmutated sanity run | 0/3 tests failed | PASS (expected) |
| M0 | sys | unmutated sanity run | stream: pass (vid mism 0) / bp_s4: pass (vid mism 0) | PASS (expected) |
| O1 | unit | progress ignored: rows drawn before their boxes are known | 3/3 tests failed | KILLED |
| O1 | sys | progress ignored: rows drawn before their boxes are known | stream: STATUS.busy still 1 300000 clocks after all expected output (vid mism 8350) / bp_s4: STATUS.busy still 1 300000 clocks after all expected output (vid mism 12091) | KILLED |
| O2 | unit | progress rule off by one grid row | 1/3 tests failed | KILLED |
| O3 | unit | row bank never cleared after emission | 3/3 tests failed | KILLED |
| O4 | unit | HMAX_HALF clamp of the height missing | 2/3 tests failed | KILLED |
| O5 | unit | bottom edge drawn as two side pixels | 3/3 tests failed | KILLED |
| O6 | unit | right side clipped one pixel too late | 1/3 tests failed | KILLED |
| O7 | unit | live records freed (ring order) | 3/3 tests failed | KILLED |
| O8 | unit | scan stops too early (boxes of lower cells missed) | 3/3 tests failed | KILLED |
| P1 | sys | progress applied while a record is still in the peak register | stream: pass (vid mism 0) / bp_s4: no report (rc -6):  | KILLED |
| P2 | sys | progress claims one grid row too many | stream: no report (rc -6):  / bp_s4: no report (rc -6):  | KILLED |
| P3 | sys | progress not reset at the end of a frame | stream: STATUS.busy still 1 300000 clocks after all expected output (vid mism 0) / bp_s4: STATUS.busy still 1 300000 clocks after all expected output (vid mism 7) | KILLED |

**12/12 mutant runs killed.**
Note: "no report (rc -6)" = the simulation aborted on an RTL `$error` before writing its report (the script then
did not yet scan stdout for the message; fixed afterwards). Re-run by hand, P1 on bp_s4 stops with
`sd_overlay: record of row 5 arrived after prog_rows = 6` — the progress-contract check in `sd_overlay`
(docs/overlay.md §3) — and P2 with the same check on both runs.

## Skipped

See docs/overlay.md "Skipped / limitations": reset scenarios not run with the overlay harness, no SVA binds for
the overlay, F16_ovl not synthesised (it passes the full system regression).
