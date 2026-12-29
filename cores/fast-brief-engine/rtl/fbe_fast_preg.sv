// fbe_fast_preg -- pipeline register helper for fbe_fast_score.
`default_nettype none
// Pipeline register with a valid flag (cleared by rst_n / clr), enable `en`.
// PIPE = 0 turns it into wires (combinational core for the formal miter).
module fbe_fast_preg #(
  parameter integer W    = 1,
  parameter integer PIPE = 1
) (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         clr,
  input  wire         en,
  input  wire         vd,
  input  wire [W-1:0] d,
  output wire         vq,
  output wire [W-1:0] q
);
  generate
    if (PIPE != 0) begin : g_reg
      reg         v_r;
      reg [W-1:0] d_r;
      always @(posedge clk) begin
        if (!rst_n || clr) v_r <= 1'b0;
        else if (en)       v_r <= vd;
        if (en) d_r <= d;
      end
      assign vq = v_r;
      assign q  = d_r;
    end else begin : g_wire
      assign vq = vd;
      assign q  = d;
      wire unused_ok = &{1'b0, clk, rst_n, clr, en};
    end
  endgenerate
endmodule
`default_nettype wire
