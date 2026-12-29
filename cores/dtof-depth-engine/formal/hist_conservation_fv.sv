// Formal top for rtl/hist_unit.sv (read with `read_verilog -sv -formal`).
// Reset is driven high in the first cycle only; every input is free in every cycle (no
// protocol assumptions: in_valid may drop, in_bin/in_l/in_cfg may change while not accepted,
// sc_ready is arbitrary). The properties and inductive invariants live in formal/hist_unit_fv.svh,
// included into hist_unit under `ifdef FORMAL` (Yosys 0.33 has no bind/hierarchical refs).
module hist_conservation_fv #(
  parameter int LOG2B_P = 4,
  parameter int CNT_W   = 4,
  parameter int BPC_P   = 1     // 4: hist_unit4 (tasks kind4 / bmc4 / cover4)
) (
  input logic               clk,
  input logic               in_valid,
  input logic               in_photon,
  input logic [LOG2B_P-1:0] in_bin,
  input logic               in_last,
  input logic [3:0]         in_l,
  input logic               in_cfg,
  input logic               sc_ready
);
  // reset in the first cycle only, generated here (not assumed) so the model has no constraints
  logic rst = 1'b1;
  always_ff @(posedge clk) rst <= 1'b0;

  logic             in_ready, sc_valid, sc_first, sc_last, sat_pulse, init_busy, sc_cfg;
  logic [BPC_P*CNT_W-1:0] sc_data;
  logic [19:0]      sc_pc;
  logic [3:0]       sc_l;

  generate
    if (BPC_P == 4) begin : g4
      hist_unit4 #(.LOG2B_P(LOG2B_P), .CFG_W(1), .CNT_W(CNT_W)) dut (
        .clk(clk), .rst(rst),
        .in_valid(in_valid), .in_ready(in_ready), .in_photon(in_photon), .in_bin(in_bin),
        .in_last(in_last), .in_l(in_l), .in_cfg(in_cfg),
        .sc_valid(sc_valid), .sc_ready(sc_ready), .sc_data(sc_data), .sc_first(sc_first),
        .sc_last(sc_last), .sc_pc(sc_pc), .sc_cfg(sc_cfg), .sc_l(sc_l),
        .sat_pulse(sat_pulse), .init_busy(init_busy));
    end else begin : g1
      hist_unit #(.LOG2B_P(LOG2B_P), .CFG_W(1), .CNT_W(CNT_W)) dut (
        .clk(clk), .rst(rst),
        .in_valid(in_valid), .in_ready(in_ready), .in_photon(in_photon), .in_bin(in_bin),
        .in_last(in_last), .in_l(in_l), .in_cfg(in_cfg),
        .sc_valid(sc_valid), .sc_ready(sc_ready), .sc_data(sc_data), .sc_first(sc_first),
        .sc_last(sc_last), .sc_pc(sc_pc), .sc_cfg(sc_cfg), .sc_l(sc_l),
        .sat_pulse(sat_pulse), .init_busy(init_busy));
    end
  endgenerate
endmodule
