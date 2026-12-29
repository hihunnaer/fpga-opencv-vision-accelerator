# Coding rules (RTL + testbench)

1. RTL is the common subset of **Yosys 0.33, Icarus 12 and Verilator 5.020**:
   no packed multi-dimensional arrays (flat vectors + `[i*W +: W]`), no `return` (assign the function name),
   no `import pkg::*`, no unpacked-array ports, no interfaces.
2. Concurrent SVA only in `tb/sva/` (Verilator `--assert`, attached with `bind`). No `##` delays / ranges
   (Verilator 5.020): use auxiliary counters. Formal mirrors use clocked immediate assertions under `ifdef FORMAL`.
3. Single clock, synchronous active-high reset. Every RAM is simple dual port (1W + 1R, registered read with
   read enable) through `rtl/sdp_ram.sv`; **never** two write ports (a 4096x12 TDP MT costs ~265k LUT4 on ECP5).
4. All RAM writes are serialised by one stall FSM in `cca_core`; the stall cost of every micro-op is part of the
   spec (docs/spec.md §3.3) and is mirrored by `golden/ccl_model.py` — change both or neither.
5. `verilator --lint-only -Wall` must be clean; waivers need a comment. No latches (yosys log checked).
6. Python models/generators use int64 for arithmetic and assert dtypes (NumPy 2 weak-scalar promotion wraps uint8).
7. Comments must not begin with the word "Verilator" (it is parsed as a pragma).
8. Every random test is seeded; seeds are printed and stored in reports.
