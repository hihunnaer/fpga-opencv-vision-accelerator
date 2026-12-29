# Bug log: periphery (sd_fifo, sd_in_stage, sd_maxpool2, sd_peak, sd_det_fmt, sd_axil_csr, gen_rtl)

Real defects found during development and what caught them. "RTL" = design bug,
"model/doc" = analytic sizing error, "TB" = testbench defect (listed because each one
would have hidden or faked results).

| # | kind | where | symptom / root cause | caught by | fix |
|---|---|---|---|---|---|
| 1 | RTL | `sd_peak` | Middle-row side info `{cls,w,h}` is 24 bit but the shift registers `mid1/mid2` were declared 30 bit and `m_cls` was taken from `mid1[29:26]`: those are zero-extension bits, so **every detection would have reported class 0**. | Verilator `-Wall` (WIDTHEXPAND on `mid2 <= {q[39:36], q[19:0]}`) before the first simulation | `mid1/mid2` 24 bit, `m_cls <= mid1[23:20]` |
| 2 | RTL | `sd_fifo` | First version: registered RAM read with no bypass (write→read latency 2) and a count-based `s_ready`. With `DEPTH=2` (1 RAM word) only every 2nd clock could push, i.e. **half throughput**, which would have made the depth-2 inter-layer FIFOs a 50 % bottleneck at the 100 %-utilised layers. | Found while writing the throughput check of `test_sd_fifo` (`full_rate_cycles`: push+pop every clock in the (1.0,1.0) phase); the check now guards it for DEPTH 2,3,5,16 | bypass register into the output stage (`byp`), output = mux(`rq`,`bq`); RAM still 1W/1R with registered read |
| 3 | model/doc | `gen_rtl.fifo_depths` | Analytic model assumed pool bursts at `2·T_l`. At F=16, L1 (fold 8 < T 16) computes the last row of each frame at its fold rate, so pool1 delivers 1 px / 16 clk at every frame boundary; measured L2 line-buffer peak (26) equalled the old bound with zero margin. | `test_top_smoke` instrumentation (max `dcnt` per conv, `SMOKE_TRACE=1` handshake trace of the F=16 32x32 run) | worst case `2·fold_l` in `boundary_model`; depth L1→L2 at F=16 = 3 |
| 4 | model/doc | `docs/fifo_sizing.md` §5 | Claimed ≤ 2 frames in flight; measured 3 at F=4, 16x16 (fixed engine latency + peak flush ≈ one tiny frame). Depth 8 unaffected. | `test_top_smoke` (max `u_fi.level`) | doc formula `1 + ceil(latency/frame_time)` |
| 5 | TB | `test_sd_maxpool2` | Several sizes per cocotb test re-started the clock and left old driver/monitor coroutines running → 392 bogus mismatches (0 output beats for every size but the first). | the test itself (impossible "beats_out=0") | `clock()` once per test, `reset()` per size, tasks cancelled |
| 6 | TB | `test_sd_axil_csr` AXI-Lite master | First version sampled the handshake only on every other edge while VALID stayed high → could issue a write twice. | code review before the first run | one-edge loop: drive after `RisingEdge`, sample in `ReadOnly` |
| 7 | TB | `tb/sva/tb_sva_periph.sv` | Random bench never back-pressured `sd_peak` (output FIFO rarely full): a mutant that drops `m_valid` without `m_ready` was **not** detected. | mutation test | bursty back-pressure phases (TREADY 1/64 vs 1/2, 4096-clk phases); mutant now fires `a_hold` |
| 8 | TB | `tb_common` | cocotb 2.x returns `Logic` (no `to_unsigned`) for 1-bit signals; also writing signals after `ReadOnly` at the end of one case raised in the next case. | first runs (exceptions) | `u()/s()` helpers; no `ReadOnly` before returning |

## Mutation checks (bench sensitivity)

| mutant | caught by |
|---|---|
| `sd_in_stage`: count junk runs even while `dropping` | `test_sd_in_stage` (ERR counter mismatch in 2 of 3 cases) |
| `sd_peak`: left neighbour compared with `<=` instead of `<` | `test_sd_peak_fmt` (1669 / 239 / 2299 mismatching beats) |
| `sd_peak`: `m_valid` cleared without `m_ready` | `tb/sva` `a_hold` assertion (after fix #7) |
