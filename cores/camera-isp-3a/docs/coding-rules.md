# RTL coding rules (Yosys 0.33 / Icarus 12 / Verilator 5.020 common subset)

Every file in `rtl/` must parse and elaborate in all three tools. `make lint`
runs `verilator --lint-only -Wall` and `yosys read_verilog -sv; hierarchy; proc; check -assert`.

## Allowed
* `module`, `logic`, `always_ff @(posedge clk)`, `always_comb`, `localparam`,
  `parameter`, `generate for`, `function automatic` (assign result to the
  function name), `$clog2`, `` `include "isp_regs.svh" ``.
* Flat vectors with `[i*W +: W]` slices instead of multi-dimensional arrays.
* Memories: `logic [W-1:0] mem [0:D-1];` with **one write port** and one or two
  synchronous read ports (simple dual-port or 1W2R). Nothing else.
* Immediate assertions only: `always_ff @(posedge clk) if (!rst) assert (...)`
  inside `` `ifdef FORMAL `` / `` `ifndef SYNTHESIS `` guards.

## Forbidden (verified failures in Yosys 0.33)
* packed multi-dimensional arrays (`logic [3:0][7:0] x`), as signals or ports
* `return` in functions
* `import pkg::*` / packages in general
* unpacked-array ports, interfaces, modports
* concurrent SVA (`assert property`); `##` delays
* true dual-port RAMs (two write ports) — a 4096x12 table became 264,923 LUT4
* latches (`always_comb` must assign every output on every path)
* `initial` blocks in synthesizable code (except memory init guarded by `ifndef SYNTHESIS`)

## Style
* Synchronous active-high reset `rst`; datapath registers that do not need a
  reset do not get one (helps EBR/DSP packing).
* Every multiplier is a single `a * b` on registered operands with a
  registered result (MULT18X18D inference).
* Signed arithmetic: use `$signed()` explicitly, and widen before multiply.
