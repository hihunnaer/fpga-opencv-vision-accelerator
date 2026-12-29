# RTL coding rules

The RTL must be accepted unchanged by **Yosys 0.33** (apt), **Icarus 12**, **Verilator 5.020** (`-Wall` clean) and
yowasp-yosys 0.71. These rules exist because each of the listed constructs was measured to fail in at least one of them.

| Rule | Why |
|---|---|
| Flat vectors with `[d*6 +: 6]` slices; no `logic [63:0][5:0]` multi-dimensional packed arrays, not even as internal signals | Yosys 0.33 rejects packed multi-dim arrays |
| No unpacked-array ports | Yosys 0.33 |
| Functions assign to their own name (`f = expr;`), never `return` | Yosys 0.33 |
| No `import pkg::*` anywhere (not even inside a module) | Yosys 0.33 and yowasp 0.71 |
| Shared code goes into an `` `include `` file inside the module body (`rtl/sgm_step.svh`) | replaces packages |
| Only immediate `assert` in synthesizable RTL, under `` `ifdef FORMAL `` / `` `ifdef SIM_ASSERT `` | no concurrent SVA in Yosys 0.33 / Icarus 12 |
| Concurrent checkers live in testbench-only `bind` modules (`tb/verilator/rowbuf_shadow.sv`), no `##` delays | Verilator 5.020 supports `bind` but not `##` |
| Every RAM is a **simple-dual-port** bank (`rtl/sdp_ram.sv`: 1 write port, 1 registered read port, 1024 x 18 b) | two-write-port RAMs are not mapped to DP16KD and explode into LUTs |
| Wide memories are built from explicit banks (`rtl/sdp_banked.sv`) | predictable DP16KD count (checked in `make ppa`) |
| No variable-index multiplies for selects (`sbus[idx*40 +: 40]`); use a `case` mux | Yosys maps `idx*40` to MULT18X18D (found in the first synthesis, see bug_log) |
| One clock, synchronous active-high reset only on control state (valid bits, FSMs); datapath registers have no reset | fewer high-fanout nets; X-safety is guaranteed by the valid sideband |
| Every pipeline stage moves only on the global clock enable `ce` | one stall mechanism for the whole engine |
| Lint waivers only in `rtl/lint_waivers.vlt`, each with a comment | `-Wall` must stay clean |
