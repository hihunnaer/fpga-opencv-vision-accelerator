// fbe_v3_skid -- 2-entry register stage with a REGISTERED input ready (in_ready = entries < 2).
// Used in fbe_top_v3 to cut the combinational paths from the output mux / fork (st_m, output skid
// count, adapter ready) into the read enables of fbe_top_v2's output FIFO and of the match FIFO
// (block-RAM read enables: the critical paths of the first fbe_top_v3 netlists). Full throughput:
// one push and one pop per clock.
`default_nettype none

module fbe_v3_skid #(
  parameter W = 65
) (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         in_valid,
  input  wire [W-1:0] in_data,
  output wire         in_ready,
  output wire         out_valid,
  output wire [W-1:0] out_data,
  input  wire         out_pop
);
  reg [W-1:0] e0, e1;
  reg [1:0]   n;
  wire push = in_valid && in_ready;
  assign in_ready  = (n != 2'd2);
  assign out_valid = (n != 2'd0);
  assign out_data  = e0;
  always @(posedge clk) begin
    if (out_pop) begin
      if (n == 2'd2) e0 <= e1;
      else           e0 <= in_data;          // used only if push (n == 1)
    end else if (push && n == 2'd0) begin
      e0 <= in_data;
    end
    if (push && n == 2'd1 && !out_pop) e1 <= in_data;
    if (!rst_n) n <= 2'd0;
    else        n <= n + {1'b0, push} - {1'b0, out_pop};
  end
`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) assert (!(out_pop && n == 2'd0)) else $error("fbe_v3_skid: pop while empty");
  end
`endif
endmodule

`default_nettype wire
