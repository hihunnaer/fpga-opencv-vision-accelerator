# Conv engine bug / issue log

> Historical design notes. Earlier resource, clock and throughput measurements used a faulty signed clamp. They are invalid for this build. See [current verification](../PUBLIC_STATUS.md).

Issues hit while building `sd_conv3x3` / `sd_conv1x1` and what caught them. The functional
regression (golden comparison, zero-bubble and no-back-pressure checks) passed on its first full
run, so the entries below are tool, performance and resource problems, plus the mutation checks
that show the testbench would catch real logic bugs.

| # | what | caught by | fix |
|---|---|---|---|
| 1 | The adder tree kept all levels in one flat vector `lv` written by many continuous assigns. Icarus re-evaluates every part-select reader on any bit change, which is O(N^2) events per clock. The first cocotb run of L2@F4 managed about 18 cycles/s and looked hung. | cocotb `full` run of k3_ci8_co16_s8_p1 (sim time stopped advancing); confirmed with a plain-Verilog TB | `sd_conv_dot`: every tree node is its own generate-scope signal and the next level reads it by hierarchical generate reference (checked that Yosys 0.33, Icarus and Verilator accept it). The window bytes are built in one `always @(*)` instead of 9*CIN assigns. Now about 12k cycles/s. |
| 2 | The same flat vector gave Verilator `UNOPTFLAT` (false combinational loop). `split_var` did not help. | `verilator --lint-only -Wall` | Same restructuring as #1. |
| 3 | `hierarchy -chparam W_FILE "x.hex"` fails in Yosys 0.33 with "Can't decode value" for every string parameter. | yosys check script | Use `chparam -set W_FILE "..." <module>` before `hierarchy` (see run_all.sh and synth_conv.sh). |
| 4 | The SIMD-group select `win[sg*GW +: GW]` with GW not a power of two (e.g. 288) became a generic barrel shifter over the whole window, plus a `$mul` mapped to a DSP. L4@F4 used 21.8k LUT4, 6.3k PFUMX, 2.7k L6MUX21 and 3 MULT18X18D. | `synth_conv.sh 32 32 4 1` resource numbers | Explicit NSG:1 AND-OR mux. L4@F4 is now 9.4k LUT4 and 2 DSP. |
| 5 | The first LUT multiplier `(b0?x:0)+(b1?2x:0)+(b2?4x:0)-(b3?8x:0)` became a `$macc` mapped mostly to LUTs: 65 LUT4 + 6 CCU2C + 12 PFUMX per product. | per-module `synth_ecp5` stat | `lo + hi + b3`, where `hi` is in {0, 4x, ~8x, ~4x} and the two's-complement +1 is the carry-in: 40 LUT4 + 6 CCU2C. Exhaustive check `tb_mul4x8.sv` covers both `SD_MUL_DSP` forms. |
| 6 | nextpnr could not place `sd_conv3x3` alone because it has more IO ports than the package has pins. | `PNR=1 synth_conv.sh` | P&R-only wrapper `tb/cocotb/conv/sd_conv_pnr_wrap.sv` (LFSR inputs, XOR-reduced output). |
| 7 | Verilator `UNUSEDSIGNAL` on reserved q-ROM bits [15:6], and on bit 12 of the first `SD_MUL_DSP` product. | lint | Single justified waiver in `tb/cocotb/conv/conv_lint.vlt` for the reserved ROM bits. The DSP product is now 12 bits wide, which is exact. |

## Mutation checks (deliberate bugs, reverted)

| mutation | result |
|---|---|
| requant R4 without the `+1` (round half up becomes floor) | 265 mismatches (L2@F4 quick run) |
| `px_sof` computed from `cc == W-1` instead of `cc == 0` | 72 mismatches (sof flags) |
| fetch room check ignores the pop in the same clock (`qn + inflight < 2`) | L1@F2: full-rate intervals 2/3 (bubbles), test FAIL |
