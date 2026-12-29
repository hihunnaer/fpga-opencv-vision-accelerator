# RTL coding rules

The RTL must be accepted unchanged by **Yosys 0.33 (apt)**, **Icarus 12**, **Verilator 5.020**
and yowasp-yosys 0.71. These rules encode the verified gaps of that subset.

1. **No packed multi-dimensional arrays** (`logic [7:0][31:0] x` fails in Yosys 0.33 even as an
   internal signal). Use flat vectors and `[i*W +: W]` slices inside `generate` loops.
2. **No `return` in functions** — assign to the function name.
3. **No `import pkg::*`** anywhere. Use `pkg::NAME`, or avoid packages (preferred: parameters/localparams).
4. **No unpacked-array ports, no interfaces, no structs on ports.**
5. **Immediate assertions only** in synthesizable files, wrapped in `// synopsys translate_off` /
   `ifndef SYNTHESIS`. Concurrent SVA (no `##`) lives only in Verilator-only `bind` checker files.
6. **Memories: simple dual-port only** (one write port, one registered read port, single clock),
   instantiated through `rtl/sdp_ram.sv`. Never two write ports (a true-dual-port 4096x12 RAM became
   264,923 LUT4 on ECP5).
7. Single clock `clk`, synchronous active-high reset `rst`. Every register in the datapath has a
   global clock enable `ce` (result back-pressure stall).
8. No latches: every `always_comb` assigns defaults first. `yosys check -assert` must be clean.
9. `verilator --lint-only -Wall` clean (waivers only with a justified `/* verilator lint_off */` pair).
10. Multipliers: register the product before any accumulation (MULT18X18D output must not feed a
    32-bit carry chain combinationally). The PPU 32x31 multiply is pipelined in >= 3 stages.
