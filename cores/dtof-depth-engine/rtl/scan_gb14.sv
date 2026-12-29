// scan_gb14 — 1 -> 4 bins per beat gearbox for the scan stream (BPC_P = 1 with TOP2_P = 1).
//
// Collects 4 consecutive scan beats (bins 4g .. 4g+3, a scan is 1<<L >= 16 beats, a multiple of 4) into
// one group beat for peak_unit4. The per-pixel side band (cfg, PC, L) is latched with the first input
// beat of a pixel (at that beat it is valid: hist_unit holds it for its whole scan and coates_unit emits
// a pixel's first beat while that scan is still running) and travels with every output group, so it
// stays correct while the next pixel's beats are being collected.
// Output register: one group; in_ready = !out_valid || out_ready || (fewer than 3 lanes collected).
module scan_gb14 #(
  parameter int CFG_W = 105
) (
  input  logic             clk,
  input  logic             rst,
  input  logic             in_valid,
  output logic             in_ready,
  input  logic [15:0]      in_data,
  input  logic             in_first,
  input  logic             in_last,
  input  logic [19:0]      in_pc,
  input  logic [CFG_W-1:0] in_cfg,
  input  logic [3:0]       in_l,
  output logic             out_valid,
  input  logic             out_ready,
  output logic [63:0]      out_data,
  output logic             out_first,
  output logic             out_last,
  output logic [19:0]      out_pc,
  output logic [CFG_W-1:0] out_cfg,
  output logic [3:0]       out_l
);
  logic [1:0]       lane;           // lanes collected in the assembly register
  logic [47:0]      asm_q;          // lanes 0..2
  logic             asm_first;
  logic [19:0]      a_pc;
  logic [CFG_W-1:0] a_cfg;
  logic [3:0]       a_l;
  logic             in_fire, complete;

  assign complete = (lane == 2'd3);
  assign in_ready = !complete || !out_valid || out_ready;
  assign in_fire  = in_valid && in_ready;

  always_ff @(posedge clk) begin
    if (rst) begin
      lane      <= 2'd0;
      out_valid <= 1'b0;
    end else begin
      if (out_valid && out_ready) out_valid <= 1'b0;
      if (in_fire) begin
        lane <= lane + 2'd1;
        if (complete) out_valid <= 1'b1;
      end
    end
    if (in_fire) begin
      if (lane == 2'd0) asm_first <= in_first;
      if (in_first) begin
        a_pc  <= in_pc;
        a_cfg <= in_cfg;
        a_l   <= in_l;
      end
      if (!complete) asm_q[16*lane +: 16] <= in_data;
      if (complete) begin
        out_data  <= {in_data, asm_q};
        out_first <= asm_first;
        out_last  <= in_last;
        out_pc    <= a_pc;
        out_cfg   <= a_cfg;
        out_l     <= a_l;
      end
    end
  end

`ifdef SIM_ASSERT
  always @(posedge clk) begin
    if (!rst && in_fire) begin
      assert (!in_first || lane == 2'd0) else $fatal(1, "scan_gb14: first beat not on lane 0");
      assert (!in_last || lane == 2'd3) else $fatal(1, "scan_gb14: last beat not on lane 3");
    end
  end
`endif
endmodule
