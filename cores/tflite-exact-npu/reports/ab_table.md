# Array Variant A vs Variant B

* **A**: `rtl/mac_array_a.sv`. Broadcast array with pipelined adder trees, ARRAY_LAT = 4 (default).
* **B**: `rtl/mac_array_b.sv`. Weight-stationary 8x8 systolic array, ARRAY_LAT = 16.

Select B with `make -f mk/rtl.mk <target> VARIANT=B` (this passes `-DNPU_ARRAY_VARIANT=1`, i.e. npu_top/pnr_wrapper
`ARRAY_VARIANT=1`). The cycle model is `compiler/cycle_model.layer_cycles(d, variant="B")`; `compiler/emit.py` reads env `NPU_VARIANT`.

| variant | cycles/inf Net-M | cycles/inf Net-W | LUT4 | FF | MULT18X18D | DP16KD | Fmax seed 1 (MHz) | regression |
|---------|-----------------:|-----------------:|-----:|---:|-----------:|-------:|------------------:|------------|
| A | 16,259 | 13,467 | 8,477 | 11,339 | 97 | 49 | 67.55 | **PASS**: 0 data / 0 perf mismatches |
| B | 16,367 (+108, +0.66 %) | 13,527 (+60, +0.45 %) | 8,497 | 14,491 | 97 | 49 | 68.28 | **PASS**: 0 data / 0 perf mismatches |

Timing closure (see `docs/bug_log.md`, "Timing closure"): cycles are the current model/RTL for both variants.
B's LUT4/FF are re-synthesized after the change. A's LUT4/FF and both Fmax columns are from v1 (75 MHz runs).
After timing closure, B passes the 50 MHz gate on seeds 1/2/3 at 74.44 / 76.73 / 72.66 MHz
(`reports/pnr/tc_nextpnr_50MHz_seed*.log`).

How each column was measured:

* **Cycles/inf.** PERF_LAYER sum measured by Verilator (`cycles_per_inf`). It equals `cycle_model` exactly (perf_mm = 0).
  B costs `+12 cycles` per (nt, chunk) block, because WRITE_LAT goes from 17 to 29 (16 to 28 before the timing-closure issue register, which added 1 cycle per block and, with the pool read-data register, 2 cycles per pool layer to both variants). The block counts are Net-M 9 and Net-W 5.
  P_PRO, KT_MIN, D_ISSUE, ACC_LAT and PPU_LAT are the same for both variants.
* **LUT4 / FF / MULT18X18D / DP16KD.** Yosys 0.33 `synth_ecp5 -top npu_top` on the current sources
  (`make -f mk/rtl.mk synth [VARIANT=B]`; B log: `reports/synth_ecp5_b.log`, `reports/synth_util_b.txt`).
  * The A run went to a scratch log so that the stored A reports stay untouched.
  * The stored `reports/synth_util.txt` says 8,495 LUT4 for A, which was synthesized with the pre-change npu_top (no generate wrapper).
    The difference is ABC noise. FF, CCU2C, MULT and DP16KD are identical.
  * B adds about 2.5k FF: the input skew (224), the east activation registers (448), 64 x s20 psum registers in place of
    the 3-level trees, the output de-skew (560), the diagonal weight-load/swap control chain (~760), and 12 more sideband delay stages in npu_top.
  * MULT count is unchanged: 64 array multipliers + 33 in the PPU.
* **Fmax.** nextpnr-ecp5 `--85k --package CABGA381 --speed 6 --freq 75 --timing-allow-fail --seed 1` on `pnr_wrapper`,
  taking the last "Max frequency for clock" line.
  * Logs: `reports/pnr/nextpnr_b_75MHz_seed1.log` and `reports/pnr/nextpnr_a_75MHz_seed1.log`.
  * pnr_wrapper synth: A 8,177 LUT4 / 11,526 FF; B 8,330 LUT4 / 14,016 FF.
  * B's critical path is sequencer perf-counter clock-enable logic (`u_seq.pl[*]` CE through `u_regs.oneshot`), not the array.
  * A's critical path is the same sequencer perf-counter CE logic (`u_seq.pl[8]`).
  * One seed is noisy. The concurrent 3-seed A runs at 50 MHz range from 43 to 70 MHz.
    A (67.55) and B (68.28) are equal within that noise: the systolic array does not move the critical path.

## Regression detail (both variants, seed 1)

| check | A | B |
|-------|---|---|
| `make lint` (Verilator -Wall, npu_top + pnr_wrapper) | clean | clean |
| cocotb unit (`array`, `gemm`, `ppu`) | 3/3 pass | 3/3 pass (`array_b`: extremes {0,255}x{-127,127} + random with sequencer swap schedule and ce stalls; `gemm_b`: 20 GEMM shapes, half with ce stalls) |
| one-shot 240 tests (`build/oneshot[_b]`) | 0 data / 0 perf fail | 0 data / 0 perf fail |
| one-shot big (9 tests, `build/oneshot_big[_b]`) | 0 / 0 | 0 / 0 |
| Net-M 2000 images + readback 300 layers | class/logit/perf/readback mm = 0 | class/logit/perf/readback mm = 0 |
| Net-W 2000 images + readback 200 layers | 0 | 0 |
| line coverage (`make coverage`) | 98.85 % (stored) | 98.88 %, mac_array_b.sv 100 % (`reports/coverage_b/`) |
| PE dump | `build/pe_dump.txt` (all 64 PEs together) | `build/pe_dump_b.txt`: diagonal wavefront. At rel. cycle 3+d exactly the PEs with r+c <= d are active (checked for d = 0..14), and all 64 are active from rel. cycle 17 |

Mutation MB1 makes every PE swap at array entry instead of following the wavefront. The cocotb `array_b` and `gemm_b` tests both fail under it (see `docs/bug_log.md`).

## Variant B design summary

* **Activations.** Lane r is skewed by r registers, then moves east one register per column. PE(r,c) sees an activation r+c cycles after array entry.
  The u8 x s8 product is registered in each PE.
* **Partial sums.** s20 psums move south, `ps(r,c) <= ps(r-1,c) + prod(r,c)`.
  Column c is then de-skewed by 7-c registers, so the 8 psums of one pixel come out together **16 cycles** after entry, for every PE.
* **Swap that follows the wavefront.** The swap pulse and the shadow-row writes (valid, row, data) travel on a shared diagonal control chain, and PE(r,c) uses tap r+c.
  Each PE therefore sees exactly Variant A's event stream (activations, swap, shadow writes), delayed by r+c cycles. As a result:
  * The activation that shares the swap edge uses the old weights in every PE.
  * PE(r,c) switches exactly when the first activation of the new tile reaches it.
  * A shadow write on the swap edge is not seen by that swap.
  * Tile k+2 rows cannot overwrite a PE's shadow before that PE has taken the swap for tile k+1.

  This is why P_PRO and KT_MIN (8) and the sequencer itself are unchanged for B.
* **Clock enable.** Every register is gated by `ce`. The control chains are reset.
