# RTL coding rules (enforced by `make lint`)

Every file in `rtl/` must be accepted unchanged by **Yosys 0.33** (`read_verilog -sv`),
**Icarus Verilog 12** (`-g2012`) and **Verilator 5.020** (`--lint-only -Wall`, no waivers
except the ones listed in `tb/verilator/lint.vlt`).

1. SystemVerilog subset: `logic`, `always_ff`, `always_comb`, `localparam`, `typedef`-free.
   - No multi-dimensional packed arrays (`logic [3:0][7:0]`): use flat vectors and `[i*W +: W]`.
   - No `return` in functions: assign to the function name.
   - No packages / `import`: shared constants are `` `include``d `.svh` files.
   - No interfaces, no unpacked-array ports, no structs.
2. Memories: simple dual-port (1 write + 1 read port) or 1 write + 2 read ports with
   role-muxed addresses only. Never two write ports (Yosys will not map it to DP16KD).
   EBR memories use a registered read (`always_ff ... rdata <= mem[raddr]`).
3. Assertions: only *immediate* assertions inside `` `ifdef FORMAL `` (or `` `ifndef SYNTHESIS ``)
   blocks. Concurrent SVA lives in Verilator-only bind files (no `##`).
4. One clock (`clk`), synchronous active-high reset (`rst`). No latches: every
   `always_comb` assigns defaults first.
5. Every stage boundary is a valid/ready handshake whose ready is either a register or
   at most one level of logic; long ready chains are broken with `skid_buf`.
6. Generated ROM contents (`rtl/gen/*.svh`) come from `scripts/gen_rom.py`, which
   derives them from `golden/jpeg_ref.py`; never edit them by hand.
