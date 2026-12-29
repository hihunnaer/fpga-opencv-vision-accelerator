# Coding rules (RTL must be accepted by Yosys 0.33, Icarus 12.0 and Verilator 5.020)

1. SystemVerilog subset: `logic`, `always_ff`, `always_comb`, `localparam`, plain packed 1-D vectors.
   No packed multi-dimensional arrays (`logic [3:0][7:0]`): use flat vectors and `[i*W +: W]`.
   No `return` in functions (assign the function name). No `import pkg::*` / packages at all.
   No unpacked-array ports. No interfaces, no structs on ports.
2. Memories: one `logic [15:0] mem [0:DEPTH-1]` per bank, exactly one read port (registered address,
   synchronous read) and one write port. Never read a memory at two addresses.
3. Single clock `clk`, synchronous active-high `rst`. No latches, no gated clocks, no initial blocks
   in synthesizable code (memories are cleared by logic after reset).
4. Assertions: in synthesizable files only immediate assertions inside `ifdef FORMAL` (for SBY) or
   `ifdef SIM_ASSERT` (for simulation). Concurrent SVA only in Verilator-only bind checkers, no `##`.
5. `verilator --lint-only -Wall` must be clean (no waivers except documented `/* verilator lint_off */`
   on intentional unused bits, each with a comment).
6. Python golden: NumPy int64 only, assert dtypes; never mix uint16 arithmetic (NumPy 2 weak promotion).
7. Every script exits non-zero on failure; `make all` stops on the first failure.
